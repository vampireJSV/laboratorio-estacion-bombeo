#!/usr/bin/env bash
# Verificación rápida (fases 0 y 2): ¿simuladores, base de datos y gateway arriba, respondiendo y con datos fluyendo?
# Uso: scripts/smoke.sh        (con `docker compose up -d` ya ejecutado)
set -uo pipefail
cd "$(dirname "$0")/.."

fail=0
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$1"; }
ko()   { printf '  \033[31mFALLO\033[0m %s\n' "$1"; fail=1; }
step() { printf '\n%s\n' "$1"; }

# Lee un valor de .env si existe; si no, el defecto.
port() { local v; v=$(grep -E "^$1=" .env 2>/dev/null | cut -d= -f2); echo "${v:-$2}"; }

step "1. Pruebas unitarias (simuladores y gateway)"
if (cd simulators && python3 -I -m unittest discover -s tests -t . 2>&1 | tail -3); then ok "unittest simuladores"; else ko "unittest simuladores"; fi
if (cd gateway && python3 -I -m unittest discover -s tests -t . 2>&1 | tail -3); then ok "unittest gateway"; else ko "unittest gateway"; fi

step "2. Estado de los contenedores"
for svc in modbus-plc opcua-station mosquitto mqtt-sensors timescaledb gateway; do
  health=$(docker compose ps --format '{{.Health}}' "$svc" 2>/dev/null)
  [ "$health" = "healthy" ] && ok "$svc healthy" || ko "$svc: '${health:-no está en marcha}'"
done

step "3. Puertos accesibles desde el host (127.0.0.1)"
for pair in "Modbus:$(port MODBUS_HOST_PORT 5020)" "OPC UA:$(port OPCUA_HOST_PORT 4840)" \
            "MQTT:$(port MQTT_HOST_PORT 1883)" "TimescaleDB:$(port DB_HOST_PORT 5433)"; do
  name=${pair%%:*}; p=${pair##*:}
  if (exec 3<>"/dev/tcp/127.0.0.1/$p") 2>/dev/null; then ok "$name en :$p"; else ko "$name en :$p"; fi
done

step "4. Un dato real por protocolo (cliente del propio protocolo)"
out=$(docker compose exec -T modbus-plc  python -m modbus_sim.check 2>&1) && ok "Modbus  $out" || ko "Modbus  $out"
out=$(docker compose exec -T opcua-station python -m opcua_sim.check 2>&1 | tail -1) && ok "OPC UA  $out" || ko "OPC UA  $out"
out=$(docker compose exec -T mqtt-sensors python -m mqtt_sim.check 2>&1) && ok "MQTT    $out" || ko "MQTT    $out"

step "5. TimescaleDB"
ver=$(docker compose exec -T timescaledb psql -U lab -d lab -Atc "select extversion from pg_extension where extname='timescaledb'" 2>&1)
[ -n "$ver" ] && [[ "$ver" != *ERROR* ]] && ok "extensión timescaledb $ver" || ko "extensión timescaledb: '$ver'"

step "6. Gateway: datos en vivo en la base de datos (últimos 10 s, calidad good)"
for dev in modbus-plc opcua-station mqtt-sensors; do
  n=$(docker compose exec -T timescaledb psql -U lab -d lab -Atc "select count(*) from measurements where device='$dev' and quality='good' and ts > now() - interval '10 seconds'" 2>&1)
  [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -gt 0 ] && ok "$dev: $n muestras" || ko "$dev: sin datos ('$n')"
done

echo
[ "$fail" = 0 ] && echo "Verificación rápida: todo OK" || { echo "Verificación rápida: hay fallos"; exit 1; }
