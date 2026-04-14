"""
AzureML Training Script — Daycoval Lead Clustering
====================================================
Roda mensalmente (dia 1 de cada mês, 02:00 UTC).

Fluxo:
  1. Lê histórico de simulações do blob (gerado pelo notebook Fabric 04).
  2. Lê base de aprovados do blob para validação cruzada.
  3. Pré-processamento: parse numérico → encoding categórico → outlier removal →
     variance threshold → scaler → PCA.
  4. Busca k ótimo (5..30) por silhouette em amostra de 50k.
  5. Treina KMeans final (completo, n_init=20) no dataset inteiro.
  6. Calcula PONTUACAO_CREDITO e RISCO de forma vetorizada.
  7. Constrói nicho_map e calcula taxa de aprovados por cluster
     (métrica de negócio para validar se clustering está separando leads).
  8. Salva artefatos individuais (.pkl) + model_metadata.json.
  9. Registra modelo no AzureML Model Registry como 'lead_clustering_kmeans'.

Nota: Usa azure-storage-blob diretamente para leitura dos dados e
mlflow.register_model() para registro — evita azureml-core Dataset API
que tem dependência quebrada de pkg_resources no env sklearn-1.5.
"""

import io
import json
import os
import pickle
import sys
import argparse

import mlflow
import mlflow.sklearn
import numpy as np
import pandas as pd
from azure.storage.blob import BlobServiceClient
from sklearn.cluster import KMeans, MiniBatchKMeans
from sklearn.decomposition import PCA
from sklearn.ensemble import IsolationForest
from sklearn.feature_selection import VarianceThreshold
from sklearn.metrics import calinski_harabasz_score, davies_bouldin_score, silhouette_score
from sklearn.preprocessing import RobustScaler

sys.path.insert(0, os.path.dirname(__file__))
from utils import (
    CATEGORICAL_FEATURES, NUMERIC_FEATURES, PESOS,
    build_feature_matrix, build_nicho_map, assign_nicho,
    encode_categoricals, parse_numeric_columns, compute_credit_score, classify_risk,
)

STORAGE_ACCOUNT    = os.environ["STORAGE_ACCOUNT_NAME"]
STORAGE_KEY        = os.environ["STORAGE_ACCOUNT_KEY"]
CONTAINER_NAME     = os.environ.get("STORAGE_CONTAINER", "gold")
PREFIX_HIST        = os.environ.get("PREFIX_HIST", "daycoval/simulacoes_unicas_hist_treinamento/")
PREFIX_APROVADOS   = os.environ.get("PREFIX_APROVADOS", "daycoval/base_total_aprovados/")


def _blob_service_client():
    return BlobServiceClient(
        account_url=f"https://{STORAGE_ACCOUNT}.blob.core.windows.net",
        credential=STORAGE_KEY,
    )


def read_parquet_prefix(prefix: str) -> pd.DataFrame:
    """Lê todos os arquivos .parquet de um prefixo no blob storage."""
    client = _blob_service_client()
    cc = client.get_container_client(CONTAINER_NAME)
    blobs = [b.name for b in cc.list_blobs(name_starts_with=prefix) if b.name.endswith(".parquet")]
    if not blobs:
        raise FileNotFoundError(f"Nenhum .parquet encontrado em {CONTAINER_NAME}/{prefix}")
    dfs = []
    for blob_name in blobs:
        data = cc.get_blob_client(blob_name).download_blob().readall()
        dfs.append(pd.read_parquet(io.BytesIO(data)))
        print(f"  ↳ lido: {blob_name}  ({len(dfs[-1]):,} linhas)")
    return pd.concat(dfs, ignore_index=True)

SEARCH_SAMPLE         = 50_000
SILHOUETTE_MIN_TARGET = 0.50


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-output", type=str, required=True)
    return parser.parse_args()


def main():
    args = parse_args()
    mlflow.start_run()

    # 1. Leitura direta do blob (sem azureml-core Dataset API)
    print("Carregando simulações históricas (treino)...")
    df = read_parquet_prefix(PREFIX_HIST)
    print(f"✅ Simulações carregadas: {len(df):,} linhas")
    mlflow.log_metric("rows_input", len(df))

    print("Carregando base de aprovados (validação cruzada)...")
    try:
        df_aprovados = read_parquet_prefix(PREFIX_APROVADOS)
        print(f"✅ Aprovados carregados: {len(df_aprovados):,} linhas")
    except Exception as e:
        print(f"⚠️  Não foi possível carregar aprovados: {e}")
        df_aprovados = pd.DataFrame()

    # 2. Pré-processamento
    df = parse_numeric_columns(df)
    # Cap FATURAMENTOMENSAL no percentil 99 apenas no treino (normalização de outliers)
    if "FATURAMENTOMENSAL" in df.columns:
        cap = df["FATURAMENTOMENSAL"].quantile(0.99)
        df["FATURAMENTOMENSAL"] = df["FATURAMENTOMENSAL"].clip(upper=cap)
    df, label_encoders = encode_categoricals(df, encoders=None)
    feature_cols = NUMERIC_FEATURES + [
        c + "_encoded" for c in CATEGORICAL_FEATURES if c in df.columns
    ]

    # Medianas calculadas no treino → salvas para reprodução fiel no score
    medians = {
        col: float(df[col].median())
        for col in NUMERIC_FEATURES if col in df.columns
    }
    df_features = build_feature_matrix(df, feature_cols, medians=medians)

    # 3. Remoção de outliers
    iso  = IsolationForest(contamination=0.01, random_state=42, n_jobs=-1)
    mask = iso.fit_predict(df_features) == 1
    removed = (~mask).sum()
    if mask.sum() >= len(df) * 0.5:
        df          = df[mask].reset_index(drop=True)
        df_features = df_features[mask].reset_index(drop=True)
        print(f"✅ IsolationForest: {removed} outliers removidos. Restam {len(df):,}")
    else:
        print(f"⚠️  IsolationForest removeria {removed} ({removed/len(df)*100:.1f}%) — ignorado")
    mlflow.log_metric("rows_after_outlier_removal", len(df))

    # 4. VarianceThreshold
    selector    = VarianceThreshold(threshold=0.01)
    df_feat_arr = selector.fit_transform(df_features)
    kept_cols   = [feature_cols[i] for i in selector.get_support(indices=True)]
    df_features = pd.DataFrame(df_feat_arr, columns=kept_cols)
    print(f"✅ VarianceThreshold: {len(feature_cols) - len(kept_cols)} features removidas. Restam {len(kept_cols)}")

    # 5. RobustScaler
    scaler    = RobustScaler()
    df_scaled = scaler.fit_transform(df_features)

    # 6. PCA — testa 0.95 e 0.90
    best_pca_sil = -1
    best_pca = best_pca_data = None
    print("Selecionando variância do PCA (0.95 vs 0.90)...")
    for var in (0.95, 0.90):
        pca_test  = PCA(n_components=var, random_state=42)
        data_test = pca_test.fit_transform(df_scaled)
        n_sil     = min(10_000, len(data_test))
        idx_sil   = np.random.default_rng(42).choice(len(data_test), size=n_sil, replace=False)
        km_q      = MiniBatchKMeans(n_clusters=10, batch_size=1024, random_state=42, n_init=3)
        lbl_q     = km_q.fit_predict(data_test[idx_sil])
        sil_q     = silhouette_score(data_test[idx_sil], lbl_q)
        print(f"  PCA var={var}  comp={pca_test.n_components_}  sil(10k,k=10)={sil_q:.4f}")
        if sil_q > best_pca_sil:
            best_pca_sil, best_pca, best_pca_data = sil_q, pca_test, data_test

    pca    = best_pca
    df_pca = best_pca_data
    print(f"✅ PCA escolhido: {pca.n_components_} componentes")
    mlflow.log_metric("pca_components", pca.n_components_)

    # 7. Busca k ótimo
    n = len(df_pca)
    search_n   = min(SEARCH_SAMPLE, n)
    search_idx = np.random.default_rng(42).choice(n, size=search_n, replace=False)
    df_pca_search = df_pca[search_idx]
    print(f"Buscando k ótimo (5..30) em amostra de {search_n:,} pontos...")

    # Critério: max silhouette entre os k com maior cluster <= MAX_CLUSTER_PCT.
    # Evita que o algoritmo escolha k pequeno que colapsa a maioria dos leads
    # num único cluster gigante (inútil para segmentação de crédito).
    # Fallback: se nenhum k passar no critério de balance, usa max silhouette puro.
    MAX_CLUSTER_PCT = 0.55

    best_k, best_silhouette = 8, -1
    best_k_balanced, best_sil_balanced = 8, -1
    for k in range(5, 31):
        if k >= search_n:
            break
        km  = MiniBatchKMeans(n_clusters=k, batch_size=2048, random_state=42, n_init=10)
        lbl = km.fit_predict(df_pca_search)
        if len(set(lbl)) > 1:
            sil = silhouette_score(df_pca_search, lbl, metric="euclidean")
            largest_pct = np.bincount(lbl).max() / search_n
            balanced = largest_pct <= MAX_CLUSTER_PCT
            marker = "" if balanced else f"  [maior={largest_pct:.0%} > {MAX_CLUSTER_PCT:.0%}, ignorado]"
            print(f"  k={k:2d}  silhouette={sil:.4f}{marker}")
            mlflow.log_metric("silhouette_k", sil, step=k)
            if sil > best_silhouette:
                best_silhouette, best_k = sil, k
            if balanced and sil > best_sil_balanced:
                best_sil_balanced, best_k_balanced = sil, k

    if best_sil_balanced > 0:
        best_k, best_silhouette = best_k_balanced, best_sil_balanced
        print(f"✅ Melhor k={best_k}  silhouette(amostra {search_n:,})={best_silhouette:.4f}  [critério: max sil com maior_cluster<={MAX_CLUSTER_PCT:.0%}]")
    else:
        print(f"⚠️  Nenhum k passou no critério de balance — usando max silhouette puro: k={best_k}")
        print(f"✅ Melhor k={best_k}  silhouette(amostra {search_n:,})={best_silhouette:.4f}")

    # 8. Treino final (KMeans completo, mais preciso que MiniBatch)
    print(f"⏳ KMeans final (k={best_k}, n_init=20) no dataset completo ({n:,} pontos)...")
    kmeans   = KMeans(n_clusters=best_k, init="k-means++", n_init=20, random_state=42, max_iter=500)
    clusters = kmeans.fit_predict(df_pca)
    df["CLUSTER"] = clusters
    print(f"✅ KMeans treinado — inertia={kmeans.inertia_:.2f}")

    # 9. Score, risco e nicho
    df["PONTUACAO_CREDITO"] = compute_credit_score(df)
    df["RISCO"]             = classify_risk(df["PONTUACAO_CREDITO"])
    nicho_map               = build_nicho_map(df)
    df["NICHO"]             = assign_nicho(df, nicho_map=nicho_map)

    # 10. Métricas de qualidade
    print("⏳ Calculando métricas finais no dataset completo...")
    sil_producao = float(silhouette_score(df_pca, clusters, metric="euclidean"))
    db_score     = round(davies_bouldin_score(df_pca, clusters), 4)
    ch_score     = round(calinski_harabasz_score(df_pca, clusters), 4)
    acima_meta   = sil_producao >= SILHOUETTE_MIN_TARGET
    print(f"  Silhouette produção : {sil_producao:.4f}  ({'✅ acima da meta' if acima_meta else '⚠️  abaixo da meta ' + str(SILHOUETTE_MIN_TARGET)})")
    print(f"  Calinski-Harabasz  : {ch_score}")
    print(f"  Davies-Bouldin     : {db_score}")

    # 11. Validação cruzada com aprovados
    taxa_aprovados_por_cluster = {}
    if not df_aprovados.empty and "idempresa" in df_aprovados.columns and "IDEMPRESA" in df.columns:
        aprovados_ids = set(df_aprovados["idempresa"].dropna().astype(str))
        df["IS_APROVADO"] = df["IDEMPRESA"].astype(str).isin(aprovados_ids).astype(int)
        taxa_geral = df["IS_APROVADO"].mean()
        for cid in sorted(df["CLUSTER"].unique()):
            taxa = df.loc[df["CLUSTER"] == cid, "IS_APROVADO"].mean()
            taxa_aprovados_por_cluster[int(cid)] = round(float(taxa), 4)
            mlflow.log_metric(f"taxa_aprovados_cluster_{cid}", taxa)
            print(f"  Cluster {cid:2d}: taxa aprovados = {taxa:.2%}")
        mlflow.log_metric("taxa_aprovados_geral", taxa_geral)
        print(f"  Taxa aprovados geral: {taxa_geral:.2%}")
    else:
        print("ℹ️  Validação cruzada ignorada (base de aprovados não disponível).")

    mlflow.log_metrics({
        "silhouette_score_busca":    round(best_silhouette, 4),
        "silhouette_score_producao": sil_producao,
        "davies_bouldin_index":      db_score,
        "calinski_harabasz_index":   ch_score,
        "inertia":                   round(kmeans.inertia_, 4),
        "best_k":                    best_k,
        "atingiu_meta_silhouette":   int(acima_meta),
    })
    mlflow.log_params({f"peso_{k}": v for k, v in PESOS.items()})

    # 12. Salva artefatos
    os.makedirs(args.model_output, exist_ok=True)
    for name, obj in {
        "kmeans_model":   kmeans,
        "scaler":         scaler,
        "pca":            pca,
        "label_encoders": label_encoders,
        "features_list":  kept_cols,
        "medians":        medians,     # imputação reproduzível no score
        "nicho_map":      nicho_map,   # nicho consistente entre treino e score
        "selector":       selector,    # remove as mesmas features no score
    }.items():
        with open(os.path.join(args.model_output, f"{name}.pkl"), "wb") as f:
            pickle.dump(obj, f)

    metadata = {
        "best_k":                    best_k,
        "silhouette_score_busca":    round(best_silhouette, 4),
        "silhouette_score_producao": round(sil_producao, 4),
        "davies_bouldin_score":      db_score,
        "calinski_harabasz_score":   ch_score,
        "inertia":                   round(kmeans.inertia_, 4),
        "pca_components":            int(pca.n_components_),
        "feature_cols":              kept_cols,
        "pesos":                     PESOS,
        "taxa_aprovados_por_cluster": taxa_aprovados_por_cluster,
    }
    with open(os.path.join(args.model_output, "model_metadata.json"), "w") as f:
        json.dump(metadata, f, indent=2)

    print(f"✅ Artefatos salvos em: {args.model_output}")
    print(json.dumps({k: v for k, v in metadata.items() if k != "feature_cols"}, indent=2))

    # 13. Registra no Model Registry via MlflowClient (sem search_logged_models)
    mlflow.log_artifacts(args.model_output, artifact_path="model")
    run_id = mlflow.active_run().info.run_id
    artifact_uri = mlflow.get_artifact_uri("model")

    mlflow.set_tags({
        "best_k":                    str(best_k),
        "silhouette_score_producao": str(round(sil_producao, 4)),
        "davies_bouldin_score":      str(db_score),
    })

    client = mlflow.MlflowClient()
    # Cria o registered model se não existir
    try:
        client.create_registered_model("daycoval_leads_clustering")
    except Exception:
        pass  # já existe

    mv = client.create_model_version(
        name="daycoval_leads_clustering",
        source=artifact_uri,
        run_id=run_id,
    )
    # Tags na versão do modelo (visíveis em Models → Version N → Tags)
    for tag_key, tag_val in {
        "best_k":                    str(best_k),
        "silhouette_score_producao": str(round(sil_producao, 4)),
        "davies_bouldin_score":      str(db_score),
        "calinski_harabasz_score":   str(ch_score),
        "pca_components":            str(int(pca.n_components_)),
        "rows_input":                str(len(df)),
        "atingiu_meta_silhouette":   str(bool(acima_meta)),
    }.items():
        client.set_model_version_tag("daycoval_leads_clustering", mv.version, tag_key, tag_val)

    mlflow.log_metric("registered_model_version", int(mv.version))
    print(f"✅ Modelo registrado: 'daycoval_leads_clustering' v{mv.version}")
    mlflow.end_run()


if __name__ == "__main__":
    main()
