#!/bin/bash
# Block browser, cyber and openhands (192.0.2.20/24) networks from reaching the home LAN, Tailscale,
# and other private Docker subnets. Idempotent.
set -euo pipefail

RULES=(
  "192.0.2.20/24 192.0.2.19/24"
  "192.0.2.20/24 198.51.100.21/10"
  "192.0.2.20/24 192.0.2.22/12"
  "192.0.2.17/24 192.0.2.19/24"
  "192.0.2.17/24 198.51.100.21/10"
  "192.0.2.17/24 192.0.2.22/12"
  "192.0.2.15/24 192.0.2.19/24"
  "192.0.2.15/24 198.51.100.21/10"
  "192.0.2.15/24 192.0.2.22/12"
)

for rule in "${RULES[@]}"; do
  read -r source dest <<<"$rule"
  if ! iptables -C DOCKER-USER -s "$source" -d "$dest" -j DROP 2>/dev/null; then
    iptables -I DOCKER-USER -s "$source" -d "$dest" -j DROP
  fi
done

echo "reglas de aislamiento aplicadas"
