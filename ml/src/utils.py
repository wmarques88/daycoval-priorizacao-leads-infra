import pandas as pd
import numpy as np
from typing import Optional
from sklearn.preprocessing import RobustScaler, LabelEncoder

# Mapa de normalização: colunas do gold table (MAIÚSCULAS) → nomes esperados pelo pipeline.
# O gold table real usa SCOREORIGINACAO, QTDESOCIOS, etc.
# O pipeline interno usa ScoreOriginacao, QtdeSocios, etc.
COLUMN_RENAME_MAP = {
    "SCOREORIGINACAO":        "ScoreOriginacao",
    "SCORECLIENTE":           "ScoreCliente",
    "QTDESOCIOS":             "QtdeSocios",
    "DOCPESSOAL":             "DocPessoal",
    "DECLARACAOIR":           "DeclaracaoIR",
    "RECIBOIR":               "ReciboIR",
    "FATURAMENTOMEDIOMENSAL": "FaturamentoMedioMensal",
    "EXTRATOMOVBANCARIAPJ":   "ExtratoMovBancariaPJ",
    "CND":                    "Cnd",
    "USAWHATSAPP":            "UsaWhatsapp",
}


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Renomeia colunas do gold table (ALL CAPS) para o padrão interno do pipeline.
    Idempotente — se a coluna já tem o nome correto, não faz nada."""
    return df.rename(columns={k: v for k, v in COLUMN_RENAME_MAP.items() if k in df.columns})


NUMERIC_FEATURES = [
    "FATURAMENTOMENSAL",
    "VALOR_SOLICITADO_CLIENTE",
    "QtdeSocios",
    "IDETAPA",
    "FLAG_DOC_PESSOAL",
    "FLAG_DECLARACAO_IR",
    "FLAG_RECIBO_IR",
    "FLAG_CND_OK",
    "PRAZO_CURTO",
]
CATEGORICAL_FEATURES = ["STATUS_SIMULACAO", "ETAPA", "ORIGEM"]

# Pesos do score de crédito (soma = 100).
# Definidos como dict para fácil auditabilidade e calibração futura.
PESOS = {
    "score":       30,   # score de originação/cliente
    "socios":      18,   # número de sócios
    "doc":         13,   # documentação pessoal entregue
    "cnd":          9,   # certidão negativa de débitos
    "fat_doc":      8,   # documentação de faturamento entregue
    "etapa":        8,   # etapa no funil de crédito
    "faturamento": 14,   # percentil de faturamento mensal
}

SCORE_MAPPING = {
    "Score AAA": 100, "Score AA": 90, "Score A+": 85, "Score A": 80,
    "Score A-": 75, "Score B": 50, "Score C": 30, "Score D": 15,
    "Score E": 5,
    "Sem Pontuacao": 0, "Sem Pontuação": 0,  # com e sem acento
}
SCORE_CLIENTE_MAPPING = {
    "AAA": 100, "AAA - APROVADO": 100, "AA": 90, "A+": 85, "A": 80,
    "A-": 75, "B": 50, "C": 30, "D": 15, "E": 5,
    "Sem Pontuacao": 0, "Sem Pontuação": 0,  # com e sem acento
}
ETAPA_MAPPING = {
    # Sem acento (formato histórico)
    "Aprovado": 100, "Pre-Aprovado": 90, "Comite de Credito": 80,
    "Score": 70, "Bacen": 60, "Analise de Cadastro": 50, "Serasa Relato": 40,
    "Aguardando Analise do Comite de Credito": 30,
    "Aguardando Analise de Cadastro": 20,
    "Aguardando Reanalize do Cadastro": 10,
    # Com acento (formato atual do blob diário)
    "Pré-Aprovado": 90, "Comitê de Crédito": 80,
    "Análise de Cadastro": 50,
    "Aguardando Análise do Comitê de Crédito": 30,
    "Aguardando Análise de Cadastro": 20,
    "Aguardando Reanálise do Cadastro": 10,
    # Etapas adicionais encontradas na base diária e gold hist
    "Quadro Resumo com Taxa Básica": 85,
    "Enquadramento": 75,
    "Envio de documentos do Sócio": 60,
    "Envio de documentos da Empresa": 55,
    "Dados do Sócio e da Empresa": 45,
    "Pendenciado": 15,
    "Reprovada": 5,
}


def parse_numeric_columns(df: pd.DataFrame) -> pd.DataFrame:
    # Normaliza nomes de colunas do gold table (MAIÚSCULAS → padrão interno)
    df = normalize_columns(df)

    for col in ["FATURAMENTOMENSAL", "VALOR_SOLICITADO_CLIENTE"]:
        if col in df.columns:
            if pd.api.types.is_numeric_dtype(df[col]):
                # Já é numérico (vindo de parquet/Delta): cast direto, sem manipulação de string
                # que removeria o ponto decimal e multiplicaria o valor por 10
                df[col] = pd.to_numeric(df[col], errors="coerce")
            else:
                # Vindo de CSV/Excel como string (ex: "10.000,00" ou "10000000")
                df[col] = pd.to_numeric(
                    df[col].astype(str)
                           .str.replace(".", "", regex=False)
                           .str.replace(",", ".", regex=False),
                    errors="coerce",
                )
    # Garantir que QtdeSocios e IDETAPA são numéricos
    for col in ["QtdeSocios", "IDETAPA", "IDSTATUS_SIMULACAO"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # Flags binárias: cria a partir das colunas originais se ainda não existirem.
    # DocPessoal/DeclaracaoIR/ReciboIR podem ter valores >1 (contagem de docs).
    _flag_src = {
        "FLAG_DOC_PESSOAL":   "DocPessoal",
        "FLAG_DECLARACAO_IR": "DeclaracaoIR",
        "FLAG_RECIBO_IR":     "ReciboIR",
    }
    for flag_col, src_col in _flag_src.items():
        if flag_col not in df.columns and src_col in df.columns:
            df[flag_col] = (pd.to_numeric(df[src_col], errors="coerce").fillna(0) > 0).astype(int)
        elif flag_col in df.columns:
            df[flag_col] = pd.to_numeric(df[flag_col], errors="coerce").fillna(0).astype(int)

    if "FLAG_CND_OK" not in df.columns and "Cnd" in df.columns:
        df["FLAG_CND_OK"] = (df["Cnd"].astype(str).str.strip().str.lower() == "ok").astype(int)
    elif "FLAG_CND_OK" in df.columns:
        df["FLAG_CND_OK"] = pd.to_numeric(df["FLAG_CND_OK"], errors="coerce").fillna(0).astype(int)

    if "QTDPARCELAS" in df.columns:
        df["QTDPARCELAS"] = pd.to_numeric(df["QTDPARCELAS"], errors="coerce")
        df["PRAZO_CURTO"] = (df["QTDPARCELAS"] <= 24).astype(int)
    else:
        df["PRAZO_CURTO"] = 0
    return df


def encode_categoricals(df: pd.DataFrame, encoders: Optional[dict] = None):
    """
    encoders=None  → fit (treinamento), retorna dict com LabelEncoders
    encoders=<dict>→ transform (score), reutiliza encoders salvos
    """
    fitted = {} if encoders is None else encoders
    for col in CATEGORICAL_FEATURES:
        if col not in df.columns:
            continue
        series = df[col].astype(str).fillna("Missing")
        if encoders is None:
            le = LabelEncoder()
            df[col + "_encoded"] = le.fit_transform(series)
            fitted[col] = le
        else:
            le = fitted[col]
            known = set(le.classes_)
            series = series.apply(lambda x: x if x in known else "Missing")
            if "Missing" not in known:
                le.classes_ = np.append(le.classes_, "Missing")
            df[col + "_encoded"] = le.transform(series)
    return df, fitted


def build_feature_matrix(
    df: pd.DataFrame,
    feature_cols: list,
    medians: Optional[dict] = None,
) -> pd.DataFrame:
    """
    Seleciona as colunas de feature e imputa valores nulos.
    medians=None  → calcula as medianas do batch atual (uso no treino)
    medians=<dict>→ reutiliza medianas salvas (uso no score — evita data leakage)
    """
    df_feat = df[feature_cols].copy()
    for col in NUMERIC_FEATURES:
        if col not in df_feat.columns:
            continue
        if medians is not None and col in medians:
            df_feat[col] = df_feat[col].fillna(medians[col])
        else:
            df_feat[col] = df_feat[col].fillna(df_feat[col].median())
    # Garante que nenhum NaN residual chega no IsolationForest/KMeans
    df_feat = df_feat.fillna(0)
    return df_feat


def compute_credit_score(df: pd.DataFrame, pesos: Optional[dict] = None) -> pd.Series:
    """
    Calcula PONTUACAO_CREDITO (0-100) de forma vetorizada.
    pesos=None utiliza os pesos default em PESOS.
    """
    p = pesos if pesos is not None else PESOS

    # score de originação/cliente
    score_originacao = (
        df.get("ScoreOriginacao", pd.Series("", index=df.index))
          .astype(str).str.strip()
          .map(SCORE_MAPPING).fillna(0)
    )
    score_cliente = (
        df.get("ScoreCliente", pd.Series("", index=df.index))
          .astype(str).str.strip()
          .map(SCORE_CLIENTE_MAPPING).fillna(0)
    )
    _status = df.get("STATUS_SIMULACAO", pd.Series("", index=df.index)).astype(str).str.strip()
    em_analise = _status.isin(["Em Analise De Credito", "Em Análise De Crédito"])
    score_pct = np.where(em_analise, score_cliente, score_originacao)

    # sócios
    socios_raw = pd.to_numeric(
        df.get("QtdeSocios", pd.Series(np.nan, index=df.index)), errors="coerce"
    )
    socios_pct = np.clip(socios_raw.fillna(0) * 50, 0, 100)

    # documentos pessoais
    doc_count = sum(
        (pd.to_numeric(df.get(c, pd.Series(np.nan, index=df.index)), errors="coerce")
           .fillna(0) > 0).astype(int)
        for c in ["DocPessoal", "DeclaracaoIR", "ReciboIR"]
    )

    # CND
    cnd = df.get("Cnd", pd.Series("", index=df.index)).astype(str).str.strip().str.lower()
    cnd_pct = np.where(cnd == "ok", 100, np.where(cnd.isin(["", "nan", "none"]), 0, 20))

    # documentação de faturamento
    fat_doc_count = sum(
        (pd.to_numeric(df.get(c, pd.Series(np.nan, index=df.index)), errors="coerce")
           .fillna(0) > 0).astype(int)
        for c in ["FaturamentoMedioMensal", "ExtratoMovBancariaPJ"]
    )

    # etapa no funil
    etapa_pct = (
        df.get("ETAPA", pd.Series("", index=df.index))
          .astype(str).str.strip()
          .map(ETAPA_MAPPING).fillna(0)
    )

    # percentil de faturamento
    # fillna(0): se FATURAMENTOMENSAL for nulo (ex: base_diaria sem esse campo),
    # não propaga NaN para toda a pontuação — contribuição zero p/ leads sem dado.
    fat_percentil = df["FATURAMENTOMENSAL"].rank(pct=True).fillna(0) * 100

    pontuacao = (
        (score_pct     / 100.0) * p["score"] +
        (socios_pct    / 100.0) * p["socios"] +
        (doc_count     / 3.0)   * p["doc"] +
        (cnd_pct       / 100.0) * p["cnd"] +
        (fat_doc_count / 2.0)   * p["fat_doc"] +
        (etapa_pct     / 100.0) * p["etapa"] +
        (fat_percentil / 100.0) * p["faturamento"]
    )

    return np.clip(pontuacao, 0, 100).round(0).fillna(0).astype(int)


def classify_risk(p) -> str:
    """Classifica risco a partir de pontuação escalar ou Series."""
    if hasattr(p, "__iter__") and not isinstance(p, str):
        return pd.cut(
            p,
            bins=[-1, 44, 64, 79, 100],
            labels=["Risco Alto", "Risco Medio", "Risco Baixo", "Risco Muito Baixo"],
        )
    if p >= 80:   return "Risco Muito Baixo"
    elif p >= 65: return "Risco Baixo"
    elif p >= 45: return "Risco Medio"
    else:         return "Risco Alto"


def build_nicho_map(df: pd.DataFrame) -> dict:
    """
    Constrói o mapeamento cluster → nicho a partir das estatísticas do dataset de treino.
    Deve ser chamado APENAS no treino e o resultado salvo como artefato.
    """
    stats = df.groupby("CLUSTER").agg(
        PONTUACAO_CREDITO=("PONTUACAO_CREDITO", "mean"),
        FATURAMENTOMENSAL=("FATURAMENTOMENSAL", "mean"),
    ).reset_index()
    stats["SCORE_RANK"] = stats["PONTUACAO_CREDITO"].rank(pct=True)
    stats["FAT_RANK"]   = stats["FATURAMENTOMENSAL"].rank(pct=True)
    nicho_map = {}
    for _, r in stats.iterrows():
        c, s, f = r["CLUSTER"], r["SCORE_RANK"], r["FAT_RANK"]
        if   f >= 0.8 and s >= 0.6: nicho_map[c] = "Grandes Contas - VIP"
        elif f >= 0.8:               nicho_map[c] = "Grandes Contas - Analise"
        elif s >= 0.8:               nicho_map[c] = "Premium - Pre-Aprovado"
        elif s <= 0.3:               nicho_map[c] = "Clientes Restritos - Analise Especializada"
        elif s >= 0.5:               nicho_map[c] = "Clientes Padrao - Bom Risco"
        else:                        nicho_map[c] = "Clientes Padrao - Medio Risco"
    return nicho_map


def assign_nicho(df: pd.DataFrame, nicho_map: Optional[dict] = None) -> pd.Series:
    """
    Aplica nicho ao dataframe.
    nicho_map=None  → calcula o mapa internamente (uso standalone / compatibilidade)
    nicho_map=<dict>→ reutiliza mapa salvo no treino (uso recomendado no score)
    """
    if nicho_map is None:
        nicho_map = build_nicho_map(df)

    nicho = df["CLUSTER"].map(nicho_map).astype(object)

    # Sub-nichos e overrides (aplicados sobre o mapa base)
    mask_bom_fat = (nicho == "Clientes Padrao - Bom Risco") & (df["FATURAMENTOMENSAL"] >= 200_000)
    mask_med_fat = (nicho == "Clientes Padrao - Medio Risco") & (df["FATURAMENTOMENSAL"] >= 150_000)
    mask_prazo   = df.get("PRAZO_CURTO", pd.Series(0, index=df.index)) == 1
    mask_vip_plus = (df["PONTUACAO_CREDITO"] >= 85) & (df["FATURAMENTOMENSAL"] >= 500_000)

    nicho[mask_bom_fat]  = "Clientes Padrao - Bom Risco (Alto Faturamento)"
    nicho[mask_med_fat]  = "Clientes Padrao - Medio Risco (Alto Faturamento)"
    nicho[mask_prazo]    = "Credito Rapido - Prazo Curto"
    nicho[mask_vip_plus] = "Aprovacao Automatica - VIP+"

    return nicho
