# Infraestrutura Kubernetes

**Repositório:** `daycoval-priorizacao-leads-infra` (pasta `k8s/`)  
**Cluster:** `aks-daycoval-leads`  
**Resource Group:** `rg-proj-BI-GenAI`  
**Namespace:** `leads-prod`

---

## Visão Geral do Cluster

| Recurso | Valor |
|---|---|
| Cluster AKS | `aks-daycoval-leads` |
| Subscription | `Banco Daycoval Projeto BI GenAI (285ad866-7b35-4910-81db-ad1a2246f3e2)` |
| Tenant ID | `a248e98c-e980-4f94-9a79-e5c1f64a313f` (dayaccess.com.br) |
| Região | East US |
| API Server | **Privado** (requer `az aks command invoke`) |
| OIDC Issuer | Habilitado (Workload Identity) |
| Container Registry | `acrdaymlleadsprod1.azurecr.io` |

---

## Recursos Base (infra/k8s/)

### Namespace

```yaml
# k8s/namespace.yaml
apiVersion: v1
kind: Namespace
metadata:
  name: leads-prod
```

### ResourceQuota

Define limites de consumo de recursos para todo o namespace `leads-prod`.

```yaml
# k8s/resourcequota.yaml
apiVersion: v1
kind: ResourceQuota
metadata:
  name: leads-quota
  namespace: leads-prod
spec:
  hard:
    requests.cpu: ...
    requests.memory: ...
    limits.cpu: ...
    limits.memory: ...
```

### LimitRange

Define valores padrão de `requests` e `limits` para pods que não declaram explicitamente.

```yaml
# k8s/limitrange.yaml
apiVersion: v1
kind: LimitRange
metadata:
  name: leads-limits
  namespace: leads-prod
```

### NetworkPolicy

Política default: **deny-all ingress**, com exceções explícitas por serviço.

```
leads-prod namespace
┌──────────────────────────────────────────────────────────────┐
│                                                              │
│  [frontend] ──porta 80──→ (Ingress Controller)              │
│      │                                                       │
│      └──porta 8000──→ [backend]  ← apenas do frontend       │
│                            │                                 │
│  [worker]   (sem porta)    │                                 │
│  egress: ✓ irrestrito      │                                 │
│                            ▼                                 │
│             Azure Services (Cosmos, OpenAI, Search...)       │
└──────────────────────────────────────────────────────────────┘
```

**Regras por pod:**

| Pod | Ingress | Egress |
|---|---|---|
| `frontend` | Apenas do Ingress Controller | Apenas para `backend:8000` |
| `backend` | Apenas de pods com `app: frontend` na porta 8000 | Irrestrito (Azure services) |
| `worker` | Nenhum | Irrestrito (Azure services) |

---

## Deployments por Serviço

### Backend (`back-agent/k8s/deployment.yaml`)

```yaml
Image: acrdaymlleadsprod1.azurecr.io/daycoval-backend:IMAGE_TAG
Replicas: 1
Strategy: RollingUpdate (maxSurge: 0, maxUnavailable: 1)

Resources:
  requests: cpu=250m, memory=512Mi
  limits:   cpu=500m, memory=1Gi

Probes:
  readinessProbe: GET /health  (delay 20s, period 15s)
  livenessProbe:  GET /health  (delay 60s, period 30s)

ServiceAccount: backend-workload-identity
ConfigMap: leads-config-backend
Secret: backend-secrets
```

### Frontend (`fontend/k8s/deployment.yaml`)

```yaml
Image: acrdaymlleadsprod1.azurecr.io/daycoval-frontend:IMAGE_TAG
Replicas: 1
Strategy: RollingUpdate

Resources:
  requests: cpu=100m, memory=128Mi
  limits:   cpu=250m, memory=256Mi

Probes:
  readinessProbe: GET /  (delay 10s, period 10s)
  livenessProbe:  GET /  (delay 30s, period 30s)

ServiceAccount: (nenhum — sem acesso a Azure services)
```

### Worker (`worker/k8s/deployment.yaml`)

```yaml
Image: acrdaymlleadsprod1.azurecr.io/daycoval-worker:IMAGE_TAG
Replicas: 1  # consumer único — evitar processamento duplicado
Strategy: RollingUpdate

Resources:
  requests: cpu=250m,  memory=1Gi
  limits:   cpu=1000m, memory=4Gi   # suporte a DataFrames grandes

Probes: nenhuma (sem porta HTTP exposta)

ServiceAccount: worker-workload-identity
ConfigMap: leads-config-worker
```

---

## Workload Identity

Todos os pods que precisam de acesso a Azure services usam **Workload Identity** — sem API keys ou connection strings nos containers.

### Como funciona

```
Pod (ServiceAccount com annotation azure.workload.identity/client-id)
    │
    ▼ AKS injeta token OIDC projetado no pod
Azure AD valida token do OIDC Issuer do cluster
    │
    ▼ Troca por token de acesso da Managed Identity
Managed Identity (Client ID: d22fc8a6-e2af-41e5-b170-c44adf1bdcbb)
    │
    ▼ RBAC Azure
Acesso aos recursos sem armazenar credenciais
```

### Managed Identity e Role Assignments

| Role | Recurso |
|---|---|
| Key Vault Secrets User | `kv-daycoval-app-prod02` |
| Cosmos DB Built-in Data Contributor | `cosmos-daycoval-leads1` |
| Cognitive Services OpenAI User | `openai-daycoval-leads1` |
| Storage Blob Data Reader | `stdaymlleadsprod` |
| Search Index Data Contributor | `search-daycoval-leads1` |
| Azure Service Bus Data Receiver | `sb-daycoval-leads1` (worker) |

### ServiceAccounts

```yaml
# backend
apiVersion: v1
kind: ServiceAccount
metadata:
  name: backend-workload-identity
  namespace: leads-prod
  annotations:
    azure.workload.identity/client-id: "d22fc8a6-e2af-41e5-b170-c44adf1bdcbb"

# worker
apiVersion: v1
kind: ServiceAccount
metadata:
  name: worker-workload-identity
  namespace: leads-prod
  annotations:
    azure.workload.identity/client-id: "d22fc8a6-e2af-41e5-b170-c44adf1bdcbb"
```

---

## ConfigMaps e Secrets

### `leads-config-backend` (ConfigMap)

Variáveis não sensíveis injetadas no pod de backend:

```yaml
ENVIRONMENT: production
AZURE_AUTH_METHOD: managed_identity
AZURE_KEYVAULT_URL: https://kv-daycoval-app-prod02.vault.azure.net/
AZURE_OPENAI_ENDPOINT: https://openai-daycoval-leads1.openai.azure.com/
AZURE_OPENAI_RESPONSES_DEPLOYMENT_NAME: gpt-4.1
COSMOS_DB_ENDPOINT: https://cosmos-daycoval-leads1.documents.azure.com:443/
COSMOS_DB_DATABASE: leads_db
AZURE_SEARCH_ENDPOINT: https://search-daycoval-leads1.search.windows.net
AZURE_SEARCH_INDEX_NAME: leads-index
CORS_ORIGINS: https://leads.daycoval.com.br
```

### `leads-config-worker` (ConfigMap)

```yaml
ENVIRONMENT: production
AZURE_AUTH_METHOD: managed_identity
AZURE_KEYVAULT_URL: https://kv-daycoval-app-prod02.vault.azure.net/
AZURE_SERVICE_BUS_NAMESPACE: sb-daycoval-leads1.servicebus.windows.net
SERVICE_BUS_QUEUE_NAME: ml-completed
LEADS_INGESTION_QUEUE_NAME: leads-ingestion
INGESTION_BATCH_SIZE: "100"
COSMOS_DB_ENDPOINT: https://cosmos-daycoval-leads1.documents.azure.com:443/
BLOB_STORAGE_ACCOUNT_URL: https://stdaymlleadsprod.blob.core.windows.net
AZURE_SEARCH_ENDPOINT: https://search-daycoval-leads1.search.windows.net
```

### Secrets

Em produção, **não existem secrets K8s com valores sensíveis**. O backend e o worker buscam segredos diretamente do Key Vault via Workload Identity em tempo de execução.

O `backend-secrets` contém apenas o caminho do segredo no Key Vault (não o valor), ou é omitido completamente quando a Managed Identity tem acesso ao Key Vault.

---

## AppConfig Provider (Worker)

O worker usa o [Azure App Configuration Provider para Kubernetes](https://learn.microsoft.com/azure/azure-app-configuration/reference-kubernetes-provider):

```yaml
# k8s/appconfig-provider.yaml
apiVersion: azconfig.io/v1
kind: AzureAppConfigurationProvider
metadata:
  name: leads-worker-config
  namespace: leads-prod
spec:
  endpoint: https://appconfig-daycoval-leads.azconfig.io
  target:
    configMapName: leads-config-worker
```

---

## Deploy

### Pré-requisitos

```bash
# Login no Azure
az login
az account set --subscription "Banco Daycoval Projeto BI GenAI"

# Obter credenciais do cluster
az aks get-credentials \
  --resource-group rg-proj-BI-GenAI \
  --name aks-daycoval-leads
```

### Deploy via Script (recomendado)

```bash
cd daycoval-priorizacao-leads-infra
./deploy-dev.sh
```

O script `deploy-dev.sh`:
1. Verifica estado do cluster (se está desligado, avisa)
2. Faz `az acr build` para backend, frontend e worker
3. Substitui `IMAGE_TAG` nos manifests
4. Usa `az aks command invoke` para aplicar manifests (cluster privado)
5. Aguarda rollout dos deployments

### Deploy Manual

```bash
# Aplica recursos base (namespace, quotas, policies)
az aks command invoke \
  --resource-group RG-MCPP-DAYCOVAL-POC-EASTUS-001 \
  --name aks-daycoval-leads \
  --command "kubectl apply -f k8s/"

# Verifica pods
az aks command invoke \
  --resource-group RG-MCPP-DAYCOVAL-POC-EASTUS-001 \
  --name aks-daycoval-leads \
  --command "kubectl get pods -n leads-prod"
```

> **Cluster privado:** o API server do AKS não tem endpoint público. Todo `kubectl` precisa passar por `az aks command invoke` ou ser executado em uma VM/jumphost dentro da mesma VNet.

### Estratégia de atualização

Todos os deployments usam `RollingUpdate`:
- `maxSurge: 0` — não cria pod novo antes de encerrar o antigo (economiza recursos)
- `maxUnavailable: 1` — um pod pode ficar indisponível durante o update

Para serviços de baixo tráfego (1 réplica), isso significa breve indisponibilidade durante deploys.

---

## Monitoramento

| Ferramenta | Uso |
|---|---|
| Azure Monitor / Container Insights | Métricas e logs dos pods |
| Azure Log Analytics | Queries de logs agregados |
| Cosmos DB Metrics | Throughput, latência, erros por container |
| Service Bus Metrics | Dead letter queue, latência de mensagens |
| Application Insights (opcional) | Tracing distribuído end-to-end |

### Verificar saúde do cluster

```bash
# Pods rodando
az aks command invoke -g RG-MCPP-DAYCOVAL-POC-EASTUS-001 -n aks-daycoval-leads \
  --command "kubectl get pods -n leads-prod"

# Logs do backend
az aks command invoke -g RG-MCPP-DAYCOVAL-POC-EASTUS-001 -n aks-daycoval-leads \
  --command "kubectl logs -n leads-prod deploy/backend --tail=100"

# Logs do worker
az aks command invoke -g RG-MCPP-DAYCOVAL-POC-EASTUS-001 -n aks-daycoval-leads \
  --command "kubectl logs -n leads-prod deploy/worker --tail=100"
```
