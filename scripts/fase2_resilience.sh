#!/usr/bin/env bash
# Prueba de resiliencia de la fase 2: se paran y reinician fuentes y base de datos, y se comprueba EN LA BASE DE DATOS
# que el gateway las detecta, sigue vivo y se recupera solo.
#
# "Hecho cuando": se paran y reinician los simuladores y el gateway se recupera solo, sin perder el servicio.
#
# Uso: scripts/fase2_resilience.sh        (con `docker compose up -d` ya ejecutado). Dura unos minutos.
set -uo pipefail
cd "$(dirname "$0")/.."

fail=0
pass() { printf '  \033[32mOK\033[0m    %s\n' "$1"; }
bad()  { printf '  \033[31mFALLO\033[0m %s\n' "$1"; fail=1; }
step() { printf '\n== %s\n' "$1"; }

sql()  { docker compose exec -T timescaledb psql -U lab -d lab -Atc "$1" 2>/dev/null; }
now()  { date -u +%Y-%m-%dT%H:%M:%S.%NZ; }
nvars() { case "$1" in modbus-plc|opcua-station) echo 7 ;; mqtt-sensors) echo 5 ;; esac; }

# wait_for <segundos> <descripción> <función> [args…] : repite hasta que la función devuelva 0
wait_for() {
  local timeout=$1 desc=$2; shift 2
  local end=$((SECONDS + timeout))
  while (( SECONDS < end )); do "$@" && { pass "$desc"; return 0; }; sleep 1; done
  bad "$desc (no ocurrió en ${timeout}s)"; return 1
}

has_event()  { [ "$(sql "select count(*) from source_events where device='$1' and state='$2' and ts >= '$3'")" -ge 1 ] 2>/dev/null; }
fresh_good() { [ "$(sql "select count(*) from measurements where device='$1' and quality='good' and ts > now() - interval '5 seconds'")" -ge 1 ] 2>/dev/null; }

gw_id()      { docker compose ps -q gateway; }
gw_started() { docker inspect -f '{{.State.StartedAt}}' "$(gw_id)"; }
gw_health()  { docker inspect -f '{{.State.Health.Status}}' "$(gw_id)"; }

GW_START=$(gw_started)
check_gateway_alive() {
  [ "$(gw_started)" = "$GW_START" ] && [ "$(gw_health)" = "healthy" ] \
    && pass "gateway sigue siendo el mismo proceso y healthy (sin reinicios)" \
    || bad "el gateway se reinició o no está healthy ($(gw_health))"
}

# scenario <etiqueta> <servicio> <stop|kill> <dispositivo…>
scenario() {
  local label=$1 svc=$2 mode=$3; shift 3
  local devices=("$@")
  step "$label"
  local t0; t0=$(now)
  if [ "$mode" = kill ]; then docker compose kill -s KILL "$svc" >/dev/null 2>&1; else docker compose stop -t 5 "$svc" >/dev/null 2>&1; fi

  for d in "${devices[@]}"; do
    wait_for 30 "$d: evento 'down' registrado" has_event "$d" down "$t0"
  done
  sleep 2
  for d in "${devices[@]}"; do
    local n; n=$(sql "select count(distinct variable) from measurements where device='$d' and quality='no_comm' and ts >= '$t0'")
    [ "$n" = "$(nvars "$d")" ] && pass "$d: las $n variables constan como no_comm" || bad "$d: no_comm en $n de $(nvars "$d") variables"
  done
  for other in modbus-plc opcua-station mqtt-sensors; do
    [[ " ${devices[*]} " == *" $other "* ]] && continue
    fresh_good "$other" && pass "$other: sigue recibiendo datos durante la caída" || bad "$other: dejó de recibir datos"
  done
  check_gateway_alive

  docker compose start "$svc" >/dev/null 2>&1
  for d in "${devices[@]}"; do
    wait_for 60 "$d: evento 'up' tras reiniciar" has_event "$d" up "$t0"
    wait_for 30 "$d: vuelven datos en vivo (good)" fresh_good "$d"
  done
  check_gateway_alive
}

step "Estado de partida"
for d in modbus-plc opcua-station mqtt-sensors; do fresh_good "$d" && pass "$d: datos en vivo" || bad "$d: sin datos en vivo"; done

scenario "1. Se para y arranca el PLC Modbus (docker stop)"            modbus-plc    stop modbus-plc
scenario "2. Se para y arranca el servidor OPC UA (docker stop)"       opcua-station stop opcua-station
scenario "3. Los sensores MQTT mueren sin despedirse (kill -9, Last Will)" mqtt-sensors  kill mqtt-sensors
scenario "4. Cae el broker MQTT (los sensores quedan incomunicados)"   mosquitto     stop mqtt-sensors

step "5. Cae la base de datos 20 s: el gateway amortigua y no pierde datos al volver"
t0=$(now)
docker compose stop -t 5 timescaledb >/dev/null 2>&1
sleep 20
check_gateway_alive
# Se captura primero: con `pipefail`, `grep -q` cierra la tubería y hace fallar a `docker compose logs` (SIGPIPE).
recent_logs=$(docker compose logs --since 60s gateway 2>&1)
grep -q "base de datos no disponible" <<<"$recent_logs" \
  && pass "el gateway registró la caída de la base de datos" || bad "no hay rastro de la caída de la BD en los logs"
t1=$(now)
docker compose start timescaledb >/dev/null 2>&1
wait_for 60 "la base de datos vuelve a aceptar consultas" bash -c "docker compose exec -T timescaledb pg_isready -U lab -d lab >/dev/null 2>&1"
wait_for 60 "el gateway vuelve a escribir (datos en vivo)" fresh_good modbus-plc
sleep 3
# Durante el hueco [t0+5s, t1] la BD estaba parada. Si las muestras amortiguadas se volcaron, hay filas con esos ts.
inside=$(sql "select count(*) from measurements where device='modbus-plc' and ts > '$t0'::timestamptz + interval '6 seconds' and ts < '$t1'")
expected=$((14 * 7))   # ~14 s completos x 7 variables a 1 sondeo/s
if [ "${inside:-0}" -ge $((expected * 8 / 10)) ]; then
  pass "Modbus: $inside filas con marca de tiempo DENTRO de la caída (esperadas ~$expected): se amortiguaron y volcaron"
else
  bad "Modbus: solo $inside filas dentro de la caída (esperadas ~$expected): se perdieron datos"
fi
# El gateway informa su estado cada 30 s: esperamos una línea POSTERIOR a la recuperación.
stats_lines() { docker compose logs gateway 2>&1 | grep -c "estado:"; }
before=$(stats_lines)
wait_for 45 "el gateway informa su estado tras la recuperación" bash -c "[ \$(docker compose logs gateway 2>&1 | grep -c 'estado:') -gt $before ]"
last=$(docker compose logs gateway 2>&1 | grep "estado:" | tail -1)
dropped=$(sed -E 's/.*descartadas=([0-9]+).*/\1/' <<<"$last")
[ "${dropped:-x}" = "0" ] && pass "descartadas por buffer lleno: 0" || bad "descartadas por buffer lleno: '${dropped:-sin dato}'"
grep -q "bd=ok" <<<"$last" && pass "el gateway informa bd=ok" || bad "el gateway no informa bd=ok: $last"
check_gateway_alive

step "Resumen"
echo "  muestras con calidad 'bad' en todo el historial: $(sql "select count(*) from measurements where quality='bad'") (se espera 0)"
sql "select device, state, to_char(ts,'HH24:MI:SS') from source_events order by ts" | sed 's/^/  evento: /' | tail -25
echo
[ "$fail" = 0 ] && echo "Fase 2 (resiliencia): todo OK" || { echo "Fase 2 (resiliencia): hay fallos"; exit 1; }
