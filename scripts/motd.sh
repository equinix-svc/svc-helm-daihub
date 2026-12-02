# DAI Hub login banner. Day 0 installs this file as /etc/profile.d/dai-hub-motd.sh on single and server nodes.
# It is shown on interactive logins only (not for scp, "ssh host command" or VS Code Remote-SSH). It never prints a secret. MOTD_FORCE=1 shows it anywhere (testing).
[ -n "${BASH_VERSION:-}" ] || return 0 2>/dev/null
if [ -z "${MOTD_FORCE:-}" ]; then
  case $- in *i*) ;; *) return 0 2>/dev/null ;; esac
  [ -t 1 ] || return 0
  [ -z "${DAIHUB_MOTD_SHOWN:-}" ] || return 0
fi
export DAIHUB_MOTD_SHOWN=1

_daihub_motd() {
  local dns dip B="" D="" G="" Y="" R="" N="" ip host ready total status fqdn base pods nodes certs vols
  if [ -z "${NO_COLOR:-}" ]; then B=$'\e[1m'; D=$'\e[2m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; fi
  _k() {   # kubectl as the login user (kubeconfig copied by Day 0), else sudo; never blocks the login for long
    if [ -r "$HOME/.kube/config" ]; then KUBECONFIG="$HOME/.kube/config" timeout 3 k3s kubectl "$@" 2>/dev/null
    else timeout 3 sudo -n k3s kubectl "$@" 2>/dev/null; fi
  }
  # --- status per component: green when every copy is ready, yellow when some are, red when none or not found
  _row() { _label=$1; _col=0; }                        # start a layer line
  _item() {  # <name> <ready> <total>
    local c mark
    if [ "$3" -gt 0 ] && [ "$2" -eq "$3" ]; then c=$G; mark="ok"; elif [ "$2" -gt 0 ]; then c=$Y; mark="!!"; else c=$R; mark="XX"; fi
    [ -z "${NO_COLOR:-}" ] && mark="●"
    if [ "$_col" -eq 3 ]; then printf '\n'; _label=""; _col=0; fi
    [ "$_col" -eq 0 ] && printf '  %-14s' "$_label"
    local text="$1 $2/$3"
    printf '%s%s%s %s%*s' "$c" "$mark" "$N" "$text" "$(( ${#text} < 18 ? 18 - ${#text} : 1 ))" ""
    _col=$((_col+1))
  }
  _pods() {  # <name> <namespace> <pod name regex> [optional: skip the item when no pod exists]
    local r t
    read -r r t < <(awk -v ns="$2" -v re="$3" '$1==ns && $2 ~ re && $4!="Terminating" && $4!="Completed"{t++; split($3,a,"/"); if($4=="Running" && a[1]==a[2]) r++} END{print r+0, t+0}' <<<"$pods")
    [ -n "${4:-}" ] && [ "$t" -eq 0 ] && return 0
    _item "$1" "$r" "$t"
  }
  _status() {
    local r t
    printf '  %sSTATUS%s\n' "$B" "$N"
    _row "Control plane"
    nodes=$(_k get nodes --no-headers)
    read -r r t < <(awk 'NF{t++; if($2=="Ready") r++} END{print r+0, t+0}' <<<"$nodes"); _item "Nodes" "$r" "$t"
    _pods "Cluster DNS" kube-system '^coredns-'
    _pods "API address" kube-system '^kube-vip-' optional
    printf '\n'; _row "Web exposure"
    _pods "Traefik" kube-system '^traefik-'
    _pods "cert-manager" cert-manager '^cert-manager'
    certs=$(_k -n ai-gateway get certificates.cert-manager.io --no-headers)
    read -r r t < <(awk 'NF{t++; if($2=="True") r++} END{print r+0, t+0}' <<<"$certs"); [ "$t" -gt 0 ] && _item "Certificates" "$r" "$t"
    printf '\n'; _row "Services"
    _pods "LiteLLM" ai-gateway '^ai-litellm-'
    _pods "Presidio" ai-gateway '^presidio-'
    _pods "LLM Guard" ai-gateway '^llm-guard-'
    _pods "Langfuse" ai-gateway '^langfuse-(web|worker)-'
    _pods "RAG service" ai-gateway '^rag-service-'
    _pods "Chat page" ai-gateway '^chat-ui-'
    _pods "Guardrail bench" ai-gateway '^guard-bench-' optional
    printf '\n'; _row "Data"
    _pods "PostgreSQL" ai-gateway '^postgres-'
    _pods "Redis" ai-gateway '^redis-'
    _pods "ClickHouse" ai-gateway '^clickhouse-'
    _pods "SeaweedFS" ai-gateway '^langfuse-s3-'
    _pods "Qdrant" ai-gateway '^qdrant-'
    vols=$(_k -n longhorn-system get volumes.longhorn.io --no-headers -o custom-columns=S:.status.state,R:.status.robustness)
    read -r r t < <(awk '$1=="attached"{t++; if($2=="healthy") r++} END{print r+0, t+0}' <<<"$vols"); [ "$t" -gt 0 ] && _item "Volumes" "$r" "$t"
    printf '\n\n'
  }
  host=$(hostname)
  ip=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
  ip=${ip:-<node-ip>}
  fqdn=$(cat /etc/ai-gateway/fqdn 2>/dev/null)             # set by Day 0 when the node has a public name with a signed certificate
  base="https://${fqdn:-$ip}"
  pods=$(_k get pods -A --no-headers)
  read -r ready total < <(awk '$1=="ai-gateway" && $4!="Terminating" && $4!="Completed"{t++; split($3,a,"/"); if($4=="Running" && a[1]==a[2]) r++} END{print r+0, t+0}' <<<"$pods")
  if [ "${total:-0}" -eq 0 ]; then status="${Y}not available yet (k3s or the stack is still starting)${N}"
  elif [ "$ready" -eq "$total" ]; then status="${G}${ready}/${total} pods ready${N}"
  else status="${Y}${ready}/${total} pods ready${N}  ${D}(first start takes about 10 minutes)${N}"; fi

  printf '\n%sDAI Hub%s · AI gateway on k3s          %s%s%s\n' "$B" "$N" "$D" "$host" "$N"
  printf '%s\n' "──────────────────────────────────────────────────────────────────────────────"
  printf '  Stack       %s\n\n' "$status"
  if [ -n "$pods" ]; then _status; fi
  dns=$(cat /etc/ai-gateway/dns-wait.state 2>/dev/null)
  case "$dns" in
    waiting*)
      dip=${dns#*ip=}; dip=${dip%% *}; [ "$dip" = pending ] && dip="this node's public IP (see the portal)"
      printf '  %s! DNS not ready%s: set the A record(s) to %s%s%s\n' "$Y" "$N" "$B" "$dip" "$N"
      if [ "${dns#*cur=}" != "$dns" ]; then
        for it in $(printf '%s' "${dns#*cur=}" | tr '|' ' '); do
          nm=${it%%=*}; rest=${it#*=}; ips=${rest%/*}; st=${rest##*/}
          case "$st" in ok) tag="ok" ;; none) tag="not found" ;; *) tag="WRONG: this node is $dip" ;; esac
          printf '      %-42s now %-16s (%s)\n' "$nm" "${ips/#-/none}" "$tag"
        done
      else
        for n in $(printf '%s' "${dns#*names=}" | tr ',' ' '); do printf '      %s\n' "$n"; done
      fi
      printf '    The certificates are requested automatically within a minute of the records resolving.\n\n' ;;
  esac
  # a node that joined a cluster: the stack runs, but the name and credential files are on the node that installed it
  local joined=""
  [ ! -e /etc/ai-gateway/credentials.env ] && [ "${total:-0}" -gt 0 ] && [ "$(grep -c . <<<"$nodes")" -gt 1 ] && joined=1
  if [ -n "$joined" ]; then
    printf '  Web addresses and logins: see node 1, the first node of the cluster.\n\n'
  else
    printf '  %sWEB INTERFACES%s\n' "$B" "$N"
    printf '  %-15s %-35s %s\n' "Chat page"      "$base/chat/"               "login: the admin account"
    awk '$1=="ai-gateway" && $2 ~ /^guard-bench-/ {f=1} END{exit !f}' <<<"$pods" && printf '  %-15s %-35s %s\n' "Guardrail bench" "$base/guardrails/"      "login: the admin account"
    printf '  %-15s %-35s %s\n' "LiteLLM admin"  "$base/ui/"                 "login: the admin account"
    printf '  %-15s %-35s %s\n' "LiteLLM API"    "$base/"                    "Authorization: Bearer <key>"
    if [ -n "$fqdn" ]; then
      printf '  %-15s %-35s %s\n' "Langfuse"     "https://langfuse.$fqdn"    "login: the admin account"
      printf '  %-15s %-35s %s\n' "Qdrant"       "http://localhost:6333/dashboard" "SSH tunnel (not exposed)"
      printf '  %-15s %-35s %s\n' "SeaweedFS"    "http://localhost:8888"     "SSH tunnel (RAG documents)"
      printf '\n  Tunnel for Qdrant or SeaweedFS, from your laptop (change the service and port):\n'
    else
      printf '  %-15s %-35s %s\n' "Langfuse"     "http://localhost:3000"     "SSH tunnel (below)"
      printf '  %-15s %-35s %s\n' "Qdrant"       "http://localhost:6333/dashboard" "SSH tunnel"
      printf '  %-15s %-35s %s\n' "SeaweedFS"    "http://localhost:8888"     "SSH tunnel (RAG documents)"
      printf '\n  Tunnel, from your laptop (change the service and port per interface):\n'
    fi
    if [ -n "$fqdn" ]; then
      printf '    ssh -L 6333:localhost:6333 %s@%s \\\n' "${USER:-<user>}" "$ip"
      printf '        "sudo k3s kubectl -n ai-gateway port-forward svc/qdrant 6333"\n\n'
    else
      printf '    ssh -L 3000:localhost:3000 %s@%s \\\n' "${USER:-<user>}" "$ip"
      printf '        "sudo k3s kubectl -n ai-gateway port-forward svc/langfuse-web 3000"\n\n'
    fi
    printf '  %-15s sudo cat /etc/ai-gateway/credentials.env  (ADMIN_EMAIL / ADMIN_PASSWORD)\n\n' "Credentials"
  fi
  printf '  %sTIPS%s\n' "$B" "$N"
  if [ -n "$joined" ]; then :
  elif [ -n "$fqdn" ]; then printf '   • The certificate is signed (Let'"'"'s Encrypt) on %s.\n' "$fqdn"
  else printf '   • The browser warns about the certificate: it is Traefik'"'"'s default, accept it.\n'; fi
  printf '   • Pods:      sudo k3s kubectl -n ai-gateway get pods\n'
  printf '   • Logs:      sudo k3s kubectl -n ai-gateway logs deploy/ai-litellm --tail=30\n'
  printf '   • Health:    curl -fsSL https://raw.githubusercontent.com/equinix-svc/svc-helm-daihub/main/scripts/check-install.sh \\\n'
  printf '                  | sudo bash\n'
  printf '   • RAG:       add .txt/.md files to bucket rag-docs (SeaweedFS), then ingest (rag-service, POST /ingest)\n'
  printf '   • Day 0 log: /var/log/day0.log\n\n'
}
_daihub_motd
unset -f _daihub_motd _k _row _item _pods _status 2>/dev/null
unset _label _col 2>/dev/null
