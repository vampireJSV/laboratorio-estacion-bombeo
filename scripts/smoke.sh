#!/usr/bin/env bash
# Verificación rápida (fases 0, 2 y 4): ¿simuladores, base de datos y gateway arriba, respondiendo y con datos fluyendo?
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
            "MQTT:$(port MQTT_HOST_PORT 1883)" "TimescaleDB:$(port DB_HOST_PORT 5433)" \
            "Interfaz web:$(port WEB_HOST_PORT 8080)"; do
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

step "7. Interfaz web (fase 4): página, estado, flujo en vivo e histórico"
web="http://127.0.0.1:$(port WEB_HOST_PORT 8080)"
code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$web/") && [ "$code" = 200 ] && ok "GET / -> 200" || ko "GET / -> '$code'"
out=$(curl -s -m 5 "$web/api/state" | python3 -c "import sys,json; j=json.load(sys.stdin); d=j['devices']; assert len(d)==3 and all(v=='up' for v in d.values()), d; print(len(j['samples']), 'variables en memoria')" 2>&1) \
  && ok "/api/state: 3 dispositivos 'up', $out" || ko "/api/state: $out"
stream=$(timeout 3 curl -sN "$web/api/stream" 2>/dev/null || true)   # curl muere por el timeout: se captura antes de grep (pipefail)
grep -q '^event: snapshot' <<<"$stream" && grep -q '^event: sample' <<<"$stream" \
  && ok "/api/stream: foto inicial y muestras en vivo" || ko "/api/stream: no llegó la foto o las muestras"
out=$(curl -s -m 8 "$web/api/history?variable=level&minutes=2" | python3 -c "import sys,json; j=json.load(sys.stdin); n={k:len(v) for k,v in j['series'].items()}; assert len(n)==3 and all(x>5 for x in n.values()), n; print(n)" 2>&1) \
  && ok "/api/history (BD): $out" || ko "/api/history: $out"
code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$web/audit.html") && [ "$code" = 200 ] && ok "GET /audit.html -> 200" || ko "GET /audit.html -> '$code'"
out=$(curl -s -m 5 "$web/api/stats" | python3 -c "import sys,json; j=json.load(sys.stdin); d=j['devices']; assert all(v['received']>0 for v in d.values()), d; s=j['store']; assert s['connected'] and s['raw_dropped']==0, s; print('recibidas', {k:v['received'] for k,v in d.items()}, '· raw descartadas', s['raw_dropped'])" 2>&1) \
  && ok "/api/stats: $out" || ko "/api/stats: $out"
n=$(docker compose exec -T timescaledb psql -U lab -d lab -Atc "SELECT count(*) FROM measurements m LEFT JOIN raw_log r USING (ts, device, variable) WHERE r.ts IS NULL AND m.ts > (SELECT min(ts) FROM raw_log) AND m.ts < now() - interval '5 seconds'" 2>&1)
[ "$n" = 0 ] && ok "toda medición reciente tiene su evidencia en raw_log" || ko "mediciones sin evidencia en raw_log: '$n'"
code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' -X POST "$web/api/state") && [ "$code" = 405 ] && ok "POST rechazado (405): solo lectura" || ko "POST -> '$code'"

echo
[ "$fail" = 0 ] && echo "Verificación rápida: todo OK" || { echo "Verificación rápida: hay fallos"; exit 1; }
