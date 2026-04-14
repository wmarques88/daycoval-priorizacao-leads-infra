# Frontend — Guia Técnico

**Repositório:** `daycoval-priorizacao-leads-fontend`  
**Runtime:** React 18 + Nginx  
**Porta:** 80 (produção), 5173 (desenvolvimento Vite)

---

## Stack Técnica

| Camada | Tecnologia | Versão |
|---|---|---|
| Framework UI | React | 18.3.1 |
| Linguagem | TypeScript | 5.6.3 |
| Build | Vite | 6.0.7 |
| Estilização | Tailwind CSS | 3.4.17 |
| HTTP Client | Axios | 1.7.0 |
| Markdown | react-markdown + remark-gfm | 10.x |
| Ícones | lucide-react | 0.460.0 |
| Testes | Vitest + React Testing Library | 2.0.0 |
| Servidor prod | Nginx | 1.27-alpine |
| Imagem base | Node 20-alpine (build) → Nginx (serve) | — |

---

## Estrutura de Arquivos

```
src/
├── main.tsx                    # Ponto de entrada (React 18 createRoot)
├── App.tsx                     # Roteamento: LoginPage ↔ ChatPage
├── index.css                   # Estilos globais + Tailwind base
├── types.ts                    # Interfaces TypeScript
├── api/
│   └── client.ts               # Axios: instância, interceptors, endpoints
└── components/
    ├── LoginPage.tsx            # Formulário de login
    ├── ChatPage.tsx             # Interface principal de chat
    └── SessionSidebar.tsx       # Sidebar: lista e gerenciamento de sessões
```

---

## Componentes

### `App.tsx`

Gerencia o estado de autenticação global. Restaura sessão do `localStorage` na inicialização.

```typescript
// Fluxo de estado
não autenticado → LoginPage
  ↓ login bem-sucedido (JWT salvo no localStorage)
autenticado → ChatPage
  ↓ logout ou token inválido (401)
não autenticado → LoginPage
```

### `LoginPage.tsx`

- Formulário simples: campos `username` e `password`
- Chama `POST /auth/login` via `client.ts`
- Armazena token JWT em `localStorage`
- Exibe erro em caso de credenciais inválidas

### `ChatPage.tsx`

Componente principal. Divide-se em:

```
┌─────────────────────────────────────────────────────┐
│  SessionSidebar │           Chat Area                │
│                 │                                     │
│  [+ Nova]       │  ┌──────────────────────────────┐  │
│  ─────────      │  │  Histórico de Mensagens       │  │
│  Sessão 1  ×    │  │  (scroll automático ↓)        │  │
│  Sessão 2  ×    │  │  Markdown renderizado         │  │
│  ...            │  │  (tabelas, negrito, listas)   │  │
│                 │  └──────────────────────────────┘  │
│                 │  ┌──────────────────────────────┐  │
│                 │  │  [Input de mensagem]  [Enviar]│  │
│                 │  └──────────────────────────────┘  │
└─────────────────────────────────────────────────────┘
```

**Comportamentos:**
- Auto-scroll para última mensagem ao receber resposta
- Indicador de "digitando..." enquanto aguarda resposta do agente
- Restaura histórico ao selecionar sessão existente (`GET /sessions/{id}/messages`)
- Renderiza resposta em Markdown com suporte a tabelas GFM

### `SessionSidebar.tsx`

- Lista sessões ordenadas por `updated_at` decrescente
- Botão de criar nova sessão (`POST /sessions`)
- Botão de deletar sessão (`DELETE /sessions/{id}`)
- Destaca sessão ativa

---

## API Client (`src/api/client.ts`)

Instância Axios com:

```typescript
// Baseado em VITE_API_BASE_URL (padrão: /api)
const client = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api',
  timeout: 60000,  // 60s (agente pode demorar para responder)
});

// Interceptor de request: injeta Bearer token
client.interceptors.request.use((config) => {
  const token = localStorage.getItem('token');
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

// Interceptor de response: 401 → logout automático
client.interceptors.response.use(null, (error) => {
  if (error.response?.status === 401) {
    localStorage.removeItem('token');
    window.location.href = '/';
  }
  return Promise.reject(error);
});
```

**Funções exportadas:**

| Função | Método | Endpoint |
|---|---|---|
| `login(username, password)` | POST | `/auth/login` |
| `getMe()` | GET | `/auth/me` |
| `createSession(name?)` | POST | `/sessions` |
| `listSessions()` | GET | `/sessions` |
| `deleteSession(id)` | DELETE | `/sessions/{id}` |
| `sendMessage(sessionId, message)` | POST | `/sessions/{id}/chat` |
| `getMessages(sessionId)` | GET | `/sessions/{id}/messages` |
| `getDataInfo()` | GET | `/data-info` |

---

## Types (`src/types.ts`)

```typescript
interface Session {
  session_id: string;
  name: string;
  username: string;
  created_at: string;
  updated_at: string;
  turn_count: number;
}

interface Message {
  role: 'user' | 'agent';
  content: string;
  timestamp: string;
}

interface AuthState {
  token: string | null;
  username: string | null;
}

interface DataInfo {
  latest_lead_date: string;
}
```

---

## Configuração

### Variáveis de Ambiente Vite

| Variável | Padrão | Descrição |
|---|---|---|
| `VITE_API_BASE_URL` | `/api` | Base URL para as chamadas da API |

Em desenvolvimento (`npm run dev`), o Vite faz proxy de `/api/*` para `http://localhost:8000/`:

```typescript
// vite.config.ts
proxy: {
  '/api': {
    target: 'http://localhost:8000',
    rewrite: (path) => path.replace(/^\/api/, ''),
    changeOrigin: true,
  }
}
```

Em produção, o Nginx faz o proxy com o mesmo padrão.

### Tailwind — Paleta de Cores

| Token | Hex | Uso |
|---|---|---|
| `navy-900` | `#122848` | Background headers, topbar |
| `navy-800` | `#1B3A6B` | Botões primários, bordas ativas |
| `navy-600` | `#2A5298` | Links, hover states |
| `navy-50` | tint suave | Background de mensagens do agente |
| `orange-600` | `#E8610A` | CTA: botão Enviar, alertas |
| `orange-700` | `#C4500A` | Hover do botão Enviar |

---

## Nginx (produção)

```nginx
server {
    listen 80;
    server_name _;
    root /usr/share/nginx/html;

    # SPA routing: rotas desconhecidas → index.html
    location / {
        try_files $uri $uri/ /index.html;
    }

    # Proxy reverso para o backend (remove prefixo /api)
    location /api/ {
        proxy_pass         http://backend:8000/;
        proxy_read_timeout 120s;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
    }
}
```

> Em Kubernetes, `backend` resolve para o Service `backend` no namespace `leads-prod`.

---

## Build e Deploy

### Build local

```bash
cd daycoval-priorizacao-leads-fontend

npm install
npm run build      # gera dist/
npm run preview    # serve dist/ localmente
```

### Desenvolvimento

```bash
npm run dev        # servidor Vite em http://localhost:5173
```

### Build Docker

```dockerfile
# Etapa 1: build Node
FROM node:20-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

# Etapa 2: servir com Nginx
FROM nginx:1.27-alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
```

### K8s

```bash
# Build e push via deploy-dev.sh (infra repo)
./deploy-dev.sh

# Recursos K8s (pasta k8s/)
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/networkpolicy.yaml
```

**Recursos alocados:**

| Tipo | CPU Request | CPU Limit | Mem Request | Mem Limit |
|---|---|---|---|---|
| Frontend | 100m | 250m | 128Mi | 256Mi |

---

## Testes

```bash
npm run test         # Vitest interativo
npm run test -- --run  # CI (single pass)
```

| Arquivo | Cobertura |
|---|---|
| `__tests__/App.test.tsx` | Fluxo login → chat, estados de autenticação |
| `__tests__/client.test.ts` | Interceptors Axios, chamadas de API |

**Ambiente de teste:** jsdom (configurado via `vite.config.ts: test.environment`)
