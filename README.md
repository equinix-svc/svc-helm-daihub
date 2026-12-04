# svc-helm-daihub

<img src="assets/logo.svg" alt="DAI Hub" width="120">

Helm values, manifests, scripts and Day 0 templates of the Equinix Distributed AI Hub on k3s.

| Path | Content |
|---|---|
| [`day0/`](day0/) | Day 0 templates for the Equinix Network Edge virtual device |
| [`ai-gateway.yaml`](ai-gateway.yaml), [`ai-gateway-cluster.yaml`](ai-gateway-cluster.yaml) | stack files for a single node and for a cluster, generated from `ai-gateway.yaml.in` and `src/` by `scripts/build.py` |
| [`src/`](src/) | service code and Helm values |
| [`src/chat-ui/`](src/chat-ui/) | demo chat page at `/chat/` with its scenarios (synthetic data) and a view-only Design Studio tab (hub diagrams in `studio/hubs/`); a light page at `/chat/classic.html` |
| [`services/`](services/) | optional services |
| [`scripts/`](scripts/) | setup and check scripts |

No secret is in these files: Day 0 creates the Kubernetes Secrets on the node.

The design documentation is internal.
