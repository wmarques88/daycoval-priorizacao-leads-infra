# Daycoval Priorização de Leads - Infraestrutura

Repositório de **infraestrutura e notebooks** para o sistema de priorização inteligente de leads Daycoval. Contém pipelines de dados (Microsoft Fabric), scripts de Machine Learning (Azure ML), manifestos Kubernetes, e configurações de Azure AI Search.

## 📁 Estrutura do Repositório

```
daycoval-priorizacao-leads-infra/
├── fabric/                    # 📊 Notebooks Microsoft Fabric (ETL)
│   ├── 01_ingest_excel_to_raw.ipynb
│   ├── 02_transform_raw_to_staging.ipynb
│   ├── 03_build_features.ipynb
│   ├── 04_publish_to_storage.ipynb
│   └── 05_trigger_aml_score.ipynb
│
├── ml/                        # 🧠 Azure ML Scripts e Notebooks
│   ├── submit_train_job.ipynb
│   ├── submit_train_pipeline.ipynb
│   └── src/
│       ├── train.py
│       ├── score.py
│       └── ...
│
├── k8s/                       # ☸️  Kubernetes Manifests (AKS)
│   ├── namespace.yaml
│   ├── resourcequota.yaml
│   ├── limitrange.yaml
│   └── networkpolicy.yaml
│
├── search-ai/                 # 🔍 Azure AI Search
│   └── leads-index.json       # Definição do índice de busca
│
├── azure-function/            # ⚡ Azure Functions (event handlers)
│
└── docs/
    └── tecnico/               # Documentação técnica
```

## 🚀 Componentes

### 1️⃣ Fabric Notebooks (ETL Pipeline)

Pipeline diário de processamento de dados em 5 etapas:

| Notebook | Descrição | Input | Output |
|----------|-----------|-------|--------|
| `01_ingest_excel_to_raw.ipynb` | Ingestão de Excel para camada Bronze | `CLIENTES_*.xlsx` (OneLake) | Bronze layer (Delta) |
| `02_transform_raw_to_staging.ipynb` | Limpeza e padronização | Bronze | Silver layer (Delta) |
| `03_build_features.ipynb` | Feature engineering | Silver | Gold layer (Delta) |
| `04_publish_to_storage.ipynb` | Exporta Gold para Blob Storage | Gold | `gold_leads.parquet` |
| `05_trigger_aml_score.ipynb` | Dispara pipeline Azure ML | Gold | Azure ML Job |

**Execução:**
1. Fazer upload para workspace Fabric
2. Configurar credentials (Azure KeyVault)
3. Executar notebooks em sequência (ou agendar via Pipeline)

### 2️⃣ Azure ML Scripts

Scripts para treinamento e scoring do modelo de ML:

```python
# Submeter job de treinamento
cd ml/
jupyter notebook submit_train_job.ipynb
```

**Modelo:**
- **Classificação**: XGBoost (propensão de conversão)
- **Clustering**: K-Means (5 segmentos)
- **Métricas**: AUC-ROC, Precision@500, Silhouette Score

**Features:** 37 variáveis (idade, renda, UF, histórico, etc.)

### 3️⃣ Kubernetes Manifests

Configurações base para AKS (workload deployments estão nos repos backend/worker/frontend):

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/resourcequota.yaml
kubectl apply -f k8s/limitrange.yaml
kubectl apply -f k8s/networkpolicy.yaml
```

**Namespace:** `daycoval`

**Quotas:**
- CPU: 10 cores (2 pods x 2 CPU + margem)
- Memória: 20 Gi
- Pods: 20

### 4️⃣ Azure AI Search Index

Definição do índice para busca semântica de leads:

```json
{
  "name": "leads-index",
  "fields": [
    {"name": "id", "type": "Edm.String", "key": true},
    {"name": "lead_id", "type": "Edm.String", "filterable": true},
    {"name": "score", "type": "Edm.Double", "sortable": true},
    {"name": "cluster", "type": "Edm.String", "facetable": true},
    {"name": "content", "type": "Edm.String", "searchable": true},
    {"name": "contentVector", "type": "Collection(Edm.Single)", "vectorSearchable": true}
  ],
  "vectorSearch": {
    "algorithmConfigurations": [
      {
        "name": "hnsw-config",
        "kind": "hnsw",
        "hnswParameters": {
          "metric": "cosine",
          "m": 4,
          "efConstruction": 400,
          "efSearch": 500
        }
      }
    ]
  }
}
```

**Criar índice:**
```bash
az search index create --name leads-index \
  --service-name <search-service> \
  --resource-group <rg> \
  --fields @search-ai/leads-index.json
```

## 🔧 Pré-requisitos

- **Microsoft Fabric**: Workspace com Lakehouse configurado
- **Azure ML**: Workspace provisionado (Standard_D4_v3 compute)
- **AKS**: Cluster 1.28+ (3-5 nós)
- **Azure CLI**: v2.50+
- **kubectl**: v1.28+
- **Python**: 3.10+ (para testes locais)

## 📝 Variáveis de Ambiente

Notebooks Fabric e ML scripts requerem:

```python
# Microsoft Fabric
LAKEHOUSE_NAME = "leads_lakehouse"
WORKSPACE_ID = "<fabric-workspace-id>"

# Azure ML
SUBSCRIPTION_ID = "<subscription-id>"
RESOURCE_GROUP = "rg-daycoval-ml-prod"
AML_WORKSPACE_NAME = "aml-daycoval-prod"

# Azure Storage
STORAGE_ACCOUNT_NAME = "stdaycovamlprod"
CONTAINER_NAME = "ml-outputs"

# Azure Key Vault
KEY_VAULT_NAME = "kv-daycoval-hub"
```

## 🏗️ Arquitetura

```
┌─────────────────────────────────────────────────────────────┐
│  Microsoft Fabric                                           │
│  ├── 📊 Lakehouse: Bronze → Silver → Gold (Delta Lake)     │
│  └── 🔗 SQL Endpoint → Private Endpoint                     │
└───────────────────────────┬─────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│  Azure ML Workspace                                         │
│  ├── 🧠 Pipeline: train.py → score.py                       │
│  ├── 💾 Model Registry (MLflow)                             │
│  └── 📈 Batch Endpoint                                      │
└───────────────────────────┬─────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│  Blob Storage                                               │
│  └── 📦 scores.parquet (top 500 leads)                      │
└───────────────────────────┬─────────────────────────────────┘
                            │
                            ▼ (Event Grid: RunCompleted)
┌─────────────────────────────────────────────────────────────┐
│  Service Bus → Worker → Cosmos DB + AI Search              │
└─────────────────────────────────────────────────────────────┘
```

## 📚 Documentação Relacionada

- [Arquitetura Completa](../daycoval-priorizacao-leads/arquitetura-v2-fabric-ml.md)
- [README Principal](../daycoval-priorizacao-leads/README.md)
- [Guia do Usuário Final](../daycoval-priorizacao-leads/guia-usuario-final-agente.md)

## 📧 Contato

Time Tech Internal - Daycoval ML Team

---

**Versão**: 1.0.0  
**Última atualização**: Abril 2026
