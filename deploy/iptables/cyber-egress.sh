#!/bin/bash
# Block browser, cyber and openhands (172.30.5.0/24) networks from reaching the home LAN, Tailscale,
# and other private Docker subnets. Idempotent.
set -euo pipefail

RULES=(
  "172.30.5.0/24 192.168.0.0/24"
  "172.30.5.0/24 100.64.0.0/10"
  "172.30.5.0/24 172.16.0.0/12"
  "172.30.1.0/24 192.168.0.0/24"
  "172.30.1.0/24 100.64.0.0/10"
  "172.30.1.0/24 172.16.0.0/12"
  "172.30.0.0/24 192.168.0.0/24"
  "172.30.0.0/24 100.64.0.0/10"
  "172.30.0.0/24 172.16.0.0/12"
)

for rule in "${RULES[@]}"; do
  read -r source dest <<<"$rule"
  if ! iptables -C DOCKER-USER -s "$source" -d "$dest" -j DROP 2>/dev/null; then
    iptables -I DOCKER-USER -s "$source" -d "$dest" -j DROP
  fi
done

echo "reglas de aislamiento aplicadas"
