#!/usr/bin/env bash
# Live demo of S02, S05 and S06 for screen recording. Run from the workstation.
# Removes the controls for the baseline, then restores them (also on failure).
# NOPAUSE=1 runs without waiting for Enter.
set -euo pipefail

HOST=k8s-controller@10.20.0.15
ID="video-$(date +%m%d-%H%M%S)"
PUBKEY="${COSIGN_PUB:-$HOME/.config/cosign/dacn2/cosign.pub}"
REPO=gitlab.lab.home.arpa:5050/root/cicd-lab
UNSIGNED="$REPO@sha256:7bdaa25d08d91ad082f03881f94cb861d4c4d1a6d46c4d18870e6487e606c041"
SIGNED="$REPO@sha256:c7ff0300a01de4df9851d9214b39884413009320e2b4c6204d975e07c2c43686"
cd "$(dirname "$0")/.."

remote() { ssh -n -o BatchMode=yes "$HOST" "cd dacn2 && $1"; }
title() {
  printf '\n\033[1;36m=== %s ===\033[0m\n' "$1"
  if [[ -z "${NOPAUSE:-}" ]]; then read -r -p "[Enter] " _; fi
}
show() { printf '\033[1;33m$ %s\033[0m\n' "$1"; remote "$1"; }
scenario() { show "python3 scenarios/run.py run $1 --mode $2 --run-id $ID-$2 --context \$(kubectl config current-context)"; }
netpol_on() { show "kubectl apply -f security/network-policy.yaml"; }
falco_on() {
  show "helm upgrade --install falco falcosecurity/falco --version 9.2.2 -n falco --create-namespace -f security/falco-values.yaml --set 'nodeSelector.kubernetes\.io/hostname=k8s-worker' --wait --timeout 7m >/dev/null"
  # Helm returns before the DaemonSet pod is ready; wait, then let the probe attach.
  show "kubectl -n falco rollout status ds/falco --timeout=420s"
  remote "sleep 15"
}
policy_on() {
  printf '\033[1;33m$ run.py render-policy --public-key cosign.pub | kubectl apply -f -\033[0m\n'
  python3 scenarios/run.py render-policy --public-key "$PUBKEY" |
    ssh -o BatchMode=yes "$HOST" "kubectl apply -f - && sleep 20"
}
s02() { show "python3 scenarios/run.py run S02 --mode $1 --run-id $ID-$1 --context \$(kubectl config current-context) --unsigned $UNSIGNED --signed $SIGNED"; }
restore() {
  echo "--- restoring hardened state"
  policy_on >/dev/null
  netpol_on >/dev/null
  falco_on >/dev/null
}
trap restore EXIT

probes() {
  show "for u in http://api:8080/message http://decoy.demo-decoy:8080/; do echo \$u; kubectl -n demo-app exec deploy/frontend -- python -c 'import sys,urllib.request
try: print(urllib.request.urlopen(sys.argv[1],timeout=4).read().decode())
except Exception as e: print(\"BLOCKED\",e)' \$u; done"
}

title "Lab: two nodes and the demo workloads"
show "kubectl get nodes; kubectl get pods -n demo-app -o wide; kubectl get pods -n demo-decoy"

title "S02 baseline: no signature policy, an unsigned image is admitted"
show "kubectl delete imagevalidatingpolicy verify-demo-images --ignore-not-found"
remote "sleep 15"
s02 baseline
show "cat evidence/S02/$ID-baseline/observations.json"

title "S02 hardened: only images signed with the lab key are admitted"
policy_on
s02 hardened
show "cat evidence/S02/$ID-hardened/observations.json"

title "S05 baseline: no NetworkPolicy, frontend reaches api and decoy"
show "kubectl delete -f security/network-policy.yaml --ignore-not-found"
show "kubectl get networkpolicy -n demo-app"
probes
scenario S05 baseline

title "S05 hardened: default deny, only frontend to api is allowed"
netpol_on
show "kubectl get networkpolicy -n demo-app"
probes
scenario S05 hardened

title "S06 baseline: no runtime sensor"
show "helm uninstall falco -n falco --wait --ignore-not-found"
scenario S06 baseline
show "cat evidence/S06/$ID-baseline/observations.json"

title "S06 hardened: install Falco, run the same shell command"
falco_on
scenario S06 hardened
show "cat evidence/S06/$ID-hardened/observations.json"

title "Result files for run $ID"
show "head -n 20 evidence/S0[256]/$ID-*/summary.md"
