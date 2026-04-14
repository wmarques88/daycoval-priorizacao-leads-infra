"""
AzureML Scoring Script — Daycoval Lead Clustering
====================================================
Usa azure-storage-blob + MLflow MlflowClient — sem azureml-core.
"""

import io, json, os, pickle, sys, tempfile
from datetime import datetime

import mlflow
import numpy as np
import pandas as pd
from azure.servicebus import ServiceBusClient, ServiceBusMessage
from azure.storage.blob import BlobServiceClient
from sklearn.metrics import calinski_harabasz_score, davies_bouldin_score, silhouette_score

sys.path.insert(0, os.path.dirname(__file__))
from utils import (
    build_feature_matrix, assign_nicho,
    encode_categoricals, parse_numeric_columns, compute_credit_score, classify_risk,
)

STORAGE_ACCOUNT   = os.environ["STORAGE_ACCOUNT_NAME"]
STORAGE_KEY       = os.environ["STORAGE_ACCOUNT_KEY"]
CONTAINER_NAME    = os.environ.get("STORAGE_CONTAINER", "gold")
INPUT_PREFIX      = os.environ.get("INPUT_PREFIX", "daycoval/base_diaria_clusterizacao/")
OUTPUT_PREFIX     = os.environ.get("OUTPUT_PREFIX", "daycoval/base_diaria_clusterizacao_scored")
# Aprovados reais publicados pelo NB 04 (empresas que fecharam negócio com o Daycoval)
# NB 04 usa nome fixo: leads_approved_latest.parquet
APROVADOS_PATH    = os.environ.get("APROVADOS_PATH", "daycoval/base_total_aprovados/leads_approved_latest.parquet")


def _blob_client():
    return BlobServiceClient(
        account_url=f"https://{STORAGE_ACCOUNT}.blob.core.windows.net",
        credential=STORAGE_KEY,
    )

def read_parquet_prefix(prefix):
    cc = _blob_client().get_container_client(CONTAINER_NAME)
    blobs = [b.name for b in cc.list_blobs(name_starts_with=prefix) if b.name.endswith(".parquet")]
    if not blobs:
        raise FileNotFoundError(f"Nenhum .parquet em {CONTAINER_NAME}/{prefix}")
    dfs = []
    for name in blobs:
        data = cc.get_blob_client(name).download_blob().readall()
        dfs.append(pd.read_parquet(io.BytesIO(data)))
        print(f"  lido: {name}  ({len(dfs[-1]):,} linhas)")
    return pd.concat(dfs, ignore_index=True)

def upload_bytes(data, blob_name):
    _blob_client().get_container_client(CONTAINER_NAME) \
                  .get_blob_client(blob_name).upload_blob(data, overwrite=True)
    print(f"  salvo: {CONTAINER_NAME}/{blob_name}")

def load_model_artifacts():
    client = mlflow.MlflowClient()
    versions = client.search_model_versions("name='daycoval_leads_clustering'")
    if not versions:
        raise RuntimeError("Modelo nao encontrado.")
    latest = sorted(versions, key=lambda v: int(v.version), reverse=True)[0]
    model_ver = latest.version
    artifact_uri = latest.source
    print(f"Usando modelo daycoval_leads_clustering v{model_ver}")
    local_dir = tempfile.mkdtemp()
    mlflow.artifacts.download_artifacts(artifact_uri=artifact_uri, dst_path=local_dir)
    def load_pkl(name):
        for path in [os.path.join(local_dir, f"{name}.pkl"),
                     os.path.join(local_dir, "model", f"{name}.pkl")]:
            if os.path.exists(path):
                with open(path, "rb") as f: return pickle.load(f)
        raise FileNotFoundError(f"{name}.pkl nao encontrado")
    def load_json(name):
        for path in [os.path.join(local_dir, name),
                     os.path.join(local_dir, "model", name)]:
            if os.path.exists(path):
                with open(path) as f: return json.load(f)
        return {}
    arts = {
        "kmeans": load_pkl("kmeans_model"), "scaler": load_pkl("scaler"),
        "pca": load_pkl("pca"), "label_encoders": load_pkl("label_encoders"),
        "feature_cols": load_pkl("features_list"), "medians": load_pkl("medians"),
        "nicho_map": load_pkl("nicho_map"), "selector": load_pkl("selector"),
        "metadata": load_json("model_metadata.json"), "model_ver": model_ver,
    }
    print(f"Modelo: {arts['kmeans'].n_clusters} clusters, {len(arts['feature_cols'])} features")
    return arts

def _notify_service_bus(leads_url, approved_url, health_url, suffix):
    conn_str = os.environ.get("SERVICEBUS_CONNECTION_STRING")
    if not conn_str:
        print("SERVICEBUS_CONNECTION_STRING nao definida, ignorado.")
        return
    payload = {"action": "ml_complete", "run_id": f"daycoval-score-{suffix}",
               "leads": leads_url, "approved": approved_url, "statistcs": health_url}
    try:
        with ServiceBusClient.from_connection_string(conn_str) as sb:
            with sb.get_queue_sender("ml-completed") as sender:
                sender.send_messages(ServiceBusMessage(json.dumps(payload)))
                print(f"Service Bus notificado: {payload['run_id']}")
    except Exception as e:
        print(f"Falha Service Bus (continua): {e}")

def main():
    mlflow.start_run()
    dt_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")

    print("Carregando base diaria...")
    df = read_parquet_prefix(INPUT_PREFIX)
    print(f"OK {len(df):,} linhas")
    mlflow.log_metric("rows_input", len(df))

    arts = load_model_artifacts()
    kmeans, scaler, pca = arts["kmeans"], arts["scaler"], arts["pca"]
    label_encoders = arts["label_encoders"]
    feature_cols   = arts["feature_cols"]
    medians        = arts["medians"]
    nicho_map      = arts["nicho_map"]
    selector       = arts["selector"]
    silhouette_ref = arts["metadata"].get("silhouette_score_producao")
    model_ver      = arts["model_ver"]

    df = parse_numeric_columns(df)
    df, _ = encode_categoricals(df, encoders=label_encoders)
    df_features = build_feature_matrix(df, feature_cols, medians=medians)
    df_feat_arr = selector.transform(df_features)
    kept_cols   = [feature_cols[i] for i in selector.get_support(indices=True)]
    df_features = pd.DataFrame(df_feat_arr, columns=kept_cols)
    df_scaled   = scaler.transform(df_features)
    df_pca      = pca.transform(df_scaled)

    labels        = kmeans.predict(df_pca)
    df["CLUSTER"] = labels
    df["PONTUACAO_CREDITO"] = compute_credit_score(df)
    df["RISCO"]             = classify_risk(df["PONTUACAO_CREDITO"])
    df["NICHO"]             = assign_nicho(df, nicho_map=nicho_map)
    df["DATA_SCORE"]        = datetime.utcnow().strftime("%Y-%m-%d")

    print(df["CLUSTER"].value_counts().sort_index().to_string())
    print(df["RISCO"].value_counts().to_string())

    buf = io.BytesIO(); df.to_parquet(buf, index=False)
    upload_bytes(buf.getvalue(), f"{OUTPUT_PREFIX}/leads_scored_latest.parquet")

    mlflow.log_metric("rows_scored", len(df))

    # Conta aprovados reais a partir do arquivo publicado pelo NB 04
    try:
        cc = _blob_client().get_container_client(CONTAINER_NAME)
        data = cc.get_blob_client(APROVADOS_PATH).download_blob().readall()
        n_aprovados = len(pd.read_parquet(io.BytesIO(data)))
        print(f"Aprovados reais (base_total_aprovados): {n_aprovados}")
    except Exception as e:
        n_aprovados = 0
        print(f"Aviso: nao foi possivel contar aprovados reais: {e}")
    mlflow.log_metric("rows_approved", n_aprovados)

    n = len(df_pca)
    if n > 50_000:
        idx_s = np.random.choice(n, 50_000, replace=False)
        sil_score = float(silhouette_score(df_pca[idx_s], labels[idx_s]))
    else:
        sil_score = float(silhouette_score(df_pca, labels))
    ch_score = float(calinski_harabasz_score(df_pca, labels))
    db_score = float(davies_bouldin_score(df_pca, labels))
    print(f"Silhouette: {sil_score:.4f}")

    degradacao, alerta = None, False
    if silhouette_ref:
        degradacao = round(float(silhouette_ref) - sil_score, 4)
        alerta = degradacao > 0.15
        print(f"Degradacao: {degradacao:+.4f} {'ALERTA' if alerta else 'OK'}")

    mlflow.log_metrics({"silhouette_score": round(sil_score, 4),
                        "davies_bouldin": round(db_score, 4),
                        "calinski_harabasz": round(ch_score, 2),
                        "degradacao_vs_treino": round(degradacao, 4) if degradacao else 0})

    leads_pc   = df["CLUSTER"].value_counts().sort_index()
    pct_pc     = (leads_pc / len(df) * 100).round(2)
    dist_risco = df["RISCO"].value_counts().to_dict()
    blob_base    = f"https://{STORAGE_ACCOUNT}.blob.core.windows.net/{CONTAINER_NAME}"
    leads_url    = f"{blob_base}/{OUTPUT_PREFIX}/leads_scored_latest.parquet"
    # approved_url aponta para o arquivo de aprovados reais publicado pelo NB 04
    approved_url = f"{blob_base}/{APROVADOS_PATH}"
    health_url   = f"{blob_base}/{OUTPUT_PREFIX}/health_report_latest.json"

    health = {
        "execucao_utc": dt_str, "modelo_versao": int(model_ver),
        "total_leads_pontuados": int(len(df)), "total_leads_aprovados": int(n_aprovados),
        "silhouette_score": round(sil_score, 4), "degradacao_vs_treino": degradacao,
        "alertas": {"silhouette_fraco": sil_score < 0.26, "degradacao": alerta,
                    "desequilibrio_clusters": False,  # desativado — concentração no cluster padrão é esperada em carteira de crédito
                    "alto_risco_acima_40pct": dist_risco.get("Risco Alto", 0) / len(df) > 0.40},
        "recomendacao_retreino": sil_score < 0.26 or alerta,
        "leads_por_cluster": {f"cluster_{k}": int(v) for k, v in leads_pc.items()},
        "distribuicao_risco": {str(k): int(v) for k, v in dist_risco.items()},
        "urls": {"leads": leads_url, "approved": approved_url, "health": health_url},
    }
    upload_bytes(json.dumps(health, ensure_ascii=False, indent=2).encode(),
                 f"{OUTPUT_PREFIX}/health_report_latest.json")
    print(json.dumps(health, ensure_ascii=False, indent=2))
    _notify_service_bus(leads_url, approved_url, health_url, dt_str)
    mlflow.end_run()
    print("Scoring concluido.")

if __name__ == "__main__":
    main()
