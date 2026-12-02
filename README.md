# svc-helm-daihub

<img src="assets/logo.svg" alt="DAI Hub" width="120">

AI gateway stack for a single k3s node or a two or three node k3s cluster, as **one file**: [`ai-gateway.yaml`](ai-gateway.yaml) for a single node, [`ai-gateway-cluster.yaml`](ai-gateway-cluster.yaml) for a cluster. It runs on the plain `k3s-node` image of [svc-ne-byoi-builder](https://github.com/equinix-svc/svc-ne-byoi-builder) (Equinix Network Edge BYOI) and works on any k3s with Traefik.

PDF version of this page (Low Level Design): [`docs/DAI-Hub-LLD.pdf`](docs/DAI-Hub-LLD.pdf), rebuilt by the `lld-pdf` GitHub workflow when this page changes.

| Section | Topic |
|---|---|
| **1** | **[Quick start](#1-quick-start)** |
| **2** | **[Components](#2-components)** by layer |
| 2.1 | [Control plane](#21-control-plane): k3s, private network, listening addresses, exposure and redundancy |
| 2.2 | [Web exposure](#22-web-exposure): DNS, certificates, web interfaces |
| 2.3 | [Services](#23-services): request flow, secrets, chat page, service copies, guardrail bench |
| 2.4 | [Databases and storage](#24-databases-and-storage): volumes and replication |
| **3** | **[Provisioning platform](#3-provisioning-platform)** |
| 3.1 | [Image](#31-image) |
| 3.2 | [Day 0 templates](#32-day-0-templates) |
| 3.3 | [Day 0 parameters](#33-day-0-parameters) |
| 3.4 | [Single node or cluster](#34-single-node-or-cluster) |

## 1. Quick start

On a single node, skip the items marked **(cluster)**.

**Prepare**

- Create the device profile: `k3s-node` image with the [BASIC Day 0](day0/day0-ai-gateway-basic.yaml), or **(cluster)** the [ADVANCED Day 0](day0/day0-ai-gateway-advanced.yaml)
- Get `REGISTRY_USER`, `REGISTRY_TOKEN`, `ADMIN_EMAIL`, `FQDN` and the API keys ready ([parameters](#33-day-0-parameters))
- **(cluster)** Choose `K3S_TOKEN`: `openssl rand -hex 24`
- **(cluster)** Create one Fabric Network (EVPLAN) in the metro

**First node**

- Create the device in the portal with the parameters and an RSA SSH key; **(cluster)** add `K3S_ROLE=server`, `K3S_TOKEN` and, if wanted, `NODE_FQDNS`
- ACL: allow 22 and 80/443; keep 6443, 10250 and UDP 8472 closed
- **(cluster)** Connect `ens4` (`interface2`) to the Fabric Network; pick the interface by hand (portal or Terraform, not the Fabric MCP tool)
- Note the public IP and create the [DNS records](#221-dns-records)
- After about 10 minutes, `ssh <user>@<public IP>`: the banner is all green
- Get the logins: `sudo cat /etc/ai-gateway/credentials.env`

**Nodes 2 and 3 (cluster)**

- Get the k3s token: the one you chose, or on node 1 `sudo cat /var/lib/rancher/k3s/server/token`
- Create each device with `K3S_ROLE=server`, `K3S_SERVER_URL=https://10.250.0.10:6443` and the same `K3S_TOKEN`
- Connect its `ens4` to the Fabric Network (via virtual connections)
- Add its public IP to the DNS records

**Validate**

- The banner is green; **(cluster)** `Nodes 3/3`
- `https://<FQDN>/chat/`: sign in and send a message
- `https://<FQDN>/ui/`: sign in to the LiteLLM web portal
- `https://langfuse.<FQDN>`: the trace of the message is there

## 2. Components

| Layer | Component | Role | How it is deployed |
|---|---|---|---|
| Control plane | k3s with embedded etcd | Kubernetes, cluster state | in the `k3s-node` image |
| | kube-vip | shared API address (cluster) | `scripts/api-vip.sh` |
| | CoreDNS | cluster DNS | k3s built-in; two copies on a cluster, set by Day 0 |
| Web exposure | Traefik (k3s built-in) | web access on 80/443 | Traefik DaemonSet, configured by `scripts/fqdn.sh` |
| | cert-manager | certificates | cert-manager chart, configured by `scripts/fqdn.sh` |
| Services | LiteLLM 1.108.0 | gateway | public OCI chart `ghcr.io/berriai/litellm-helm` (release `ai`, Service `ai-litellm:4000`) |
| | Presidio analyzer + anonymizer | guardrails | `mcr.microsoft.com/presidio-*`, plain Deployments |
| | LLM Guard: DeBERTa v3 prompt injection, secrets | guardrails | `python:3.12-slim`, code in a ConfigMap, CPU-only PyTorch installed on first start |
| | Langfuse 4.75 (web, worker) | observability | public chart `langfuse` 2.2.3 |
| | rag-service: fastembed `bge-small-en-v1.5`, ingest from S3 | RAG | `python:3.12-slim`, code in a ConfigMap |
| | Chat page: nginx with one static page | test console | image `ghcr.io/equinix-svc/svc-helm-daihub/chat-ui`, manifest `chat-ui.yaml` |
| | Guardrail bench (optional): Python service and web page | load test of Presidio and LLM Guard | `services/guard-bench-cluster.yaml`, applied by hand; code in a ConfigMap (`src/guard-bench/`) |
| Databases and storage | Postgres 16 (databases `litellm`, `langfuse`), Redis 7, ClickHouse 26.8 | data | official images, plain Deployments |
| | Qdrant 1.20 | vectors (RAG) | public chart `qdrant` 1.20.0 |
| | SeaweedFS all-in-one (buckets `langfuse`, `rag-docs`) | S3 | shipped by the Langfuse chart |
| | Longhorn | replicated volumes (cluster) | `longhorn.yaml` |

Only LiteLLM (with the chat page and Langfuse) is exposed, on 80/443 through Traefik. Everything else stays inside the cluster. Langfuse's own Postgres, Redis and ClickHouse sub-charts are turned off, so Langfuse uses the shared ones above.

### 2.1 Control plane

#### 2.1.1 Cluster: exposure and redundancy

Two paths enter the cluster. Each has its own mechanism.

| | Internal exposure (the API) | External exposure (web) |
|---|---|---|
| Who uses it | joining nodes, `kubectl` | users, clients |
| Address | shared API address `10.250.0.10` | DNS names, one A record per node |
| Mechanism | kube-vip moves the address to a live server | Traefik runs on every node with the same certificate |
| Certificate | the address is in the API certificate (`tls-san`) | cert-manager, Secret `dai-tls` |
| When a node fails | the address moves, if etcd still has a majority | the other node still answers; DNS keeps listing the failed node |
| Needs | 3 servers for a real failover | 2 nodes |

```mermaid
flowchart TB
  subgraph EXT["external"]
    U["user"] -- "svc-dai... A records" --> T1["Traefik node 1"]
    U -.-> T2["Traefik node 2"]
  end
  subgraph INT["internal"]
    J["node or kubectl"] --> VIP(["API address<br/>kube-vip"])
    VIP --> A1["API node 1"]
    VIP -.-> A2["API node 2"]
  end
  T1 --> SVC["stack services<br/>(volumes: section 2.4)"]
  T2 --> SVC
```

#### 2.1.2 When a node fails

| Servers up | etcd majority | API | API address |
|---|---|---|---|
| 3 of 3 | yes | works | on one node |
| 2 of 3 | yes | works | moves to a live node (not tested yet) |
| 1 of 3, or 1 of 2 | no | stops; running pods keep serving | cannot move: kube-vip needs the API to choose a holder |

A two-node cluster has no spare: any failure is the last row. Web exposure keeps answering on the live node, with the pods that run there.

#### 2.1.3 Cluster elements

Two or three control-plane nodes (`K3S_ROLE=server`, embedded etcd) on one private Layer 2 network. The [quick start](#1-quick-start) creates one. A single node runs the same k3s on its own.

| Element | What it does | Tool |
|---|---|---|
| Fabric Network (EVPLAN) | the private Layer 2 network, `10.250.0.0/16` on `ens4` | Equinix portal or Terraform |
| `ens4` address | static, derived from the public IP by default; k3s `node-ip` and flannel use it | Day 0 (netplan) |
| etcd | embedded in k3s; needs a majority of servers | k3s |
| flannel VXLAN | pod network between nodes | k3s |
| Shared API address `K3S_API_VIP` | one address held by one server at a time, in the API certificate | kube-vip (static pod, ARP) + an iptables DNAT, installed by `scripts/api-vip.sh` |
| `open-iscsi` | needed by Longhorn on every node | apt, installed by Day 0 |

```mermaid
flowchart LR
  C["joining nodes<br/>and kubectl"] -- "https://10.250.0.10:6443" --> V
  subgraph NET["Fabric Network (EVPLAN) on ens4, 10.250.0.0/16"]
    V(["API address<br/>held by one node at a time"])
    N1["Node 1<br/>server, etcd"]
    N2["Node 2<br/>server, etcd"]
    N3["Node 3<br/>server, etcd"]
    V -.-> N1
  end
  N1 <-- "etcd, flannel" --> N2
  N2 <-- "etcd, flannel" --> N3
  N1 <-- "etcd, flannel" --> N3
```

How it works: the API, kubelet and etcd listen on the private address only. kube-vip elects one server (through the API) to hold the shared address; a DNAT rule forwards it to that node's own API. Joining nodes use it as `K3S_SERVER_URL`, so they join whichever server is up.

#### 2.1.4 Private network

Private path (ADVANCED only): by default each node also configures `ens4` with a private address in `10.250.0.0/16`, used as the k3s `node-ip` and `flannel-iface`. The cluster mode is built on it.

| NIC | Portal interface | Use |
|---|---|---|
| `ens3` | interface1 | public: SSH and the web interfaces |
| `ens4` | interface2 | cluster traffic, one subnet for all nodes |
| `ens5`, `ens6` | interface3, interface4 | reserved for the encryptor (master to slave, KME to KME), not configured here |

#### 2.1.5 What listens where

| What | How | Listens on |
|---|---|---|
| Cluster traffic (flannel, etcd, kubelet to API) | `node-ip` and `flannel-iface` set to the `ens4` address | `ens4` |
| API (6443) | `bind-address` on servers | the node's private address and loopback |
| Kubelet (10250) | `kubelet-arg address=` | the private address |
| etcd (2379, 2380) | follows `node-ip` | the private address and loopback |
| Shared API address | [`scripts/api-vip.sh`](scripts/api-vip.sh), downloaded by Day 0 once k3s is Ready: kube-vip (static pod, ARP) holds `K3S_API_VIP` on `ens4`, and `k3s-api-vip.service` forwards it to the node's own API. The address is in the API certificate (`tls-san`) | `10.250.0.10` on one node at a time |
| flannel VXLAN (UDP 8472) | cannot be restricted in the k3s config | every interface: keep it closed in the Equinix ACL |
| Web (80, 443) | ServiceLB | each node's public address |

### 2.2 Web exposure

#### 2.2.1 DNS records

The public names are records in our own domain, hosted in **AWS Route 53**. Create them once a node has its public IP.

| Record name | Type | Value | When |
|---|---|---|---|
| `<FQDN>` | A | the public IP of every node, one per line | always |
| `langfuse.<FQDN>` | CNAME | `<FQDN>` | always |
| each name of `NODE_FQDNS` | A | the public IP of that node | cluster, optional |
| `langfuse.<node name>` | CNAME | the node name | with each node name |

In Route 53: **Hosted zones** > your zone > **Create record**, then enter the name, type and value, TTL `60`, routing policy **Simple**.

```mermaid
flowchart LR
  U["user"] -- "FQDN ?" --> R["Route 53"]
  R -- "all node IPs" --> U
  U -- "HTTPS 443" --> N["Traefik on<br/>one of the nodes"]
```

How it works: Route 53 returns every address of the shared name and the client picks one. A failed node stays listed until you remove its address; the short TTL makes the change take effect quickly. Check a record with `dig +short <FQDN>`.

#### 2.2.2 Certificates

Every public name gets a Let's Encrypt certificate from **cert-manager** (HTTP-01). **Traefik** runs on every node (a DaemonSet) and serves the certificate from a Secret, so any node can answer for a name. A single node uses the same pieces, with one pod each. `scripts/fqdn.sh`, run by Day 0, writes all the manifests.

| Element | What it does |
|---|---|
| cert-manager (chart v1.16.2, one pod) | asks Let's Encrypt for the certificates and keeps them in Secrets; answers the HTTP-01 challenge through a temporary Ingress |
| ClusterIssuers `letsencrypt-http`, `letsencrypt-http-staging` | the production and staging CAs (`ACME_STAGING=1` selects staging) |
| Traefik DaemonSet | one pod per node on 80/443; reads the Secrets from the Ingresses; no ACME resolver of its own |
| `dai-dns-wait` (systemd service) | waits until the names resolve to this node, then enables the certificates, so the first attempt succeeds |
| DNS | one A record per node's public address for each name; you create them |

What each name gets:

| Name | Certificate (Secret) | Ingresses |
|---|---|---|
| `<FQDN>` | `dai-tls` | `fqdn-litellm` (`/`), `fqdn-chat` (`/chat`) |
| `langfuse.<FQDN>` | `dai-tls` | `fqdn-langfuse` |
| node name *N* from `NODE_FQDNS`, and `langfuse.<name>` | `dai-node`*N*`-tls` | `node`*N*`-litellm`, `node`*N*`-chat`, `node`*N*`-langfuse` |
| any other name pointing at a node | none: Traefik's default certificate | none |

```mermaid
flowchart LR
  LE["Let's Encrypt"] -- "HTTP-01, port 80" --> T1["Traefik<br/>node 1"]
  LE -.-> T2["Traefik<br/>node 2"]
  CM["cert-manager"] -- "challenge Ingress" --> T1
  CM -- "writes" --> S[("Secret dai-tls")]
  S --> T1
  S --> T2
  T1 --> SV["LiteLLM, chat, Langfuse"]
  T2 --> SV
```

How it works: Let's Encrypt fetches the challenge on port 80 from whichever node DNS points it to; every node forwards it to the same cert-manager pod, so one certificate is issued for all nodes. Port 80 must be reachable from the internet. Check: `sudo k3s kubectl -n ai-gateway get certificate` shows `READY True`. A rebuilt node only needs its A record updated. Another name can be added later with the annotation `cert-manager.io/cluster-issuer: letsencrypt-http` on its Ingress and a `tls.secretName`. A node that ran with Traefik's own Let's Encrypt resolver must drop it first: that resolver answers every `/.well-known/acme-challenge/` request itself (404 for cert-manager's tokens).

#### 2.2.3 Web interfaces

`<node>` is the public name (`FQDN`, above). One admin account (`ADMIN_EMAIL`, and `ADMIN_PASSWORD` generated when empty) is the login for the chat page, the LiteLLM admin UI and Langfuse. It is in `/etc/ai-gateway/credentials.env`.

| Interface | URL | Access | Login |
|---|---|---|---|
| Chat page | `https://<node>/chat/` | public | browser login prompt (Traefik basic auth), then no key to paste |
| LiteLLM admin UI | `https://<node>/ui/` | public | the admin account (`UI_USERNAME` and `UI_PASSWORD`) |
| LiteLLM API | `https://<node>/` | public | `Authorization: Bearer <key>` on `/v1/...` |
| Langfuse (traces) | `https://langfuse.<FQDN>` | public | the admin account |
| Guardrail bench (optional, [2.3.5](#235-guardrail-bench-optional)) | `https://<node>/guardrails/` | public | browser login prompt (the admin account) |
| Qdrant dashboard (vectors) | `http://localhost:6333/dashboard` | SSH tunnel | none |
| SeaweedFS filer (S3 buckets, RAG documents) | `http://localhost:8888` | SSH tunnel | none |
| rag-service API docs | `http://localhost:8000/docs` | SSH tunnel | none |

Langfuse sign-up is closed (`signUpDisabled`): the admin account made by Day 0 is the only way in until another user is added by hand. Qdrant, SeaweedFS and the rag-service have no login of their own, so they are never exposed. Until the DNS records exist and the certificates are issued, `https://<node-IP>/` also works, with Traefik's default certificate. Tools: Traefik (routing, basic auth middleware), nginx (chat page proxy), `scripts/motd.sh` (login banner with these URLs and a status per component).

ACL: allow 22 and 80/443. Langfuse, Qdrant and S3 are not exposed.

Tunnel (one terminal per interface; replace the service and ports):

```bash
ssh -L 3000:localhost:3000 <user>@<node> "sudo k3s kubectl -n ai-gateway port-forward svc/langfuse-web 3000"
# Qdrant: svc/qdrant 6333    SeaweedFS filer: svc/langfuse-s3-all-in-one 8888    rag-service: svc/rag-service 8000
```

### 2.3 Services

#### 2.3.1 AI request flow

```
client -> Traefik :80/:443 -> LiteLLM (ai-litellm:4000)
            pre-call : rag-augment (opt-in) -> rag-service -> Qdrant + SeaweedFS
                       llm-guard -> llm-guard service (prompt injection blocks, secrets redacted)
                       presidio-pre-call -> Presidio (PII masked)
            model    : llm-pool = Groq + Gemini, usage-based routing
            post-call: llm-guard (secrets), presidio-post-call (PII)
            traces   : Langfuse (web -> Postgres, ClickHouse, Redis, SeaweedFS)
```

| Feature | Behaviour |
|---|---|
| Guardrails | LiteLLM loads three custom modules from a ConfigMap (`llm_guard_guardrail.py`, `rag_augment.py`, `identity_tags.py`) and uses its native Presidio integration. `identity_tags.py` runs first and sets `app_name` (`<HUB_NAME>-<team, else key alias>`, from the authenticated key) and `app_user` (the request's `user`, else the key's user) in the request metadata, which the `panw_prisma_airs` guardrail forwards to Prisma AIRS. |
| Injection gate | DeBERTa must flag the text and explicit injection wording must be present before a request is blocked, to avoid false positives on ordinary instructions. |
| RAG | Opt-in per request with `"guardrails": ["rag-augment"]`. Documents (`.txt`, `.md`) go in bucket `rag-docs` and are ingested into Qdrant collection `knowledge-base`. |
| Config source | Both stack files are generated from `ai-gateway.yaml.in` and `src/` by `scripts/build.py`. |

#### 2.3.2 Secrets and credentials

None are in the stack files. Day 0 creates two Secrets in namespace `ai-gateway`: `ai-secrets` and `litellm-env`. The S3 password is generated by the Langfuse chart.

| Secret | Keys |
|---|---|
| `ai-secrets` | `POSTGRES_USER` `POSTGRES_PASSWORD` `REDIS_PASSWORD` `CLICKHOUSE_PASSWORD` `LANGFUSE_SALT` `LANGFUSE_ENCRYPTION_KEY` (64 hex) `LANGFUSE_NEXTAUTH_SECRET` `LANGFUSE_PUBLIC_KEY` `LANGFUSE_SECRET_KEY` `LANGFUSE_INIT_USER_EMAIL` `LANGFUSE_INIT_USER_PASSWORD` |
| `litellm-env` | `LITELLM_MASTER_KEY` `REDIS_PASSWORD` `GROQ_API_KEY` `GEMINI_API_KEY` `LANGFUSE_PUBLIC_KEY` `LANGFUSE_SECRET_KEY` (same values as in `ai-secrets`) |

#### 2.3.3 Chat page

[`src/chat-ui/`](src/chat-ui/) is a light chat console to test the gateway end to end: one static HTML page served by nginx behind the same Traefik. Its image is built by the `images` GitHub workflow on every change under `src/chat-ui/`.

```mermaid
flowchart LR
  B["browser"] -- "login (basic auth)" --> T["Traefik"] --> C["chat-ui nginx"]
  C -- "adds the demo key<br/>if the request has none" --> L["LiteLLM"]
```

| Item | Detail |
|---|---|
| Image | `ghcr.io/equinix-svc/svc-helm-daihub/chat-ui:0.1.0` (nginx 1.27 with the page baked in) |
| Open | `https://<node>/chat/`: a browser login prompt (the admin account), then no key to paste: the page uses the demo key |
| Demo key | Day 0 generates it, writes it to `/etc/ai-gateway/credentials.env` as `CHAT_DEMO_KEY` and to Secret `chat-demo-key`. Job `chat-demo-key-init` registers it in LiteLLM with the master key (alias `chat-demo`, model `llm-pool` only, budget 5 USD, 30 requests per minute). nginx adds it to requests that carry no key, at `/chat/api/`. The browser never sees it. |
| Own key | "Use my own key" in the page: the key is sent in an `X-Api-Key` header (the `Authorization` header carries the browser login) and stays in the tab (`sessionStorage`) |
| Features | model list, RAG switch (`rag-augment` guardrail), samples (PII masking, secret redaction, prompt injection), links to the web interfaces. Each answer shows which real model served it (e.g. `groq/qwen/qwen3.8-27b` or `gemini/gemini-3.5-flash-lite` behind `llm-pool`), tokens, latency, cost and the guardrails applied |
| Private package | Day 0 sets `REGISTRY_USER` and `REGISTRY_TOKEN` ([section 3.3](#33-day-0-parameters)). On a node created before, create the pull secret first: `sudo k3s kubectl -n ai-gateway create secret docker-registry ghcr-pull --docker-server=ghcr.io --docker-username=<user> --docker-password=<token with read:packages>` |
| Install on an existing node | create the two Secrets, `sudo k3s kubectl -n ai-gateway create secret generic chat-demo-key --from-literal=DEMO_KEY=sk-demo-$(openssl rand -hex 8)` and `sudo k3s kubectl -n ai-gateway create secret generic basic-auth --from-literal=users="<email>:$(openssl passwd -apr1 '<password>')"`, then `sudo k3s kubectl apply -f https://raw.githubusercontent.com/equinix-svc/svc-helm-daihub/main/chat-ui.yaml` |
| Update | push a change under `src/chat-ui/`, then `sudo k3s kubectl -n ai-gateway rollout restart deploy/chat-ui` (the manifest pulls the image again) |
| Remove | `sudo k3s kubectl delete -f` the same URL |
| Sources | `src/chat-ui/` (`index.html`, `default.conf.template`, `equinix-logo.svg`, `Dockerfile`) and the manifest `chat-ui.yaml` |

Anyone who passes the login can use the demo key, within its budget and rate limit. To turn that off, delete Secret `chat-demo-key` and restart `chat-ui`: the page then asks for a key. To change the limits, edit the Job in `chat-ui.yaml`, or change the key in the LiteLLM admin UI. The master key is never exposed by the page.

#### 2.3.4 Service copies

On a cluster, each core service has two copies, always on different nodes (LLM Guard has three on the live three-node cluster). A failed node leaves one copy serving. A service copy is a running container; a disk copy is something else ([section 2.4](#24-databases-and-storage)).

| Service | Single node | Cluster | Kind on a cluster |
|---|---|---|---|
| LiteLLM (gateway) | 1 | 2 | Deployment; both share Postgres and Redis |
| Presidio analyzer, anonymizer (guardrails) | 1 each | 2 each | Deployment |
| LLM Guard (guardrail) | 1 | 2 by default, 3 on the live three-node cluster | StatefulSet, one volume per copy (`replicas` in the stack file); runs the model with PyTorch, or with ONNX Runtime (`X-Engine: onnx`) or ONNX Runtime with int8 weights (`X-Engine: onnx-int8`) when a request asks for it; the ONNX engines are preloaded in the background after the pod starts (`PRELOAD_ENGINES`, about 1.5 GB of memory in all) and can also be loaded with `POST /engine/<name>/load`, installed at pod start by `llm-guard[onnxruntime]`; int8 is the same ONNX model with its matrix-multiplication weights quantized per channel, once by the pod (kept in `/data/onnx-int8-v2`) and compared with PyTorch on eight fixed sentences; memory limit 8 Gi |
| Langfuse web, worker (observability) | 1 each | 2 each | Deployment |
| CoreDNS (cluster DNS) | 1 | 2 | scaled by Day 0 |
| Postgres, Redis, ClickHouse, SeaweedFS | 1 each | 1 each | restarts on another node with its Longhorn copy |
| rag-service, Qdrant, chat page | 1 each | 1 each | restarts on another node |

```mermaid
flowchart LR
  T["Traefik<br/>any node"] --> S["Service<br/>ai-litellm"]
  S --> A["gateway copy<br/>node A"]
  S --> B["gateway copy<br/>node B"]
  A --> D[("databases<br/>one copy")]
  B --> D
```

A chart upgrade that fails on a cluster stops and keeps the release (`failurePolicy: abort`), so its volumes are not removed by a reinstall.

How it works: a Service sends requests to the ready copies only. A topology spread rule keeps two copies of a service on different nodes. Kubernetes takes under a minute to mark a failed node and stop using its copies. The databases are single points of failure until their copy restarts, about 5 minutes later or more.

#### 2.3.5 Guardrail bench (optional)

An optional service: **Day 0 does not install it**. It is a load test for the guardrails with its own web page at `https://<FQDN>/guardrails/`. It sends parallel requests straight to Presidio (analyzer, anonymizer) and LLM Guard (prompt and secrets scans), so no model is called. The page draws requests per second, latency (p95) and CPU in cores for each guardrail, a table with one line per ramp stage, and a short reading of the result.

Install and remove, on the first server (a single node uses `guard-bench.yaml`):

```bash
sudo k3s kubectl apply -f https://raw.githubusercontent.com/equinix-svc/svc-helm-daihub/main/services/guard-bench-cluster.yaml
sudo k3s kubectl delete -f https://raw.githubusercontent.com/equinix-svc/svc-helm-daihub/main/services/guard-bench-cluster.yaml   # also deletes the volume with the saved runs
```

| Item | Detail |
|---|---|
| Access | the whole page asks for the admin login (Traefik `basic-auth`, the same as the chat page) |
| Controls | guardrails, users (first and last stage), ramp stages, seconds per stage, pause between requests, text length, share of injection requests (each request carries an injection phrase, personal data or a fake secret, as the guardrail needs, with that probability), node CPU limit, LLM Guard engine (PyTorch, ONNX or ONNX-int8); presets Smoke, Ramp, Soak |
| Limits | one run at a time, 32 users per guardrail, 60 s per stage, 8 minutes, 30 s between runs |
| Stops by itself | every node that runs a tested guardrail above the CPU limit twice in a row (readings 5 s apart), two nodes above 95%, more than half of the requests failing, or LiteLLM not answering |
| CPU data | CPU in cores for each guardrail pod (with the node it runs on) and in percent for each node, from the Kubernetes metrics API and the endpoint slices of the services, read-only (Role `guard-bench-metrics`, ClusterRole `guard-bench-nodes`); it refreshes about every 15 seconds. Each curve is one pod, in the colour family of its guardrail: a gap between the copies of a guardrail means the load is not shared evenly. The "Requests per pod" table counts the requests each LLM Guard copy answered (it names itself in the `X-Served-By` header). LLM Guard also reports its scan time and the requests it was handling (`X-Service-Ms`, `X-Inflight`), which the bench draws as "Waiting in LLM Guard" (client time minus scan time) and "Requests in progress per pod". The prompt scan runs the model only when the text contains an injection phrase, so set "Sensitive content" near 0 to measure ordinary traffic |
| Saved runs | every finished run is one JSON file on the volume `guard-bench-data` (1 Gi, the newest 50 kept). The newest run is loaded again after a restart. The **Run** list on top opens an older run, and `#run=<id>` in the address opens one directly. A JSON file copied into `/data/runs` shows up in the list |
| Test data | synthetic names, emails, card and IBAN numbers, injection phrases and fake secrets |
| Deployed as | Deployment `guard-bench` (limit 1 CPU, 192 Mi, one copy, recreated on update), Service `guard-bench:8080`, Ingresses `guard-bench` and `guard-bench-run` (priority 500 and 600, so they win over the host rules of the other Ingresses) |

### 2.4 Databases and storage

**Longhorn** keeps each volume on two nodes. With `K3S_ROLE=server` the first node installs [`longhorn.yaml`](longhorn.yaml) (Longhorn 1.12.2, a `HelmChart`).

#### 2.4.1 Service copy and volume copy

"Copy" means two different things on a cluster:

| | Service copy ([section 2.3.4](#234-service-copies)) | Longhorn copy (replica) |
|---|---|---|
| **What is duplicated** | the running program (container) | the disk volume |
| **Both active?** | yes, both serve requests | one program uses the volume; both disks receive every write |
| **If a node fails** | the other copy keeps serving | the data survives, but a program must restart and reattach it |
| **What has two** | gateway, guardrails, Langfuse, cluster DNS | every volume |

#### 2.4.2 What Longhorn replicates

Longhorn replicates **disk blocks, live, from the volume to two nodes**. When a program writes, Longhorn sends the write to both replicas before confirming it. It has no knowledge of files or database records. If a node fails, the program restarts on another node and attaches the surviving replica.

```mermaid
flowchart TB
  P["PostgreSQL<br/>one container"] -- "write" --> V["Longhorn volume"]
  V --> R1[("replica on<br/>one node")]
  V --> R2[("replica on<br/>another node")]
```

| Element | What it does |
|---|---|
| StorageClass `longhorn` | 2 replicas, the default class of a cluster: the Day 0 turns k3s's `local-path` off on `server` nodes (`disable: local-storage`). `ai-gateway-cluster.yaml` also names it on the stack's volume claims |
| Replicas | two copies of each volume, on two different nodes, rebuilt automatically |
| Engine | runs on the same node as the pod and writes to both replicas |
| `open-iscsi` | needed on every node; the ADVANCED Day 0 installs it |
| Node failure | `nodeDownPodDeletionPolicy` deletes the pod of a failed node so it restarts on a live node with its copy |
| Over-provisioning | 200%: volumes are thin, and the copies made during a move would otherwise not fit |

#### 2.4.3 How both apply to the services

| Service | Containers on a cluster | Data on disk |
|---|---|---|
| LiteLLM, Presidio, Langfuse web and worker | 2 | none of their own |
| LLM Guard | 2 (3 on the live cluster) | one volume each (software and model, no user data); replicated twice on a new cluster, on local storage on the live one |
| PostgreSQL, Redis, ClickHouse, SeaweedFS | **1** | one volume each, replicated twice |
| Qdrant, rag-service | 1 | one volume each, replicated twice |

- **Databases:** if the PostgreSQL node fails, the data is safe on the other replica, but the database is **unavailable until a new container starts**. The same applies to the other single containers.
- **Not a backup:** a deletion or a corruption is written to both replicas at once.

#### 2.4.4 Volumes

On a cluster, the stack volumes are created on `longhorn` from the start. They wait a few minutes for Longhorn to install, and with one node at first boot each volume has one copy until the second node joins. A single node (BASIC) keeps `local-path`. To move a volume from `local-path` to `longhorn`, stop its workload first, create a temporary `longhorn` PVC, copy the data into it with a pod that mounts both, delete the old PVC, create the real PVC on `longhorn`, copy back and start the workload. Set the old volume's reclaim policy to `Retain` first, so its data stays on disk as a backup.

| Volume | Size |
|---|---|
| `postgres-data` | 10 Gi |
| `clickhouse-data`, `langfuse-s3-all-in-one-data` | 20 Gi each |
| `llm-guard-data` (single node); `data-llm-guard-0`, `-1` and `-2` (cluster) | 8 Gi each |
| `qdrant-storage-qdrant-0` | 5 Gi |
| `rag-service-data` | 3 Gi |
| `redis-data` | 1 Gi |

## 3. Provisioning platform

One Day 0 file per node turns the unchanged `k3s-node` image into a k3s node and, on the first node, deploys the whole stack from this repository.

Tools used on behalf of the install: **k3s** (its manifests directory is the deployment mechanism: any file placed there is applied, and `HelmChart` objects install charts), **Helm** (through k3s's helm-controller), **cloud-init** (the Day 0 runs once at first boot), **GitHub API** (Day 0 fetches scripts and manifests from this repository).

```mermaid
flowchart LR
  P["Equinix portal<br/>Day 0 + parameters"] --> N["k3s-node<br/>first boot"]
  N --> K["k3s manifests directory"]
  G["this repository<br/>stack file, chat-ui.yaml,<br/>longhorn.yaml, scripts"] -- "fetched by Day 0" --> K
  K --> S["stack: LiteLLM, Langfuse,<br/>guardrails, RAG, databases"]
  K --> E["web exposure:<br/>Traefik + cert-manager"]
  K --> V["volumes: Longhorn (cluster)"]
```

### 3.1 Image

The nodes boot the plain `k3s-node` image (`k3s-node.qcow2`) from [svc-ne-byoi-builder](https://github.com/equinix-svc/svc-ne-byoi-builder). The portal settings are in `docs/portal-values.md` there.

### 3.2 Day 0 templates

Both templates are the Equinix Network Edge Day 0 for the unchanged `k3s-node.qcow2`. They do what that image's own Day 0 does (hostname, static network, portal user, k3s), then on a `single` node or the first `server`, once k3s is Ready:

1. generate the two Secrets ([section 2.3.2](#232-secrets-and-credentials)) with random values, except the keys you pass in, and write the ones you need to `/etc/ai-gateway/credentials.env` (root only);
2. download the stack file and `chat-ui.yaml` (and, on a cluster, `longhorn.yaml`) from this repo into `/var/lib/rancher/k3s/server/manifests/`, where k3s deploys them. A cluster gets `ai-gateway-cluster.yaml`, saved as `ai-gateway.yaml`, and its DNS (CoreDNS) is set to two copies;
3. run `scripts/fqdn.sh` (names and certificates), and on a cluster `scripts/api-vip.sh` and the `open-iscsi` install.

| Template | Use | Size | Portal parameters |
|---|---|---|---|
| [`day0/day0-ai-gateway-basic.yaml`](day0/day0-ai-gateway-basic.yaml) | **BASIC**: single node only, everything else fixed or generated | 13.9 KB | 7, 4 required |
| [`day0/day0-ai-gateway-advanced.yaml`](day0/day0-ai-gateway-advanced.yaml) | **ADVANCED**: cluster (private network, shared API address), chosen credentials | 17.5 KB | 15, 4 required |

Equinix predefined (both): `hostname` `userName` `publicKey` `adminPwd` `ipAddressWithCidr` `gateway`. Declare every other variable as a custom parameter in the portal. The portal limit is 20,000 characters. Render locally with `DAY0_FILE=<file> scripts/render-day0.sh`. Log: `/var/log/day0.log`.

With the ADVANCED template, Day 0 on `server` and `agent` nodes also installs `open-iscsi` (apt, from the Debian mirror) and loads `iscsi_tcp`, which replicated volumes need; if the install fails, Day 0 goes on and logs it in `/var/log/open-iscsi-install.log`.

### 3.3 Day 0 parameters

Legend: **yes** = required, **no** = optional, **-** = not used. Default = what the template uses when an optional parameter is left empty.

| Parameter | BASIC | ADVANCED | Default | Example (paste in the portal) | Meaning |
|---|---|---|---|---|---|
| `REGISTRY_USER` | yes | yes | - | `my-github-user` | GitHub login used to pull the private chat page image from ghcr.io. Day 0 stops the stack install without it. |
| `REGISTRY_TOKEN` | yes | yes | - | `ghp_AbCdEf1234567890AbCdEf1234567890AbCd` | Classic personal access token with only `read:packages`. Written to `/etc/rancher/k3s/registries.yaml` (root only) before k3s starts. Expires: set a reminder to rotate it. |
| `ADMIN_EMAIL` | yes | yes | - | `xxxx@eu.equinix.com` | Login name of the shared admin account (Langfuse, LiteLLM admin UI, chat page login). It must be a real address: it is also the contact for the Let's Encrypt certificates. |
| `FQDN` | yes | yes | - | `fred-dai-par01.example.net` | Public name of the node. Serves `https://<FQDN>` (LiteLLM, chat page) and `https://langfuse.<FQDN>` with Let's Encrypt certificates issued by cert-manager. The node's public IP is only known after creation, so create the DNS records afterwards: the node waits (checks every 30 seconds) until `<FQDN>` and `langfuse.<FQDN>` both resolve to it, then enables the certificates, so the first Let's Encrypt attempt succeeds. The login banner shows the IP to use and what each name resolves to now (`not found` or `WRONG` when it points elsewhere, for example after a rebuild with a new IP). Keep port 80 reachable from the internet. On a cluster it is the shared name ([section 2.2.2](#222-certificates)). |
| `NODE_FQDNS` | - | no | empty | `svc-dai-par01.example.net,svc-dai-par02.example.net` | Cluster only, first server. The nodes' own names (comma separated): each gets its own Let's Encrypt certificate and its own Ingresses, so `https://<name>` is valid on that node too. Create their DNS records like the shared name's. |
| `GROQ_API_KEY` | no (for Groq models) | no (for Groq models) | empty | `gsk_AbCdEf1234567890` | Groq API key. |
| `GEMINI_API_KEY` | no (for Gemini models) | no (for Gemini models) | empty | `AIzaSyAbCdEf1234567890` | Gemini API key. |
| `LITELLM_MASTER_KEY` | - | no | generated | `sk-lab-0123456789abcdef` | LiteLLM admin key. |
| `K3S_ROLE` | - | no | `single` | `single` | `single`: standalone node. `server`: control-plane node. With `K3S_SERVER_URL` empty it starts a new cluster and installs the stack; with it set it joins that cluster and the stack is not installed on it. `agent`: k3s worker node that joins an existing cluster; the stack is not installed on it. |
| `K3S_SERVER_URL` | - | no | empty | `https://10.250.0.10:6443` | Agent or joining server. The shared API address (`K3S_API_VIP`, port 6443): it keeps working whichever server is up. A server's own private address also works, but then that server must be up when the node starts. Empty for `single` or the first `server`. |
| `K3S_TOKEN` | - | no | empty | `4f9c2a7e1b8d3c6a5e0f9b2d7c4a1e83` | Secret of the k3s cluster: a plain value you choose (for example `openssl rand -hex 24`), not a `K10...` token read from another cluster, whose CA hash would not match. Set the same value on the first `server` (it fixes the secret, so you know it before that node exists) and on every agent or joining server. Empty: k3s generates one. |
| `K3S_TLS_SAN` | - | no | empty | `203.0.113.20` | Extra name or IP in the k3s API server certificate, for `kubectl` or agents reaching port 6443 from outside. Not needed for local `sudo k3s kubectl`. |
| `K3S_PRIVATE_IFACE` | - | no | `ens4` | `ens4` | Interface used for the private path between nodes. Skipped when it does not exist. |
| `K3S_PRIVATE_IP_CIDR` | - | no | `10.250.<3rd>.<4th>/16` from the node's public IP | `10.250.0.11/24` | Static private address on the private interface. By default derived from the public IP (public `87.237.190.93` gives `10.250.190.93/16`), so nodes do not collide. `none` turns the private path off. |
| `K3S_API_VIP` | - | no | `10.250.0.10` | `10.250.0.10` | Address shared by the control-plane nodes on the private network, held by one of them at a time (kube-vip). Used as `K3S_SERVER_URL` by joining nodes. Only with the private path on; `none` turns it off. Must be unused on the `ens4` network. |
| `ADMIN_PASSWORD` | no | no | generated | `ChangeMe-2026` | Password of the shared admin account. |

### 3.4 Single node or cluster

| | Single node | Cluster (2 or 3 servers) |
|---|---|---|
| Day 0 template | BASIC | ADVANCED |
| `K3S_ROLE` | `single` | `server` |
| Private network | none | Fabric Network on `ens4` ([section 2.1.4](#214-private-network)) |
| API address | the node | shared address `10.250.0.10` (kube-vip) |
| Web names | `FQDN` | `FQDN` is shared by all nodes; `NODE_FQDNS` adds one name per node |
| Stack file | `ai-gateway.yaml` | `ai-gateway-cluster.yaml` |
| Service copies | one of each | two of the gateway, guardrails, Langfuse and cluster DNS; one of each database ([section 2.3.4](#234-service-copies)) |
| Volumes | `local-path` (one copy on the node) | `longhorn`, the default class: two copies on two nodes ([section 2.4](#24-databases-and-storage)) |
| Survives a node loss | no | web exposure and duplicated services yes; API only with 3 nodes; a database restarts on another node with its Longhorn copy |
