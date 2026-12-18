#!/usr/bin/env bash
# fqdn.sh - public name with a signed certificate (Let's Encrypt, HTTP-01). Run by Day 0 when FQDN is set.
# cert-manager asks Let's Encrypt (HTTP-01) and keeps the certificate in Secret dai-tls; Traefik (a DaemonSet, one pod per node) reads it.
# Same on a single node and in a cluster. cert-manager and Traefik are installed at once; the certificate waits for DNS.
# ACME_STAGING=1 uses the Let's Encrypt staging CA.
# Needs in the environment: FQDN, ADMIN_EMAIL (the certificate contact), MAN (the k3s manifests directory).
# Optional: NODE_FQDNS, per-node names (comma separated); each gets its own certificate and Ingresses.
# Edge hardening is on by default: EDGE_HARDENING=0 turns it off; RATE_LIMIT_AVERAGE (20) and RATE_LIMIT_BURST (100) set the limit per client address.
# The node's public IP is only known after creation, so the DNS records come later. This script therefore writes
# traefik-config.yaml (Traefik as a DaemonSet), langfuse-config.yaml (Langfuse login URL) and
# fqdn-ingress.yaml (LiteLLM and the chat page on the name, Langfuse on langfuse.<name>) into a PENDING directory, and installs
# a systemd service that moves them into MAN as soon as both names resolve to this node: the first Let's Encrypt attempt
# then succeeds. It also writes ${FQDN_FILE:-$CONF_DIR/fqdn} and the service's state file (read by the login banner).
set -euo pipefail
MAN="${MAN:-/var/lib/rancher/k3s/server/manifests}"
CONF_DIR="${CONF_DIR:-/etc/ai-gateway}"
PENDING="${PENDING:-/var/lib/ai-gateway/pending}"
BIN="${BIN:-/usr/local/bin/dai-dns-wait.sh}"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
  FQDN="$(printf '%s' "$FQDN" | tr 'A-Z' 'a-z')"
  printf '%s' "$FQDN" | grep -Eq '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$' || { echo "FQDN is not a valid name: $FQDN"; exit 1; }
  case "${ADMIN_EMAIL:-}" in *@*.*) ;; *) echo "FQDN needs a real e-mail address in ADMIN_EMAIL (got: '${ADMIN_EMAIL:-}')"; exit 1 ;; esac
  CA=https://acme-v02.api.letsencrypt.org/directory
  mkdir -p "$PENDING" "$CONF_DIR"
  chmod 0755 "$CONF_DIR"          # the login banner (run as the login user) reads fqdn and dns-wait.state; secrets stay 0600 files
  rm -f "$MAN/traefik-config.yaml" "$MAN/langfuse-config.yaml" "$MAN/fqdn-ingress.yaml" "$MAN/edge-hardening.yaml" "$PENDING/node-names.yaml" "$PENDING/traefik-config.yaml"
  TLS_SECRET=", secretName: dai-tls"
  # cert-manager (HTTP-01) and Traefik on every node. Installed at once: they do not depend on DNS.
    ISSUER=letsencrypt-http; [ -z "${ACME_STAGING:-}" ] || ISSUER=letsencrypt-http-staging
    rm -f "$MAN/cert-manager.yaml"
    cat > "$MAN/cert-manager.yaml" <<FQDNEOF
apiVersion: helm.cattle.io/v1
kind: HelmChart
metadata: { name: cert-manager, namespace: kube-system }
spec:
  repo: https://charts.jetstack.io
  chart: cert-manager
  version: v1.16.2
  targetNamespace: cert-manager
  createNamespace: true
  valuesContent: |-
    crds: { enabled: true }
    resources: { requests: { cpu: 10m, memory: 48Mi } }
    webhook: { resources: { requests: { cpu: 10m, memory: 32Mi } } }
    cainjector: { resources: { requests: { cpu: 10m, memory: 48Mi } } }
---
# Let's Encrypt through HTTP-01: cert-manager serves the challenge through Traefik, whichever node Let's Encrypt reaches.
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: { name: letsencrypt-http }
spec:
  acme:
    server: $CA
    email: "$ADMIN_EMAIL"
    privateKeySecretRef: { name: letsencrypt-http-account }
    solvers: [{ http01: { ingress: { ingressClassName: traefik } } }]
---
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: { name: letsencrypt-http-staging }
spec:
  acme:
    server: https://acme-staging-v02.api.letsencrypt.org/directory
    email: "$ADMIN_EMAIL"
    privateKeySecretRef: { name: letsencrypt-http-staging-account }
    solvers: [{ http01: { ingress: { ingressClassName: traefik } } }]
FQDNEOF
    # Traefik: a DaemonSet that answers on ports 80 and 443 of every node itself (no built-in load balancer in front, so the
    # access log and the rate limit see the real client address), with a JSON access log. This version goes in at once; the
    # one with the rate limit waits in PENDING (below) until the DNS records exist and the Middleware can be applied first.
    TRAEFIK_BASE='    deployment: { kind: DaemonSet }
    updateStrategy: { type: RollingUpdate, rollingUpdate: { maxUnavailable: 1, maxSurge: 0 } }
    logs:
      access:
        enabled: true
        format: json
    service:
      spec: { type: ClusterIP }
    ports:
      web: { hostPort: 80 }'
    {
      printf '%s\n' 'apiVersion: helm.cattle.io/v1' 'kind: HelmChartConfig' 'metadata: { name: traefik, namespace: kube-system }' 'spec:' '  valuesContent: |-'
      printf '%s\n' "$TRAEFIK_BASE" '      websecure: { hostPort: 443 }'
    } > "$MAN/traefik-config.yaml"
    # Edge hardening, on by default (EDGE_HARDENING=0 turns it off): a rate limit per client address on port 443, the API reference
    # pages of LiteLLM behind the login, and a 403 for any host name that is not ours (a bare IP address, a scanner's own name).
    rm -f "$PENDING/edge-hardening.yaml"
    if [ "${EDGE_HARDENING:-1}" != 0 ]; then
      RL_AVG="${RATE_LIMIT_AVERAGE:-20}"; RL_BURST="${RATE_LIMIT_BURST:-100}"
      case "$RL_AVG$RL_BURST" in *[!0-9]*) echo "RATE_LIMIT_AVERAGE and RATE_LIMIT_BURST must be numbers"; exit 1 ;; esac
      NAMES_RE=""
      for H in $FQDN $(printf '%s' "${NODE_FQDNS:-}" | tr 'A-Z,' 'a-z '); do
        NAMES_RE="${NAMES_RE:+$NAMES_RE|}$(printf '%s' "$H" | sed 's/\./\\\\./g')"     # dots escaped for a regex inside a YAML string
      done
      cat > "$PENDING/edge-hardening.yaml" <<'FQDNEOF'
# Edge hardening (scripts/fqdn.sh). Undo: delete this file from the k3s manifests directory, and take the "http: { middlewares }" part
# off the websecure line of traefik-config.yaml.
apiVersion: traefik.io/v1alpha1
kind: Middleware
metadata: { name: rate-limit, namespace: ai-gateway }
spec:
  rateLimit: { average: @RL_AVG@, period: 1s, burst: @RL_BURST@ }      # 429 beyond this, per client address and per Traefik pod
---
apiVersion: traefik.io/v1alpha1
kind: Middleware
metadata: { name: deny-all, namespace: ai-gateway }
spec:
  ipAllowList: { sourceRange: ["127.0.0.1/32"] }                         # nobody else: answers 403
---
apiVersion: traefik.io/v1alpha1
kind: IngressRoute
metadata: { name: api-docs-login, namespace: ai-gateway }
spec:
  entryPoints: [web, websecure]
  routes:
    - kind: Rule
      match: >-
        (Path(`/openapi.json`) || PathPrefix(`/docs`) || PathPrefix(`/swagger`) || PathPrefix(`/redoc`) || Path(`/routes`) ||
        PathPrefix(`/public/`)) && !HostRegexp(`^langfuse\.`)
      priority: 20000
      middlewares: [{ name: basic-auth }]
      services: [{ name: ai-litellm, port: 4000 }]
---
apiVersion: traefik.io/v1alpha1
kind: IngressRoute
metadata: { name: unknown-host-deny, namespace: ai-gateway }
spec:
  entryPoints: [web, websecure]
  routes:
    - kind: Rule
      match: "!HostRegexp(`^(langfuse\\.)?(@NAMES_RE@)$`)"
      priority: 25000
      middlewares: [{ name: deny-all }]
      services: [{ name: chat-ui, port: 80 }]          # never reached (deny-all answers first); a real service so the access log records the refusals
FQDNEOF
      EH="$(cat "$PENDING/edge-hardening.yaml")"        # fill the placeholders with bash (the regex holds characters sed would treat specially)
      EH="${EH//@RL_AVG@/$RL_AVG}"; EH="${EH//@RL_BURST@/$RL_BURST}"; EH="${EH//@NAMES_RE@/$NAMES_RE}"
      printf '%s\n' "$EH" > "$PENDING/edge-hardening.yaml"
      TRAEFIK_443='      websecure: { hostPort: 443, http: { middlewares: [ai-gateway-rate-limit@kubernetescrd] } }'
    else
      TRAEFIK_443='      websecure: { hostPort: 443 }'
    fi
    # the final Traefik settings (with the rate limit) wait in PENDING; edge-hardening.yaml sorts before traefik-config.yaml, so
    # the Middleware is copied first
    {
      printf '%s\n' 'apiVersion: helm.cattle.io/v1' 'kind: HelmChartConfig' 'metadata: { name: traefik, namespace: kube-system }' 'spec:' '  valuesContent: |-'
      printf '%s\n' "$TRAEFIK_BASE" "$TRAEFIK_443"
    } > "$PENDING/traefik-config.yaml"
    cat > "$PENDING/dai-certificate.yaml" <<FQDNEOF
# One certificate for both names, in a Secret every Traefik reads.
apiVersion: cert-manager.io/v1
kind: Certificate
metadata: { name: dai-tls, namespace: ai-gateway }
spec:
  secretName: dai-tls
  issuerRef: { name: $ISSUER, kind: ClusterIssuer }
  dnsNames: ["$FQDN", "langfuse.$FQDN"]
FQDNEOF
  cat > "$PENDING/langfuse-config.yaml" <<FQDNEOF
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata: { name: langfuse, namespace: kube-system }
spec:
  valuesContent: |-
    langfuse:
      nextauth:
        url: https://langfuse.$FQDN
FQDNEOF
  cat > "$PENDING/fqdn-ingress.yaml" <<FQDNEOF
# https://$FQDN/ (LiteLLM API and admin UI), /chat (login), and https://langfuse.$FQDN/ ; certificates from Let's Encrypt
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: fqdn-litellm
  namespace: ai-gateway
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
spec:
  tls: [{ hosts: ["$FQDN"]$TLS_SECRET }]
  rules:
    - host: "$FQDN"
      http: { paths: [{ path: /, pathType: Prefix, backend: { service: { name: ai-litellm, port: { number: 4000 } } } }] }
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: fqdn-chat
  namespace: ai-gateway
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
    traefik.ingress.kubernetes.io/router.middlewares: ai-gateway-basic-auth@kubernetescrd
spec:
  tls: [{ hosts: ["$FQDN"]$TLS_SECRET }]
  rules:
    - host: "$FQDN"
      http: { paths: [{ path: /chat, pathType: Prefix, backend: { service: { name: chat-ui, port: { number: 80 } } } }] }
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: fqdn-langfuse
  namespace: ai-gateway
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
spec:
  tls: [{ hosts: ["langfuse.$FQDN"]$TLS_SECRET }]
  rules:
    - host: "langfuse.$FQDN"
      http: { paths: [{ path: /, pathType: Prefix, backend: { service: { name: langfuse-web, port: { number: 3000 } } } }] }
FQDNEOF
  if [ -n "${NODE_FQDNS:-}" ]; then
    # one certificate and one set of Ingresses per node name (cluster mode), so svc-dai-par01 and svc-dai-par02 are valid too
    i=0
    for NF in $(printf '%s' "$NODE_FQDNS" | tr 'A-Z,' 'a-z '); do
      printf '%s' "$NF" | grep -Eq '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$' || { echo "NODE_FQDNS: not a valid name: $NF"; exit 1; }
      i=$((i+1))
      cat >> "$PENDING/node-names.yaml" <<FQDNEOF
apiVersion: cert-manager.io/v1
kind: Certificate
metadata: { name: dai-node$i-tls, namespace: ai-gateway }
spec:
  secretName: dai-node$i-tls
  issuerRef: { name: $ISSUER, kind: ClusterIssuer }
  dnsNames: ["$NF", "langfuse.$NF"]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: node$i-litellm
  namespace: ai-gateway
  annotations: { traefik.ingress.kubernetes.io/router.entrypoints: websecure }
spec:
  tls: [{ hosts: ["$NF"], secretName: dai-node$i-tls }]
  rules:
    - host: "$NF"
      http: { paths: [{ path: /, pathType: Prefix, backend: { service: { name: ai-litellm, port: { number: 4000 } } } }] }
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: node$i-chat
  namespace: ai-gateway
  annotations:
    traefik.ingress.kubernetes.io/router.entrypoints: websecure
    traefik.ingress.kubernetes.io/router.middlewares: ai-gateway-basic-auth@kubernetescrd
spec:
  tls: [{ hosts: ["$NF"], secretName: dai-node$i-tls }]
  rules:
    - host: "$NF"
      http: { paths: [{ path: /chat, pathType: Prefix, backend: { service: { name: chat-ui, port: { number: 80 } } } }] }
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: node$i-langfuse
  namespace: ai-gateway
  annotations: { traefik.ingress.kubernetes.io/router.entrypoints: websecure }
spec:
  tls: [{ hosts: ["langfuse.$NF"], secretName: dai-node$i-tls }]
  rules:
    - host: "langfuse.$NF"
      http: { paths: [{ path: /, pathType: Prefix, backend: { service: { name: langfuse-web, port: { number: 3000 } } } }] }
---
FQDNEOF
    done
  fi
  printf '%s\n' "$FQDN" > ${FQDN_FILE:-$CONF_DIR/fqdn}

  # --- wait for DNS, then enable the certificates
  cat > "$CONF_DIR/dns-wait.conf" <<DNSEOF
NAMES="$FQDN langfuse.$FQDN"
PENDING="$PENDING"
MAN="$MAN"
STATE="$CONF_DIR/dns-wait.state"
DNSEOF
  cat > "$BIN" <<'WAITEOF'
#!/usr/bin/env bash
# dai-dns-wait.sh <conf> - wait until every name in NAMES resolves to this node (a local address or the address the internet
# sees), then move the pending manifests into the k3s manifests directory: Traefik then asks Let's Encrypt for the certificates.
# State (one line) goes to $STATE: "waiting ip=<address to use> names=<a,b> cur=<name=ips/ok|wrong|none|...>" or "ready <date>".
set -u
. "$1"
if grep -q '^ready' "$STATE" 2>/dev/null; then exit 0; fi          # done before (reboot): the manifests are already in place
while true; do
  ext=$(curl -fsS -m 5 https://api.ipify.org 2>/dev/null | grep -E '^[0-9.]+$' || true)
  mine=$( { ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1; [ -n "$ext" ] && echo "$ext"; } | sort -u )
  use=${ext:-$(echo "$mine" | head -1)}
  ok=1; cur=""
  for n in $NAMES; do
    got=$(getent ahostsv4 "$n" 2>/dev/null | awk '{print $1}' | sort -u)
    if [ -z "$got" ]; then st=none; ips=-; ok=0
    elif comm -12 <(echo "$got") <(echo "$mine") | grep -q .; then st=ok; ips=$(echo $got | tr ' ' '+')
    else st=wrong; ips=$(echo $got | tr ' ' '+'); ok=0; fi
    cur="${cur:+$cur|}$n=$ips/$st"
  done
  if [ "$ok" = 1 ]; then
    cp "$PENDING"/*.yaml "$MAN"/ && echo "ready $(date -Is)" > "$STATE"
    exit 0
  fi
  echo "waiting ip=$use names=$(echo $NAMES | tr ' ' ',') cur=$cur" > "$STATE"
  sleep "${DNS_WAIT_INTERVAL:-30}"
done
WAITEOF
  chmod 0755 "$BIN"
  echo "waiting ip=pending names=$FQDN,langfuse.$FQDN" > "$CONF_DIR/dns-wait.state"
  cat > "$UNIT_DIR/dai-dns-wait.service" <<UNITEOF
[Unit]
Description=Wait for the DNS records of the public name, then enable the certificates
After=network-online.target
Wants=network-online.target
[Service]
ExecStart=$BIN $CONF_DIR/dns-wait.conf
Restart=on-failure
RestartSec=30
[Install]
WantedBy=multi-user.target
UNITEOF
  if [ -d /run/systemd/system ] && [ -z "${NO_SYSTEMD:-}" ]; then systemctl daemon-reload; systemctl enable --now dai-dns-wait.service; fi
  echo "FQDN $FQDN: certificates are enabled as soon as the DNS records of $FQDN and langfuse.$FQDN point to this node"
