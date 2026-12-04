# svc-helm-daihub

<img src="assets/logo.svg" alt="DAI Hub" width="120">

Helm values, manifests, scripts and Day 0 templates of the Equinix Distributed AI Hub on k3s.

| Path | Content |
|---|---|
| [`day0/`](day0/) | Day 0 templates for the Equinix Network Edge virtual device |
| [`ai-gateway.yaml`](ai-gateway.yaml), [`ai-gateway-cluster.yaml`](ai-gateway-cluster.yaml) | stack files for a single node and for a cluster, generated from `ai-gateway.yaml.in` and `src/` by `scripts/build.py` |
| [`src/`](src/) | service code and Helm values |
| [`src/chat-ui/`](src/chat-ui/) | demo chat page at `/chat/` with its scenarios (synthetic data), a RAG tab and a view-only Design Studio tab (hub diagrams in `studio/hubs/`); a light page at `/chat/classic.html` |
| [`services/`](services/) | optional services |
| [`scripts/`](scripts/) | setup and check scripts |

## Knowledge bases (RAG tab)

| Base | Read | Write |
|---|---|---|
| Hub shared, Network & Media, Banking & Insurance, High Tech, Public Service | every signed-in user | logins listed in ConfigMap `rag-admins` |
| My documents | its owner, with the page's demo key | its owner; documents expire after 24 hours |

| Rule | Value |
|---|---|
| Files | `.txt` and `.md`, up to 200 000 characters; 20 documents per user in My documents |
| Upload check | LLM Guard judges the file paragraph by paragraph (rules for documents, less strict than for chat prompts); a flagged file is refused and the paragraph is shown |
| Administrators | `kubectl -n ai-gateway create configmap rag-admins --from-literal=RAG_ADMINS=<login>,<login>`, then restart `deploy/rag-service`; Day 0 creates it with `ADMIN_EMAIL` |

## Qdrant dashboard

| Item | Value |
|---|---|
| Address | `/dashboard` on the site, with the chat page's login |
| Who | logins listed in ConfigMap `rag-admins` (restart `deploy/chat-ui` and `deploy/rag-service` after a change) |
| Rights | full: read, change and delete every collection, including users' private documents |

No secret is in these files: Day 0 creates the Kubernetes Secrets on the node.

The design documentation is internal.
