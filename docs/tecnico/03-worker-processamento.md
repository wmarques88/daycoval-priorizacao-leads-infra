# Worker — Processamento e Ingestão de Dados

**Repositório:** `daycoval-priorizacao-leads-worker`  
**Runtime:** Python 3.11 / asyncio  
**Função:** Consumidor assíncrono de filas Service Bus; processa leads pontuados pelo Azure ML e os ingere no Cosmos DB e Azure AI Search.

---

## Visão Geral

O Worker é um processo de longa duração que roda dois consumers em paralelo:

```
┌──────────────────────────────────────────────────────────────┐
│                        main.py (asyncio)                      │
│                                                               │
│  asyncio.gather(                                              │
│      consumer_ml_completed.start(),                           │
│      consumer_leads_ingestion.start()                         │
│  )                                                            │
│                                                               │
│  Signal Handlers: SIGTERM / SIGINT → graceful shutdown        │
└──────────────────────────────────────────────────────────────┘
```

### Consumer 1 — `ml-completed`

Responsável por:
1. Receber mensagem de conclusão de scoring do Azure ML
2. Ler o arquivo Parquet de Blob Storage
3. Dividir em lotes de até 100 leads
4. Publicar cada lote na fila `leads-ingestion`
5. Mover o arquivo Blob para a pasta `processados/`
6. Registrar evento no Cosmos DB (container `worker_events`)

### Consumer 2 — `leads-ingestion`

Responsável por:
1. Receber lote de leads da fila `leads-ingestion`
2. Mapear campos: `UPPER_SNAKE_CASE` → `camelCase`
3. Upsert no Cosmos DB (container `leads`)
4. Indexar em Azure AI Search (`leads-index`)
5. Operações 3 e 4 executadas em paralelo (`asyncio.gather`)

---

## Fluxo Detalhado

```
Azure ML Pipeline conclui scoring
          │
          ▼ publica mensagem
  Service Bus: ml-completed
  {
    "blob_url": "https://stdaymlleadsprod01.blob.core.windows.net/azureml/outputs/lead_data.parquet",
    "statistics_url": "...",
    "approved_url": "...",
    "job_id": "aml-job-20260402-001"
  }
          │
          ▼ Consumer 1 (MessageProcessor)
  1. Faz download do parquet (BlobReader)
  2. Lê com pandas.read_parquet()
  3. Split em lotes de ≤ 100 linhas
  4. Para cada lote:
     │
     ▼ publica
  Service Bus: leads-ingestion
  {
    "leads": [ { "IDSIMULACAO": 1, "NOME_EMPRESA": "...", ... } ],
    "batch_index": 0,
    "total_batches": 12,
    "job_id": "aml-job-20260402-001"
  }
  5. Move blob: outputs/ → processados/
  6. Registra evento no Cosmos DB
          │
          ▼ Consumer 2 (IngestionQueueProcessor)
  Para cada lote recebido:
  1. Mapeia campos (ex: IDSIMULACAO → idSimulacao)
  2. asyncio.gather(
       cosmos_upsert(leads),
       search_index(leads)
     )
          │
          ├──────────────────────────────┐
          ▼                              ▼
  Cosmos DB: leads container     AI Search: leads-index
  (partition key: /idSimulacao)  (scoring profile: crédito + faturamento)
```

---

## Módulos

### `main.py`

Ponto de entrada. Cria dois `ServiceBusConsumer`, inicia com `asyncio.gather`, registra handlers de sinal para shutdown gracioso.

```python
# Comportamento de shutdown
async def shutdown():
    # Completa mensagens em processamento
    # Fecha conexões com Service Bus
    # Aguarda consumers finalizarem
```

### `worker/consumer.py` — `ServiceBusConsumer`

Classe genérica de consumo de filas.

| Atributo | Descrição |
|---|---|
| `queue_name` | Nome da fila Service Bus |
| `processor` | Instância de `MessageProcessor` ou `IngestionQueueProcessor` |
| `max_concurrent_calls` | Concorrência máxima (default: 5) |
| `prefetch_count` | Pré-fetch de mensagens (default: 10) |

**Dead Letter:** mensagens que excedem o número máximo de tentativas são enviadas para a dead-letter queue automaticamente.

### `worker/processor.py` — `MessageProcessor`

Processa mensagens da fila `ml-completed`.

**Responsabilidades:**
- `read_parquet_from_blob(blob_url)` — faz download e parseia o parquet
- Divide o DataFrame em lotes de `INGESTION_BATCH_SIZE` (padrão: 100)
- Publica lotes em `leads-ingestion` como JSON (gzip opcional)
- `move_blob(source_url, destination_folder)` — move o arquivo para `processados/`
- Registra evento no Cosmos DB container `worker_events`

### `worker/ingestion_processor.py` — `IngestionQueueProcessor`

Processa mensagens da fila `leads-ingestion`.

**Mapeamento de campos:**

| Campo no Parquet | Campo no Cosmos/Search |
|---|---|
| `IDSIMULACAO` | `idSimulacao` |
| `NOME_EMPRESA` | `nomeEmpresa` |
| `NOME_SOCIO` | `nomeSocio` |
| `PONTUACAO_CREDITO` | `pontuacaoCredito` |
| `FATURAMENTO_MENSAL` | `faturamentoMensal` |
| `NICHO_CLIENTE` | `nichoCliente` |
| `CLASSIFICACAO_RISCO` | `classificacaoRisco` |
| `ETAPA` | `etapa` |
| `SCORE_ORIGINACAO` | `scoreOriginacao` |
| `MOTIVOS_STATUS` | `motivosStatus` |
| *(todos os demais campos)* | *mesma regra UPPER\_SNAKE → camelCase* |

### `worker/blob_reader.py` — `BlobReader`

Utilitários para Blob Storage.

| Função | Descrição |
|---|---|
| `read_parquet_from_blob(url)` | Download + parse do parquet |
| `read_json_from_blob(url)` | Download + parse de JSON |
| `move_blob(source, dest_folder)` | Move blob (server-side copy ou stream copy) |
| `parse_blob_url(url)` | Extrai container e path da URL |
| `blob_path_from_url(url)` | Retorna apenas o path do blob |

**Autenticação blob:**
- Se `BLOB_STORAGE_ACCOUNT_KEY` definida → SharedKey (local/dev)
- Se vazia → `DefaultAzureCredential` (Managed Identity em produção)

### `worker/search_index.py`

Cria o índice `leads-index` no Azure AI Search de forma idempotente na inicialização.

**Schema do índice:**

| Campo | Tipo | Análise | Filterable | Sortable |
|---|---|---|---|---|
| `idSimulacao` | Edm.String | — | sim | — |
| `nomeEmpresa` | Edm.String | pt-microsoft | — | — |
| `nomeSocio` | Edm.String | pt-microsoft | — | — |
| `pontuacaoCredito` | Edm.Double | — | sim | sim |
| `faturamentoMensal` | Edm.Double | — | sim | sim |
| `nichoCliente` | Edm.String | pt-microsoft | sim | — |
| `classificacaoRisco` | Edm.String | — | sim | — |
| `etapa` | Edm.String | — | sim | — |
| `scoreOriginacao` | Edm.Double | — | sim | sim |
| `motivosStatus` | Edm.String | pt-microsoft | — | — |

**Scoring Profile** (`leads-boost`):
- `pontuacaoCredito`: peso **3x**
- `faturamentoMensal`: peso **1x**

**Semantic Configuration** (`leads-semantic`):
- Title field: `nomeEmpresa`
- Content fields: `nomeSocio`, `nichoCliente`, `motivosStatus`
- Keyword fields: `classificacaoRisco`, `etapa`, `scoreOriginacao`

---

## Configuração de Ambiente

| Variável | Descrição | Padrão |
|---|---|---|
| `ENVIRONMENT` | `local` \| `production` | `local` |
| `AZURE_KEYVAULT_URL` | URL do Key Vault | — |
| `SERVICE_BUS_CONNECTION_STRING` | String de conexão (dev only) | — |
| `SERVICE_BUS_QUEUE_NAME` | Fila principal | `ml-completed` |
| `SERVICE_BUS_MAX_CONCURRENT_CALLS` | Concorrência consumer 1 | `5` |
| `SERVICE_BUS_PREFETCH_COUNT` | Pré-fetch consumer 1 | `10` |
| `AZURE_SERVICE_BUS_NAMESPACE` | Namespace (prod, Managed Identity) | `sb-daycoval-leads1.servicebus.windows.net` |
| `LEADS_INGESTION_QUEUE_NAME` | Fila de ingestão | `leads-ingestion` |
| `INGESTION_BATCH_SIZE` | Tamanho do lote | `100` |
| `COSMOS_DB_ENDPOINT` | Endpoint Cosmos DB | — |
| `COSMOS_DB_DATABASE` | Database | `leads_db` |
| `COSMOS_DB_LEADS_CONTAINER` | Container leads | `leads` |
| `COSMOS_DB_STATISTICS_CONTAINER` | Container métricas | `model_metrics` |
| `COSMOS_DB_APPROVED_CONTAINER` | Container aprovados | `approved_leads` |
| `BLOB_STORAGE_ACCOUNT_URL` | URL da conta de storage | `https://stdaymlleadsprod.blob.core.windows.net` |
| `BLOB_CONTAINER_NAME` | Container blob | `azureml` |
| `BLOB_STORAGE_ACCOUNT_KEY` | Chave SharedKey (vazio = Managed Identity) | — |
| `BLOB_LEAD_DATA_PATH` | Path do parquet de leads | `lead_data.parquet` |
| `BLOB_LEAD_STATISTICS_PATH` | Path de estatísticas | `lead_statistics.parquet` |
| `BLOB_LEAD_APPROVED_PATH` | Path de aprovados | `lead-approved.parquet` |
| `BLOB_PROCESSED_FOLDER` | Pasta destino após processamento | `processados` |
| `AZURE_SEARCH_ENDPOINT` | Endpoint AI Search | `https://search-daycoval-leads.search.windows.net` |
| `AZURE_SEARCH_INDEX_NAME` | Nome do índice | `leads-index` |
| `AZURE_SEARCH_ADMIN_KEY` | Admin key (vazio = Managed Identity) | — |

---

## Tratamento de Erros e Resiliência

| Cenário | Comportamento |
|---|---|
| Falha ao ler blob | Mensagem retorna para a fila (retry automático do Service Bus) |
| Falha parcial no Cosmos | Exceção propagada → rollback, mensagem volta para fila |
| Falha parcial no Search | Exceção propagada → mensagem volta para fila, Cosmos pode ter sido atualizado |
| Max retries atingido | Mensagem vai para Dead Letter Queue |
| SIGTERM recebido | Worker completa mensagens em andamento antes de encerrar |
| `content_type: gzip` | Consumidor descomprime automaticamente antes de parsear JSON |

> **Aviso:** A operação `asyncio.gather(cosmos_upsert, search_index)` não é transacional. Em caso de falha do Search após sucesso do Cosmos, o dado fica no Cosmos mas não no índice. Uma nova ingestão do mesmo registro resolve via upsert idempotente.

---

## Executando Localmente

```bash
cd daycoval-priorizacao-leads-worker

python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Configurar variáveis
cp .env.example .env
# Editar .env

python main.py
```

---

## Testes

```bash
pip install -r requirements-test.txt
pytest tests/ -v
```

| Arquivo de Teste | Cobertura |
|---|---|
| `tests/test_processor.py` | MessageProcessor, leitura de blob, publicação em fila |
| `tests/test_ingestion_processor.py` | Mapeamento de campos, upsert Cosmos, indexação Search |
| `tests/conftest.py` | Fixtures: mock Service Bus, mock Cosmos, mock Search |
