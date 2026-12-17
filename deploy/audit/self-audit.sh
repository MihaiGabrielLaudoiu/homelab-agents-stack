#!/bin/bash
# Weekly security/health audit for the home server. Prints a compact report.
set -uo pipefail

findings=()
add() { findings+=("$1"); }

# 1. Services listening on all interfaces (informational, LAN is trusted).
public_ports=$(ss -tlnH 2>/dev/null | awk '$4 ~ /^(0\.0\.0\.0|\[::\]):/ {split($4,a,":"); print a[length(a)]}' | sort -nu | tr '\n' ' ')
[ -n "$public_ports" ] && add "Puertos en 0.0.0.0: $public_ports"

# 2. Containers running privileged or with the Docker socket mounted.
for c in $(docker ps --format '{{.Names}}'); do
  if [ "$(docker inspect "$c" --format '{{.HostConfig.Privileged}}' 2>/dev/null)" = "true" ]; then
    add "Privilegiado: $c"
  fi
  if docker inspect "$c" --format '{{range .Mounts}}{{.Source}} {{end}}' 2>/dev/null | grep -q '/var/run/docker.sock'; then
    add "Acceso al socket Docker: $c"
  fi
done

# 3. Secret file permissions.
for f in /opt/docker/.env /opt/homelab-agents/.env; do
  [ -f "$f" ] || continue
  mode=$(stat -c '%a' "$f")
  [ "$mode" != "600" ] && add "Permisos $mode en $f"
done

# 4. Leaked credentials in container logs (only count, never print).
leaks=$(for c in $(docker ps --format '{{.Names}}'); do
  docker logs "$c" --since 24h 2>&1 | grep -cE 'sk-[A-Za-z0-9]{20,}|[0-9]{8,10}:AA[A-Za-z0-9_-]{30,}' || true
done | awk '{s+=$1} END {print s+0}')
[ "$leaks" -gt 0 ] && add "Posibles secretos en logs de contenedores: $leaks coincidencias"

# 5. Backups and disk.
newest=$(find /opt/docker/duplicati/backups -type f -printf '%T@\n' 2>/dev/null | sort -n | tail -1)
if [ -n "$newest" ]; then
  age_h=$(( ( $(date +%s) - ${newest%.*} ) / 3600 ))
  [ "$age_h" -gt 36 ] && add "Backup con $age_h h de antigüedad"
else
  add "No se encontraron backups de Duplicati"
fi
disk=$(df / | awk 'NR==2 {gsub("%","",$5); print $5}')
[ "$disk" -gt 85 ] && add "Disco al $disk%"

# 6. Firewall isolation rules still present.
for net in 172.30.0.0/24 172.30.1.0/24; do
  iptables -S DOCKER-USER 2>/dev/null | grep -q -- "-s $net -d 192.168.0.0/24 -j DROP" \
    || add "Falta regla de aislamiento para $net"
done

# 7. Restart loops.
for c in $(docker ps -a --format '{{.Names}}'); do
  restarts=$(docker inspect "$c" --format '{{.RestartCount}}' 2>/dev/null || echo 0)
  [ "${restarts:-0}" -gt 5 ] && add "Reinicios elevados: $c ($restarts)"
done

if [ ${#findings[@]} -eq 0 ]; then
  echo "AUDITORIA OK: sin hallazgos."
  exit 0
fi
printf 'AUDITORIA homelab (%s hallazgos)\n' "${#findings[@]}"
printf -- '- %s\n' "${findings[@]}"
