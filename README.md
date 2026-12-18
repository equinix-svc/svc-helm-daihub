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
| shared, Network & Media, Banking & Insurance, High Tech, Public Service | every signed-in user | logins listed in ConfigMap `rag-admins` |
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

## Admin tab and read-only logins

| Item | Value |
|---|---|
| Admin tab | at the right end of the chat page header, shown only to logins in ConfigMap `rag-admins`; sub tab "Threat report" shows an HTML report kept in the optional ConfigMap `admin-report` (key `report.html`): `kubectl -n ai-gateway create configmap admin-report --from-file=report.html=<file> --dry-run=client -o yaml \| kubectl apply -f -`. The report is not in this repository (it names real hosts). Everyone else gets 403 on `/chat/admin/report.html` and no tab |
| Read-only logins | logins listed in ConfigMap `rag-readonly` (`kubectl -n ai-gateway create configmap rag-readonly --from-literal=RAG_READONLY=<login>`, then restart `deploy/rag-service`, `deploy/chat-ui` and `deploy/guard-bench`) can search and read the knowledge bases and watch benchmark runs, but not upload or delete documents and not start or stop a Guardrail Bench run (403 in nginx and in the services) |
| Chat key | a read-only login chats with its own LiteLLM key from Secret `readonly-key` (key `READONLY_KEY`), so its usage and budget are counted apart from the demo key. Create the LiteLLM key (alias, models, budget, rate limit) and the Secret by hand |
| Logins | add the login to Secret `basic-auth` (`users` file, htpasswd lines; `openssl passwd -apr1` makes a hash). Day 0 creates that Secret, so a later Day 0 run can overwrite your additions |

## Edge hardening (scripts/fqdn.sh, on by default)

When a public name is set, Day 0 runs `scripts/fqdn.sh`, which now also writes the Traefik settings below. `EDGE_HARDENING=0` in the script's environment turns the hardening off (Day 0 passes no such variable, so it uses the defaults).

| Item | Value |
|---|---|
| Traefik | a DaemonSet that answers on ports 80 and 443 of every node itself (no built-in load balancer in front), with a JSON access log: the log and the rate limit see the real client address |
| Rate limit | Middleware `rate-limit` on the `websecure` entry point: 20 requests a second on average per client address, bursts of 100, then 429; `RATE_LIMIT_AVERAGE` and `RATE_LIMIT_BURST` change it. Each Traefik pod counts for itself. Applied together with the DNS wait: the Middleware file goes into the k3s manifests directory before the Traefik settings that refer to it |
| API pages | `/openapi.json`, `/docs`, `/swagger`, `/redoc`, `/routes` and `/public/*` of LiteLLM ask for the chat page's login |
| Unknown hosts | a request whose host name is not the public name, a per-node name or `langfuse.` plus either (for example a bare IP address) gets 403 |
| Undo | delete `edge-hardening.yaml` from `/var/lib/rancher/k3s/server/manifests/` and take `http: { middlewares: [...] }` off the `websecure` line of `traefik-config.yaml` |

Not done by Day 0, to do by hand on each node: restrict SSH to your own addresses (a file in `/etc/ssh/sshd_config.d/` with `AllowUsers <user>@<address>`), install `unattended-upgrades` with security origins only and no automatic reboot (a k3s node must be drained before a reboot), and enable k3s `secrets-encryption`.

No secret is in these files: Day 0 creates the Kubernetes Secrets on the node.

The design documentation is internal.
