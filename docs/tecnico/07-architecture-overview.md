# Agent Architecture — Daycoval Lead Prioritisation

## LLM: GPT-4.1

**Deployment name:** `gpt-4.1`  
**Provider:** Azure OpenAI Service  
**Config:** `agent/config.py` → `AZURE_OPENAI_RESPONSES_DEPLOYMENT_NAME`

### Why GPT-4.1 over GPT-4o

| | `gpt-4o` 2024-11-20 | `gpt-4.1` 2025-04-14 |
|---|---|---|
| Input price | $2.50 / 1M tokens | **$2.00 / 1M tokens** |
| Cached input | $1.25 / 1M tokens | **$0.50 / 1M tokens** |
| Output price | $10.00 / 1M tokens | **$8.00 / 1M tokens** |
| Context window | 128K tokens | **1M tokens** |
| Knowledge cutoff | Oct 2023 | **Jun 2024** |
| Tool / function calling | Good | **Better** (optimised for agentic workflows) |
| Instruction following | Good | **Better** |
| Azure retirement | 2026-10-01 | 2026-10-14 |
| Successor model | gpt-5.1 | gpt-5 |

Cached input savings are especially relevant here: every conversation turn replays the session history through the cache, making the −60% cached price a direct operational cost reduction.

---

## Storage: Azure Cosmos DB (NoSQL API)

**Database:** `leads_db`

### Container 1: `sessions`

**Partition key:** `/session_id`  
**TTL:** 90 days (7,776,000 seconds) — auto-expires inactive sessions

Stores session metadata only. One document per session.

```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "name": "Session 2026-02-27 14:30",
  "created_at": "2026-02-27T14:30:00Z",
  "updated_at": "2026-02-27T15:12:00Z",
  "turn_count": 8,
  "ttl": 7776000
}
```

> `id == session_id` — simplifies point reads:
> `container.read_item(item=session_id, partition_key=session_id)`

---

### Container 2: `messages`

**Partition key:** `/session_id`  
**TTL:** inherits from session (deleted together via application logic, or set same TTL)

One document per message. Unlimited messages per session — no 2MB document limit concern.

```json
{
  "id": "550e8400-...-msg-0004",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "msg_index": 4,
  "role": "assistant",
  "content": "Here are the top 10 leads by score...",
  "tool_calls": [],
  "timestamp": "2026-02-27T14:35:22Z"
}
```

| Field | Type | Description |
|---|---|---|
| `id` | string | `{session_id}-msg-{msg_index:04d}` |
| `session_id` | string | Partition key — co-locates all messages of a session |
| `msg_index` | int | Sequential order within the session (0-based) |
| `role` | string | `user` \| `assistant` \| `tool` |
| `content` | string | Text content of the message |
| `tool_calls` | array | Populated when `role == "assistant"` and tools were invoked |
| `tool_call_id` | string | Populated when `role == "tool"` |
| `timestamp` | ISO 8601 | Wall-clock time of the message |

**Query to restore a session:**
```sql
SELECT * FROM messages m
WHERE m.session_id = @session_id
ORDER BY m.msg_index ASC
```

All messages share the same partition key, so this is a single-partition query — fast and cheap.

---

## Why 2 containers instead of 1

| Concern | 1 container (all-in-one) | 2 containers (this design) |
|---|---|---|
| Document size limit (2MB) | Hit at ~400–800 turns | No limit — each message is a few KB |
| Listing sessions | Loads full history unnecessarily | Reads only `sessions` — lightweight |
| Deleting a session | 1 delete | Delete session doc + delete all messages by session_id |
| Complexity | Lower | Slightly higher |

For a PoC with short sessions (10–30 turns), 1 container would be fine. This design was chosen to avoid a future migration and to keep sessions truly unlimited.

---

## Cosmos DB settings

| Setting | Value | Reason |
|---|---|---|
| **API** | NoSQL (Core) | Native JSON, best SDK support |
| **Throughput** | Serverless | PoC — pay per request, no idle cost |
| **Consistency** | Session | Default — reads own writes guaranteed |
| **Geo-redundancy** | Off for PoC | Enable for production |
| **TTL on `sessions`** | 90 days | Auto-cleanup of abandoned sessions |
| **TTL on `messages`** | 90 days | Mirror sessions TTL |

---

## Environment variables

```env
COSMOS_DB_ENDPOINT=https://cosmos-daycoval-leads1.documents.azure.com:443/
COSMOS_DB_KEY=<account-key>   # from .env — never commit to git
COSMOS_DB_DATABASE=leads_db
COSMOS_DB_SESSIONS_CONTAINER=sessions
COSMOS_DB_MESSAGES_CONTAINER=messages
# Auth: no key needed — uses AzureCliCredential / DefaultAzureCredential
```

---

## Phase roadmap

| Phase | Session storage | Lead data |
|---|---|---|
| **1 (current)** | JSON files (`agent/sessions/`) | CSV (`model/clientes potenciais.csv`) |
| **2 (next)** | Cosmos DB (`sessions` + `messages`) | Cosmos DB (`leads`) or Azure AI Search |
