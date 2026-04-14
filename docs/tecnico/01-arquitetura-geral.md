# Arquitetura Geral — Daycoval Priorização de Leads

## Visão de Sistema

O sistema de priorização de leads da Daycoval é composto por quatro serviços principais, um pipeline de dados ETL/ML e uma camada de infraestrutura compartilhada no Azure/Kubernetes.

```
┌─────────────────────────────────────────────────────────────────────┐
│                       Usuário Final (Gerente)                        │
└────────────────────────────┬────────────────────────────────────────┘
                             │ HTTPS (browser)
                             ▼
┌────────────────────────────────────────────────────────────────────┐
│               Frontend — React + Nginx SPA                          │
│        daycoval-priorizacao-leads-fontend  (Port 80)                │
│        Image: acrdaymlleadsprod1.azurecr.io/daycoval-frontend      │
└────────────────────────────┬───────────────────────────────────────┘
                             │ HTTP/REST (JWT Bearer) via /api/*
                             ▼
┌────────────────────────────────────────────────────────────────────┐
│             Backend Agent — FastAPI                                  │
│        daycoval-priorizacao-leads-back-agent (Port 8000)            │
│        Image: acrdaymlleadsprod1.azurecr.io/daycoval-backend       │
│                                                                      │
│  ┌────────────────────────────────────────────────────────────┐     │
│  │  Agent Framework (20+ ferramentas de leads)                 │     │
│  │  ↳ Azure OpenAI gpt-4.1 (respostas em linguagem natural)   │     │
│  │  ↳ Cosmos DB (consultas leads, métricas, aprovados)        │     │
│  │  ↳ Azure AI Search (busca semântica + full-text)           │     │
│  └────────────────────────────────────────────────────────────┘     │
│  Sessões + Histórico: Cosmos DB (sessions + messages)                │
└────┬──────────────┬─────────────────┬──────────────────────────────┘
     │              │                 │
     ▼              ▼                 ▼
 Cosmos DB    Azure OpenAI       AI Search
 (sessions,    gpt-4.1          (leads-index)
  leads,
  metrics)

┌────────────────────────────────────────────────────────────────────┐
│              Worker — Async Consumer                                 │
│         daycoval-priorizacao-leads-worker (sem porta HTTP)          │
│         Image: acrdaymlleadsprod1.azurecr.io/daycoval-worker       │
│                                                                      │
│  Consumer 1: ml-completed queue                                      │
│  ├─ Lê parquet de Blob Storage (leads pontuados)                    │
│  ├─ Divide em lotes ≤ 100 registros                                 │
│  └─ Publica em leads-ingestion queue                                │
│                                                                      │
│  Consumer 2: leads-ingestion queue                                   │
│  ├─ Mapeamento de campos UPPER_SNAKE → camelCase                    │
│  ├─ Upsert no Cosmos DB (container: leads)                          │
│  └─ Indexação em Azure AI Search (leads-index)                      │
└────┬──────────────┬─────────────────┬──────────────────────────────┘
     │              │                 │
     ▼              ▼                 ▼
 Service Bus   Cosmos DB         AI Search
 (ml-completed, (leads,           (leads-index)
  leads-         model_metrics,
  ingestion)     approved_leads)

┌────────────────────────────────────────────────────────────────────┐
│            Infra — Fabric ETL + Azure ML Pipeline                   │
│            daycoval-priorizacao-leads-infra                         │
│                                                                      │
│  01_ingest_excel → 02_transform → 03_build_features →               │
│  04_publish_to_storage → 05_trigger_aml_score                       │
│                         ↓                                            │
│               Azure ML Batch Scoring                                 │
│                         ↓                                            │
│               Blob Storage (parquets pontuados)                      │
│                         ↓                                            │
│               Service Bus (ml-completed) ──────────────→ Worker     │
└────────────────────────────────────────────────────────────────────┘
```

---

## Componentes e Responsabilidades

| Componente | Repositório | Responsabilidade |
|---|---|---|
| **Frontend** | `daycoval-priorizacao-leads-fontend` | SPA React para chat com o agente |
| **Backend Agent** | `daycoval-priorizacao-leads-back-agent` | API REST + orquestração do agente IA |
| **Worker** | `daycoval-priorizacao-leads-worker` | Ingestão assíncrona de leads pontuados |
| **Infra ETL** | `daycoval-priorizacao-leads-infra` | K8s base, Fabric notebooks, Azure ML |

---

## Fluxo de Dados Completo

### 1. Pipeline ETL → ML (fora do horário de demanda)

```
Fonte de Dados (Excel/API)
    │
    ▼ Fabric Notebook 01
  Raw Container (Data Lake Gen2)
    │
    ▼ Fabric Notebook 02
  Staging Container (regras de negócio aplicadas)
    │
    ▼ Fabric Notebook 03
  Features Table (engenharia de atributos)
    │
    ▼ Fabric Notebook 04
  Blob Storage: azureml/lead_data.parquet
    │
    ▼ Fabric Notebook 05
  Azure ML Batch Scoring Job
    │
    ▼
  Blob Storage: lead_data.parquet (pontuado) + lead_statistics.parquet
    │
    ▼ Service Bus: ml-completed
  Worker Consumer 1
    │
    ▼ Service Bus: leads-ingestion
  Worker Consumer 2
    │
    ┌───────────────────────────┐
    ▼                           ▼
Cosmos DB                  Azure AI Search
(leads container)          (leads-index)
```

### 2. Consulta em Tempo Real (usuário via chat)

```
Usuário digita pergunta no Frontend
    │
    ▼ POST /sessions/{id}/chat
  Backend Agent recebe mensagem
    │
    ▼ Agent Framework
  OpenAI gpt-4.1 decide quais ferramentas usar
    │
    ▼ invoca tools (get_top_leads, search_lead_by_name, etc.)
    │
    ├─→ Cosmos DB (consulta direta por filtros, métricas)
    ├─→ Azure AI Search (busca textual/semântica)
    │
    ▼ OpenAI gpt-4.1 consolida a resposta
    │
    ▼ ChatResponse (reply em markdown)
  Frontend renderiza com react-markdown
```

---

## Serviços Azure Compartilhados

| Serviço | Endpoint / Nome | Uso |
|---|---|---|
| Azure Cosmos DB | `cosmos-daycoval-leads1.documents.azure.com` | Leads, sessões, mensagens, métricas |
| Azure AI Search | `search-daycoval-leads1.search.windows.net` | Busca full-text + semântica em leads |
| Azure OpenAI | `openai-daycoval-leads1.openai.azure.com` | Modelo gpt-4.1 para o agente IA |
| Azure Service Bus | `sb-daycoval-leads1.servicebus.windows.net` | Filas: ml-completed, leads-ingestion |
| Azure Blob Storage | `stdaymlleadsprod.blob.core.windows.net` | Parquets ML (input/output) |
| Azure Key Vault | `kv-daycoval-app-prod02.vault.azure.net` | Segredos em produção |
| Azure Container Registry | `acrdaymlleadsprod1.azurecr.io` | Imagens Docker |
| AKS Cluster | `aks-daycoval-leads` | Kubernetes (namespace: leads-prod) |

---

## Autenticação e Segurança

### Workload Identity (padrão de produção)

Todos os pods autenticam serviços Azure via **Workload Identity** (OIDC Federation), eliminando API keys ou connection strings no ambiente de execução.

```
Pod (ServiceAccount federado)
    │
    ▼ Token OIDC (AKS ISSUER)
Azure AD / Entra ID
    │
    ▼ federated credential → Managed Identity
    │  Client ID: d22fc8a6-e2af-41e5-b170-c44adf1bdcbb
    │
    ▼ RBAC role assignments
    ├─ Key Vault Secrets User
    ├─ Cosmos DB Built-in Data Contributor
    ├─ Cognitive Services OpenAI User
    ├─ Storage Blob Data Reader
    └─ Search Index Data Contributor
```

### Dual-Mode Config

Todos os serviços Python suportam dois modos:

| Modo | Detecção | Segredos |
|---|---|---|
| `local` | `ENVIRONMENT=local` | `.env` + python-dotenv |
| `production` | `ENVIRONMENT=production` | Key Vault via Managed Identity |

### Autenticação de Usuários (PoC)

O backend usa JWT HS256 com credenciais hardcoded (`daycoval`, `daycoval1`, `daycoval2`, `admin`). **Para produção, substituir por Azure AD / Entra ID.**

---

## Topologia de Rede (Kubernetes)

```
Namespace: leads-prod
┌────────────────────────────────────────────────────────┐
│                                                        │
│  ┌──────────────┐   porta 80   ┌─────────────────┐    │
│  │   frontend   │ ──────────→  │    (ingress)    │    │
│  └──────┬───────┘              └─────────────────┘    │
│         │ porta 8000                                   │
│         ▼                                              │
│  ┌──────────────┐                                      │
│  │   backend    │ ←── apenas do frontend               │
│  └──────────────┘   (NetworkPolicy)                    │
│                                                        │
│  ┌──────────────┐                                      │
│  │    worker    │  sem porta exposta                   │
│  │  (egress ✓)  │  egress irrestrito (Azure services)  │
│  └──────────────┘                                      │
│                                                        │
└────────────────────────────────────────────────────────┘
```

NetworkPolicy:
- Frontend: apenas ingress do controlador de ingress
- Backend: apenas ingress de pods com label `app: frontend`
- Worker: sem ingress, egress irrestrito

---

## Deploy

O deploy é realizado **exclusivamente via CI/CD** através do GitHub Actions.

### Fluxo de Deploy (GitHub Actions)

```
Push para branch → GitHub Actions Workflow
    │
    ▼ Build Stage
  1. Docker build (backend, frontend, worker)
  2. Docker tag com SHA do commit
  3. Push para acrdaymlleadsprod1.azurecr.io
    │
    ▼ Deploy Stage
  4. Substitui IMAGE_TAG nos manifests K8s
  5. az aks command invoke kubectl apply (cluster privado)
  6. Aguarda RollingUpdate completar
    │
    ▼ Verificação
  7. Verifica pods em Ready state
  8. Health checks (readiness probes)
```

**Strategy:** RollingUpdate (maxSurge: 0, maxUnavailable: 1) — zero downtime

> **Nota:** O API server do AKS é privado; todos os comandos `kubectl` são executados via `az aks command invoke` pela pipeline de CI/CD.

---

## Documentação Relacionada

- [02-api-backend-agent.md](./02-api-backend-agent.md) — Referência completa da API REST
- [03-worker-processamento.md](./03-worker-processamento.md) — Worker e fluxo de ingestão
- [04-frontend.md](./04-frontend.md) — Guia técnico do frontend
- [05-infra-kubernetes.md](./05-infra-kubernetes.md) — Kubernetes: manifests e configurações
- [06-pipeline-fabric-ml.md](./06-pipeline-fabric-ml.md) — Pipeline Fabric ETL + Azure ML
