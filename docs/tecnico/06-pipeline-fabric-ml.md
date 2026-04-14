# Pipeline de Dados — Fabric ETL + Azure ML

**Repositório:** `daycoval-priorizacao-leads-infra` (pastas `fabric/` e `ml/`)  
**Plataformas:** Microsoft Fabric (Notebooks) + Azure Machine Learning  
**Linguagem:** Python (PySpark / Pandas)

---

## Visão Geral

O pipeline é responsável por transformar dados brutos de clientes (Excel/API) em leads pontuados e disponibilizá-los no Cosmos DB e Azure AI Search para consulta pelo agente IA.

```
Fonte (Excel / API)
    │
    ▼  Notebook 01: ingest_excel_to_raw
  Data Lake Gen2 — Raw Container
    │
    ▼  Notebook 02: transform_raw_to_staging
  Data Lake Gen2 — Staging Container
    │
    ▼  Notebook 03: build_features
  Delta Table — Features
    │
    ▼  Notebook 04: publish_to_storage
  Blob Storage — azureml/lead_data.parquet
    │
    ▼  Notebook 05: trigger_aml_score
  Azure ML — Batch Scoring Job
    │
    ├── Blob: lead_data.parquet (pontuado)
    ├── Blob: lead_statistics.parquet
    └── Blob: lead-approved.parquet
    │
    ▼  Service Bus: ml-completed
  Worker → Cosmos DB + AI Search
```

---

## Notebooks Fabric

### 01 — `ingest_excel_to_raw`

**Objetivo:** Ingerir dados brutos da fonte (Excel) no Raw Container do Data Lake.

**Entradas:**
- Arquivo XLS/XLSX em caminho configurável
- Suporte a múltiplas abas/fontes

**Processamento:**
- Leitura do Excel com pandas ou PySpark
- Renomeação de colunas para padrão consistente
- Conversão de tipos básicos (datas, números)
- Sem aplicação de regras de negócio

**Saída:**
- Parquet ou Delta na camada Raw do Data Lake Gen2
- Particionado por data de carga

**Quando executar:** Sempre que novos dados de entrada estiverem disponíveis (manual ou agendado no Fabric).

---

### 02 — `transform_raw_to_staging`

**Objetivo:** Aplicar qualidade de dados e regras de negócio básicas.

**Entradas:**
- Raw Container (saída do Notebook 01)

**Processamento:**
- Verificações de qualidade: valores nulos, duplicatas, faixa de datas
- Deduplicação por chave de negócio (`IDSIMULACAO`)
- Regras de threshold: valores mínimos de faturamento, datas válidas
- Padronização de categorias (nichos, classificações)
- Remoção de registros inválidos com log de rejeição

**Saída:**
- Delta Table na camada Staging
- Log de registros rejeitados

---

### 03 — `build_features`

**Objetivo:** Engenharia de atributos para o modelo ML.

**Entradas:**
- Staging Container (saída do Notebook 02)

**Processamento:**
- **Atributos derivados:**
  - Idade da empresa (data atual - data de abertura)
  - Tempo como cliente (data atual - data de cadastro)
  - Indicadores de risco compostos
- **Agregações:**
  - Faturamento médio mensal (trailing 3/6/12 meses)
  - Somas acumuladas de movimentação
- **Transformações para ML:**
  - Normalização/escalonamento de variáveis numéricas
  - Codificação de variáveis categóricas (one-hot ou ordinal)
  - Preenchimento de valores ausentes com estratégia definida por feature

**Saída:**
- Delta Table de Features pronta para o modelo

---

### 04 — `publish_to_storage`

**Objetivo:** Exportar features para o Blob Storage no formato esperado pelo Azure ML.

**Entradas:**
- Delta Table de Features (saída do Notebook 03)

**Processamento:**
- Conversão para formato Parquet (PyArrow)
- Particionamento por data de upload / coorte
- Upload para Blob Storage

**Saída:**
```
Blob Storage: stdaymlleadsprod.blob.core.windows.net
  └── azureml/
```
      ├── lead_data.parquet         # dados do modelo (input)
      ├── lead_statistics.parquet   # estatísticas da base
      └── lead-approved.parquet     # leads pré-aprovados
```

---

### 05 — `trigger_aml_score`

**Objetivo:** Submeter job de scoring batch ao Azure ML e notificar o Worker.

**Entradas:**
- Parquets no Blob Storage (saída do Notebook 04)
- Modelo treinado registrado no Azure ML Registry

**Processamento:**
1. Autentica no Azure ML Workspace via Managed Identity ou SP
2. Carrega o modelo do registry (nome + versão configuráveis)
3. Cria `BatchEndpoint` ou `ParallelRunStep` para scoring
4. Submete o job apontando para os parquets de input
5. Aguarda conclusão do job (polling ou callback)
6. Publica mensagem na fila Service Bus `ml-completed`:

```json
{
  "job_id": "aml-job-20260402-001",
  "blob_url": "https://stdaymlleadsprod01.blob.core.windows.net/azureml/outputs/lead_data.parquet",
  "statistics_url": "https://stdaymlleadsprod01.blob.core.windows.net/azureml/outputs/lead_statistics.parquet",
  "approved_url": "https://stdaymlleadsprod01.blob.core.windows.net/azureml/outputs/lead-approved.parquet",
  "timestamp": "2026-04-02T10:00:00Z"
}
```

**Auth:**
- Produção: Managed Identity do Fabric Workspace
- Desenvolvimento/teste: Service Principal (ver `test_aml_connection.py`)

---

## Azure ML — Modelo de Scoring

### Arquivos relevantes (`ml/` e `fabric-azureml/azureml/`)

| Arquivo | Descrição |
|---|---|
| `train.py` | Script de treinamento do modelo (scikit-learn / XGBoost) |
| `score.py` | Script de inferência para batch endpoint |
| `environment.yml` | Conda environment para o Azure ML compute |
| `submit_score_job.ipynb` | Notebook para submissão manual do job de scoring |

### Configuração do Workspace AML

| Recurso | Valor |
|---|---|
| Workspace | `mlw-daycoval-leads` |
| Resource Group | `rg-proj-BI-GenAI` |
| Subscription | `Banco Daycoval Projeto BI GenAI` |
| Compute Cluster | configurável no job |
| Model Registry | registrado via `mlflow` ou SDK |
| Output Container | `azureml/outputs/` |

### Score Script (`score.py`)

```python
# Contrato do script de scoring
def init():
    # Carrega modelo do Azure ML registry
    # Inicializa pipeline de pré-processamento

def run(mini_batch):
    # Recebe lista de arquivos parquet
    # Aplica modelo → retorna DataFrame com scores
    # Campos adicionados:
    #   - pontuacaoCredito (float): score do modelo
    #   - scoreOriginacao (float): score complementar
    #   - classificacaoRisco (str): Baixo/Médio/Alto
    #   - etapa (str): cluster do lead
    return results
```

### Campos Adicionados pelo Scoring

| Campo | Tipo | Descrição |
|---|---|---|
| `pontuacaoCredito` | float | Score principal (0–1000) |
| `scoreOriginacao` | float | Score de originação (0–1) |
| `classificacaoRisco` | string | `Baixo` / `Médio` / `Alto` |
| `etapa` | string | Cluster/estágio do lead |
| `motivosStatus` | string | Explicação textual do score |

---

## Pipeline Local (`local-pipeline/`)

Scripts para execução e análise local, sem necessidade do ambiente Fabric:

| Script | Descrição |
|---|---|
| `analyze_k.py` | Análise do número ótimo de clusters K-Means (Elbow Method, Silhouette) |
| *(outros scripts)* | Análises exploratórias e validações |

Úteis para data scientists validarem o comportamento do modelo antes de re-treinar.

---

## Validação de Conexão AML (`test_aml_connection.py`)

Script para testar conectividade com o Azure ML Workspace via Service Principal:

```bash
cd daycoval-priorizacao-leads-infra
python test_aml_connection.py \
  --tenant-id <TENANT_ID> \
  --client-id <CLIENT_ID> \
  --client-secret <CLIENT_SECRET> \
  --subscription-id d6c6d15e-ecc4-423d-88f7-3492279ebcb7 \
  --workspace-name stdaymlleadsprod01 \
  --resource-group RG-MCPP-DAYCOVAL-POC-EASTUS-001
```

Valida:
- Obtenção de token OAuth2 (MSAL)
- Conexão com Azure ML Workspace
- Listagem de experimentos e modelos registrados

---

## Azure AI Search — Schema Detalhado

Definido em `search-ai/` e aplicado pelo Worker na inicialização.

### Configuração do Índice

```python
index_name = "leads-index"
analyzer = "pt.microsoft"      # analisador para português
```

### Scoring Profile `leads-boost`

| Campo | Peso | Tipo de boost |
|---|---|---|
| `pontuacaoCredito` | 3.0 | Linear (magnitude) |
| `faturamentoMensal` | 1.0 | Linear (magnitude) |

### Semantic Configuration `leads-semantic`

| Role | Campo |
|---|---|
| Title | `nomeEmpresa` |
| Content | `nomeSocio`, `nichoCliente`, `motivosStatus` |
| Keywords | `classificacaoRisco`, `etapa`, `scoreOriginacao` |

---

## Agendamento e Orquestração

O pipeline pode ser executado de duas formas:

### Manual (Fabric Workspace)

1. Abrir Fabric Workspace no portal Microsoft Fabric
2. Executar notebooks na ordem: 01 → 02 → 03 → 04 → 05
3. Monitorar execução no Fabric Monitoring Hub

### Automático (Fabric Pipeline / Data Factory)

Criar um Fabric Pipeline encadeando os 5 notebooks com dependência sequencial e trigger agendado (ex: diário às 06h00).

```
Fabric Pipeline: leads-daily-pipeline
    ├── Activity 01: Run 01_ingest_excel_to_raw
    ├── Activity 02: Run 02_transform_raw_to_staging  (on success: 01)
    ├── Activity 03: Run 03_build_features            (on success: 02)
    ├── Activity 04: Run 04_publish_to_storage        (on success: 03)
    └── Activity 05: Run 05_trigger_aml_score         (on success: 04)
```

---

## Ciclo de Atualização dos Leads

```
Dia 1: Pipeline roda às 06h00
    → Azure ML scoring conclui ~30min
    → Service Bus ml-completed publicado
    → Worker ingere leads em ~5-15min
    → Frontend mostra leads atualizados
```

O tempo total do pipeline raw → leads disponíveis é tipicamente **45-90 minutos** dependendo do volume de dados e capacidade do compute AML.
