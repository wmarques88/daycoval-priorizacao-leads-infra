# API Reference — Backend Agent

**Repositório:** `daycoval-priorizacao-leads-back-agent`  
**Runtime:** FastAPI 0.115+ / Python 3.11  
**Base URL (produção):** `https://leads.daycoval.com.br/api`  
**Base URL (local):** `http://localhost:8000`

---

## Autenticação

O backend usa **JWT Bearer Token (HS256)**. O token deve ser enviado em todas as requisições autenticadas no header:

```
Authorization: Bearer <token>
```

### POST /auth/login

Autentica usuário e retorna token JWT.

**Request** (`application/x-www-form-urlencoded` — OAuth2PasswordRequestForm):

| Campo | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `username` | string | sim | Nome de usuário |
| `password` | string | sim | Senha |

**Response 200:**
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer"
}
```

**Response 401:**
```json
{ "detail": "Credenciais inválidas" }
```

---

### GET /auth/me

Retorna informações do usuário autenticado.

**Headers:** `Authorization: Bearer <token>` (obrigatório)

**Response 200:**
```json
{
  "username": "daycoval",
  "role": "user"
}
```

---

## Sessões

As sessões armazenam o contexto do agente e o histórico de mensagens. Cada sessão persiste no Cosmos DB com TTL de 90 dias.

### POST /sessions

Cria uma nova sessão de chat.

**Headers:** `Authorization: Bearer <token>`

**Request Body (JSON, opcional):**
```json
{
  "name": "Análise Leads Março"
}
```

**Response 201:**
```json
{
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "name": "Análise Leads Março",
  "username": "daycoval",
  "created_at": "2026-04-02T10:30:00Z",
  "updated_at": "2026-04-02T10:30:00Z",
  "turn_count": 0
}
```

---

### GET /sessions

Lista todas as sessões do usuário autenticado, ordenadas por `updated_at` decrescente.

**Headers:** `Authorization: Bearer <token>`

**Response 200:**
```json
[
  {
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "name": "Análise Leads Março",
    "username": "daycoval",
    "created_at": "2026-04-02T10:30:00Z",
    "updated_at": "2026-04-02T11:45:00Z",
    "turn_count": 5
  }
]
```

---

### GET /sessions/{session_id}

Retorna metadados de uma sessão específica.

**Headers:** `Authorization: Bearer <token>`

**Path Params:**

| Param | Tipo | Descrição |
|---|---|---|
| `session_id` | UUID | ID da sessão |

**Response 200:** (mesmo schema de POST /sessions)

**Response 404:**
```json
{ "detail": "Sessão não encontrada" }
```

---

### DELETE /sessions/{session_id}

Remove uma sessão e todas as suas mensagens (delete em cascata no Cosmos DB).

**Headers:** `Authorization: Bearer <token>`

**Response 204:** (sem body)

---

### GET /sessions/{session_id}/messages

Retorna o histórico completo de mensagens de uma sessão, ordenado por `timestamp`.

**Headers:** `Authorization: Bearer <token>`

**Response 200:**
```json
[
  {
    "role": "user",
    "content": "Quais são os 5 leads com maior pontuação?",
    "timestamp": "2026-04-02T10:31:00Z"
  },
  {
    "role": "agent",
    "content": "Aqui estão os **5 leads com maior pontuação de crédito**:\n\n| Empresa | Pontuação | Cluster |\n|---|---|---|\n...",
    "timestamp": "2026-04-02T10:31:05Z"
  }
]
```

**Valores de `role`:** `user` | `agent`

---

## Chat

### POST /sessions/{session_id}/chat

Envia uma mensagem para o agente e recebe a resposta.

> Esta é a rota principal de interação. O backend passa a mensagem para o Agent Framework, que decide quais ferramentas usar (busca, Cosmos DB, cálculos) antes de gerar a resposta com o modelo gpt-4.1.

**Headers:** `Authorization: Bearer <token>`

**Path Params:**

| Param | Tipo | Descrição |
|---|---|---|
| `session_id` | UUID | ID da sessão |

**Request Body (JSON):**
```json
{
  "message": "Quais leads do setor de tecnologia têm maior probabilidade de fechar?"
}
```

**Response 200:**
```json
{
  "reply": "Com base nos dados mais recentes, identifiquei **3 leads do setor de tecnologia** com alta probabilidade...\n\n| Empresa | Score | Cluster |\n|...",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "turn": 6
}
```

| Campo | Tipo | Descrição |
|---|---|---|
| `reply` | string | Resposta em formato Markdown |
| `session_id` | UUID | ID da sessão |
| `turn` | int | Número do turno atual |

**Response 429:** (limite de concorrência do OpenAI atingido)
```json
{ "detail": "Muitas requisições simultâneas. Tente novamente em instantes." }
```

> **Limite de concorrência:** o backend restringe 2 chamadas simultâneas ao OpenAI via `asyncio.Semaphore(2)` para respeitar o RPM do Azure OpenAI.

---

## Utilitários

### GET /health

Health check para probes do Kubernetes.

**Response 200:**
```json
{ "status": "ok" }
```

---

### GET /data-info

Retorna informações sobre os dados disponíveis.

**Headers:** `Authorization: Bearer <token>`

**Response 200:**
```json
{
  "latest_lead_date": "2026-03-28T00:00:00Z"
}
```

---

## Ferramentas do Agente (Tools)

O agente dispõe de **20+ ferramentas** que podem ser invocadas internamente pelo modelo OpenAI. Não são endpoints HTTP diretos — são chamadas transparentes ao usuário.

| Ferramenta | Descrição |
|---|---|
| `get_top_leads` | Retorna os N leads com maior pontuação de crédito |
| `search_lead_by_name` | Busca lead por nome de empresa ou sócio |
| `get_lead_details` | Detalhes completos de um lead específico |
| `compare_clusters` | Compara características entre clusters de leads |
| `estimate_conversion` | Estima probabilidade de conversão de um lead |
| `get_model_metrics` | Retorna métricas de desempenho do modelo ML |
| `get_approved_leads` | Lista leads com aprovação de crédito |
| `filter_leads_by_sector` | Filtra leads por setor/nicho |
| `filter_leads_by_risk` | Filtra por classificação de risco |
| `filter_leads_by_stage` | Filtra por etapa do funil |
| `get_lead_statistics` | Estatísticas agregadas da base de leads |

---

## Schemas de Dados

### Session

```typescript
interface Session {
  session_id: string;    // UUID
  name: string;
  username: string;
  created_at: string;    // ISO 8601
  updated_at: string;    // ISO 8601
  turn_count: number;
}
```

### Message

```typescript
interface Message {
  role: "user" | "agent";
  content: string;       // Markdown
  timestamp: string;     // ISO 8601
}
```

---

## Configuração de Ambiente

| Variável | Descrição | Produção |
|---|---|---|
| `ENVIRONMENT` | `local` \| `production` | `production` |
| `AZURE_KEYVAULT_URL` | URL do Key Vault | `https://kv-daycoval-app-prod02.vault.azure.net/` |
| `AZURE_OPENAI_ENDPOINT` | Endpoint Azure OpenAI | `https://openai-daycoval-leads1.openai.azure.com/` |
| `AZURE_OPENAI_RESPONSES_DEPLOYMENT_NAME` | Nome do deployment | `gpt-4.1` |
| `COSMOS_DB_ENDPOINT` | Endpoint Cosmos DB | `https://cosmos-daycoval-leads1.documents.azure.com:443/` |
| `COSMOS_DB_DATABASE` | Database name | `leads_db` |
| `COSMOS_DB_SESSIONS_CONTAINER` | Container sessões | `sessions` |
| `COSMOS_DB_MESSAGES_CONTAINER` | Container mensagens | `messages` |
| `AZURE_SEARCH_ENDPOINT` | Endpoint AI Search | `https://search-daycoval-leads1.search.windows.net` |
| `AZURE_SEARCH_INDEX_NAME` | Nome do índice | `leads-index` |
| `CORS_ORIGINS` | Origens permitidas (CORS) | `https://leads.daycoval.com.br` |
| `JWT_SECRET_KEY` | Chave JWT (Key Vault secret) | `jwt-secret-key` |

---

## CORS

Em produção, apenas a origem `https://leads.daycoval.com.br` é permitida. Para adicionar origens, defina `CORS_ORIGINS` como lista separada por vírgulas.

---

## Executando Localmente

```bash
cd daycoval-priorizacao-leads-back-agent

# Criar ambiente virtual e instalar dependências
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Configurar variáveis de ambiente
cp .env.example .env
# Editar .env com os valores locais

# Iniciar o servidor
uvicorn main:app --reload --port 8000
```

---

## Docs Interativas

Com o servidor rodando localmente:

- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
