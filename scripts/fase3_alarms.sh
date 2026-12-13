#!/usr/bin/env bash
# Prueba de la fase 3: se INYECTAN fallos en los simuladores y se comprueba, en la base de datos, que las alarmas
# salen, se registran y se cierran correctamente.
#
# Escenarios (todos con acciones realistas sobre el proceso, sin atajos):
#   A  nivel alto: PLC en manual con la bomba parada -> el depósito se llena solo (histéresis incluida)
#   B  pérdida de comunicación: se para el servidor OPC UA (con retardo de 5 s antes de alarmar)
#   C  persistencia: la alarma sobrevive a un reinicio del gateway y se cierra al volver el dispositivo
#   D  sensor colgado: `docker pause` de los sensores MQTT (la conexión sigue abierta, pero no publican)
#   E  nivel bajo: PLC en manual con la bomba en marcha -> el depósito se vacía
#   F  unit id Modbus mal configurado en el gateway: el PLC responde con excepción 0x0B (dispositivo "up" pero sin
#      dato válido) -> alarmas "sin dato válido" de Modbus y evidencia de la excepción en raw_log
#
# No se pueden provocar con estos simuladores (su modelo no supera 4,6 bar ni 23 °C): pressure_high y temperature_high.
#
# Uso: scripts/fase3_alarms.sh [A B C D E F]     (por defecto todos; dura ~12-14 minutos)
set -uo pipefail
cd "$(dirname "$0")/.."

fail=0
pass() { printf '  \033[32mOK\033[0m    %s\n' "$1"; }
bad()  { printf '  \033[31mFALLO\033[0m %s\n' "$1"; fail=1; }
info() { printf '        %s\n' "$1"; }
step() { printf '\n== %s\n' "$1"; }

sql() { docker compose exec -T timescaledb psql -U lab -d lab -Atc "$1" 2>/dev/null; }
now() { date -u +%Y-%m-%dT%H:%M:%S.%NZ; }
num() { awk -v a="$1" -v b="$2" -v op="$3" 'BEGIN{ exit !(op=="ge" ? a>=b : op=="le" ? a<=b : op=="gt" ? a>b : a<b) }'; }

wait_for() {  # <segundos> <descripción> <función> [args…]
  local timeout=$1 desc=$2; shift 2
  local end=$((SECONDS + timeout))
  while (( SECONDS < end )); do "$@" && { pass "$desc"; return 0; }; sleep 1; done
  bad "$desc (no ocurrió en ${timeout}s)"; return 1
}

# alarm_state <dispositivo> <variable> <regla> <active|cleared> <desde>  -> nº de filas
alarm_n() { sql "select count(*) from alarms where device='$1' and variable='$2' and rule='$3' and state='$4' and opened_ts >= '$5'"; }
is_active()  { [ "$(alarm_n "$1" "$2" "$3" active "$4")" -ge 1 ] 2>/dev/null; }
is_cleared() { [ "$(alarm_n "$1" "$2" "$3" cleared "$4")" -ge 1 ] 2>/dev/null && [ "$(alarm_n "$1" "$2" "$3" active "$4")" = 0 ]; }
n_active_stale() { sql "select count(distinct variable) from alarms where device='$1' and rule='stale' and state='active' and opened_ts >= '$2'"; }
five_stale()     { [ "$(n_active_stale "$1" "$2")" = "$3" ] 2>/dev/null; }
no_active_for()  { [ "$(sql "select count(*) from alarms where device='$1' and state='active'")" = 0 ] 2>/dev/null; }
no_active_any()  { [ "$(sql "select count(*) from alarms where state='active'")" = 0 ] 2>/dev/null; }
gw_healthy()     { [ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q gateway)" 2>/dev/null)" = healthy ]; }
cid()            { docker compose ps -q "$1"; }

modbus_mode() {  # <auto 0|1> <orden_manual 0|1>
  docker compose exec -T modbus-plc python - "$1" "$2" <<'PY' >/dev/null
import sys
from pymodbus.client import ModbusTcpClient
c = ModbusTcpClient("127.0.0.1", port=502, timeout=3); c.connect()
c.write_coil(0, sys.argv[1] == "1", device_id=1)
c.write_coil(1, sys.argv[2] == "1", device_id=1)
c.close()
PY
}

restore_everything() {
  docker unpause "$(cid mqtt-sensors)" >/dev/null 2>&1 || true
  docker compose start modbus-plc opcua-station mosquitto mqtt-sensors timescaledb >/dev/null 2>&1 || true
  docker compose up -d gateway >/dev/null 2>&1 || true   # sin MODBUS_UNIT_ID: lo deja con el valor normal (1) aunque el escenario F se interrumpa
  modbus_mode 1 0 2>/dev/null || true
}
trap restore_everything EXIT

SCENARIOS=("$@"); [ ${#SCENARIOS[@]} -eq 0 ] && SCENARIOS=(A B C D E F)
run() { [[ " ${SCENARIOS[*]} " == *" $1 "* ]]; }

step "Estado de partida"
modbus_mode 1 0
wait_for 40 "no hay alarmas activas al empezar" no_active_any || sql "select device, variable, rule, opened_ts from alarms where state='active'" | sed 's/^/        activa: /'
gw_healthy && pass "gateway healthy" || bad "gateway no healthy"

# ---------------------------------------------------------------------------------------------------------------
if run A; then
step "A. Nivel alto forzado (PLC Modbus en manual con la bomba parada; el depósito se llena)"
t0=$(now)
modbus_mode 0 0
wait_for 330 "alarma level_high ABIERTA en modbus-plc" is_active modbus-plc level level_high "$t0"
row=$(sql "select severity, round(opened_value::numeric,1), to_char(opened_ts,'HH24:MI:SS') from alarms where device='modbus-plc' and rule='level_high' and opened_ts >= '$t0' order by opened_ts limit 1")
IFS='|' read -r sev ovalue ots <<<"$row"
[ "$sev" = critical ] && pass "severidad critical" || bad "severidad inesperada: '$sev'"
num "${ovalue:-0}" 90 ge && pass "abierta con valor $ovalue % (>= límite 90)" || bad "abierta con valor $ovalue (< 90)"
info "abierta a las $ots"

t_restore=$(now)
modbus_mode 1 0   # vuelve a automático: como el nivel > consigna, la bomba arranca y el depósito se vacía
wait_for 120 "alarma level_high CERRADA tras vaciarse" is_cleared modbus-plc level level_high "$t0"

row=$(sql "select round(cleared_value::numeric,1), to_char(cleared_ts,'HH24:MI:SS'), (cleared_ts > opened_ts)::text from alarms where device='modbus-plc' and rule='level_high' and opened_ts >= '$t0' order by opened_ts limit 1")
IFS='|' read -r cvalue cts ordered <<<"$row"
num "${cvalue:-100}" 85 le && pass "cerrada con valor $cvalue % (<= 90 - histéresis 5 = 85)" || bad "cerrada con valor $cvalue (> 85)"
[ "$ordered" = true ] && pass "cleared_ts posterior a opened_ts ($ots -> $cts)" || bad "cleared_ts no es posterior a opened_ts"
n=$(sql "select count(*) from alarms where device='modbus-plc' and rule='level_high' and opened_ts >= '$t0'")
[ "$n" = 1 ] && pass "una sola alarma en todo el episodio (sin parpadeo)" || bad "$n alarmas level_high en el episodio (esperaba 1)"
inband=$(sql "select count(*) from measurements where device='modbus-plc' and variable='level' and quality='good' and value > 85 and value < 90 and ts > (select opened_ts from alarms where device='modbus-plc' and rule='level_high' and opened_ts >= '$t0' order by opened_ts limit 1) and ts < (select cleared_ts from alarms where device='modbus-plc' and rule='level_high' and opened_ts >= '$t0' order by opened_ts limit 1)")
[ "${inband:-0}" -ge 1 ] && pass "la alarma siguió activa con el nivel dentro de la banda de histéresis ($inband muestras entre 85 y 90)" || bad "no hay muestras en la banda de histéresis mientras estaba activa"
other=$(sql "select count(*) from alarms where device <> 'modbus-plc' and opened_ts >= '$t0'")
[ "$other" = 0 ] && pass "los otros dispositivos no generaron alarmas" || bad "$other alarmas inesperadas en otros dispositivos"

am1=$(sql "select count(*) from process_events where device='modbus-plc' and variable='auto_mode' and old_value=1 and new_value=0 and ts >= '$t0'")
am2=$(sql "select count(*) from process_events where device='modbus-plc' and variable='auto_mode' and old_value=0 and new_value=1 and ts >= '$t0'")
[ "${am1:-0}" -ge 1 ] && [ "${am2:-0}" -ge 1 ] && pass "eventos de proceso: auto_mode 1->0 y 0->1 registrados" || bad "faltan eventos de auto_mode ($am1 / $am2)"
pm=$(sql "select count(*) from process_events where device='modbus-plc' and variable='pump_running' and old_value=0 and new_value=1 and ts >= '$t_restore'")
[ "${pm:-0}" -ge 1 ] && pass "evento de proceso: la bomba pasó de parada a en marcha al volver a automático" || bad "no se registró el arranque de la bomba"
fi

# ---------------------------------------------------------------------------------------------------------------
if run B; then
step "B. Pérdida de comunicación: se para el servidor OPC UA"
t0=$(now)
docker compose stop -t 5 opcua-station >/dev/null 2>&1
wait_for 40 "alarma comm_loss ABIERTA en opcua-station" is_active opcua-station '*' comm_loss "$t0"
down_ts=$(sql "select ts from source_events where device='opcua-station' and state='down' and ts >= '$t0' order by ts limit 1")
delay=$(sql "select round(extract(epoch from (a.opened_ts - '$down_ts'::timestamptz))::numeric,1) from alarms a where a.device='opcua-station' and a.rule='comm_loss' and a.opened_ts >= '$t0' order by a.opened_ts limit 1")
num "${delay:-0}" 4.9 ge && num "${delay:-99}" 12 le && pass "la alarma se abrió ${delay} s después de la caída (retardo configurado: 5 s)" || bad "retardo fuera de lo esperado: '${delay}' s"
[ "$(sql "select severity from alarms where device='opcua-station' and rule='comm_loss' and opened_ts >= '$t0' limit 1")" = critical ] && pass "severidad critical" || bad "severidad inesperada"
sleep 12
[ "$(sql "select count(*) from alarms where device='opcua-station' and rule='stale'")" = 0 ] && pass "OPC UA no genera alarmas 'sin datos' (solo avisa de cambios; lo cubre comm_loss)" || bad "alarma stale inesperada en OPC UA"

docker compose start opcua-station >/dev/null 2>&1
wait_for 60 "alarma comm_loss CERRADA al volver el servidor" is_cleared opcua-station '*' comm_loss "$t0"
n=$(sql "select count(*) from alarms where device='opcua-station' and rule='comm_loss' and opened_ts >= '$t0'")
[ "$n" = 1 ] && pass "una sola alarma comm_loss en el episodio" || bad "$n alarmas comm_loss (esperaba 1)"
other=$(sql "select count(*) from alarms where device <> 'opcua-station' and opened_ts >= '$t0'")
[ "$other" = 0 ] && pass "los otros dispositivos no generaron alarmas" || bad "$other alarmas inesperadas en otros dispositivos"
fi

# ---------------------------------------------------------------------------------------------------------------
if run C; then
step "C. Persistencia: la alarma sobrevive a un reinicio del gateway"
t0=$(now)
docker compose stop -t 5 opcua-station >/dev/null 2>&1
wait_for 40 "alarma comm_loss ABIERTA en opcua-station" is_active opcua-station '*' comm_loss "$t0"
docker compose stop -t 10 gateway >/dev/null 2>&1
docker compose start opcua-station >/dev/null 2>&1       # el dispositivo vuelve MIENTRAS el gateway está parado
sleep 15
[ "$(alarm_n opcua-station '*' comm_loss active "$t0")" = 1 ] && pass "con el gateway parado la alarma sigue activa en la base de datos" || bad "la alarma no consta como activa con el gateway parado"
docker compose start gateway >/dev/null 2>&1
wait_for 60 "gateway healthy tras reiniciar" gw_healthy
wait_for 40 "la alarma restaurada se CIERRA sola (el dispositivo ya estaba conectado)" is_cleared opcua-station '*' comm_loss "$t0"
n=$(sql "select count(*) from alarms where device='opcua-station' and rule='comm_loss' and opened_ts >= '$t0'")
[ "$n" = 1 ] && pass "sin alarmas duplicadas tras el reinicio (1 fila)" || bad "$n filas comm_loss (esperaba 1)"
fi

# ---------------------------------------------------------------------------------------------------------------
if run D; then
step "D1. Sensor colgado, recuperación rápida (docker pause 12 s: la conexión MQTT sigue abierta)"
t0=$(now)
docker pause "$(cid mqtt-sensors)" >/dev/null
wait_for 14 "5 alarmas 'sin dato válido' (stale) abiertas en mqtt-sensors" five_stale mqtt-sensors "$t0" 5
docker unpause "$(cid mqtt-sensors)" >/dev/null
wait_for 20 "las 5 alarmas stale se CIERRAN al volver los datos" five_stale mqtt-sensors "$t0" 0
n=$(sql "select count(*) from alarms where device='mqtt-sensors' and rule='stale' and state='cleared' and opened_ts >= '$t0' and cleared_ts > opened_ts")
[ "$n" = 5 ] && pass "5 alarmas stale cerradas con cleared_ts > opened_ts" || bad "$n alarmas stale cerradas correctamente (esperaba 5)"
d=$(sql "select count(*) from source_events where device='mqtt-sensors' and state='down' and ts >= '$t0'")
[ "$d" = 0 ] && pass "el dispositivo nunca se declaró caído (no hubo comm_loss: era un sensor colgado, no una desconexión)" || bad "se declaró caído $d veces"

step "D2. Sensor colgado mucho tiempo: el broker lo da por muerto (Last Will) y manda comm_loss"
no_active_for mqtt-sensors || sleep 5
t0=$(now)
docker pause "$(cid mqtt-sensors)" >/dev/null
wait_for 20 "alarmas stale abiertas primero" five_stale mqtt-sensors "$t0" 5
wait_for 60 "alarma comm_loss ABIERTA (el broker publicó el Last Will por keep-alive vencido)" is_active mqtt-sensors '*' comm_loss "$t0"
sup=$(sql "select count(*) from alarms where device='mqtt-sensors' and rule='stale' and state='cleared' and detail like '%superada por pérdida de comunicación%' and opened_ts >= '$t0'")
[ "$sup" = 5 ] && pass "las 5 alarmas stale se cerraron como 'superadas por pérdida de comunicación' (sin duplicar avisos)" || bad "$sup stale superadas (esperaba 5)"
docker unpause "$(cid mqtt-sensors)" >/dev/null
wait_for 90 "comm_loss CERRADA al reconectar los sensores" is_cleared mqtt-sensors '*' comm_loss "$t0"
fi

# ---------------------------------------------------------------------------------------------------------------
if run E; then
step "E. Nivel bajo forzado (PLC en manual con la bomba en marcha; el depósito se vacía)"
no_active_any || sleep 5
t0=$(now)
modbus_mode 0 1
wait_for 150 "alarma level_low ABIERTA en modbus-plc" is_active modbus-plc level level_low "$t0"
row=$(sql "select severity, round(opened_value::numeric,1), to_char(opened_ts,'HH24:MI:SS') from alarms where device='modbus-plc' and rule='level_low' and opened_ts >= '$t0' order by opened_ts limit 1")
IFS='|' read -r sev ovalue ots <<<"$row"
[ "$sev" = warning ] && pass "severidad warning" || bad "severidad inesperada: '$sev'"
num "${ovalue:-100}" 15 le && pass "abierta con valor $ovalue % (<= límite 15)" || bad "abierta con valor $ovalue (> 15)"
info "abierta a las $ots"
modbus_mode 1 0
wait_for 240 "alarma level_low CERRADA al recuperarse el nivel" is_cleared modbus-plc level level_low "$t0"
cvalue=$(sql "select round(cleared_value::numeric,1) from alarms where device='modbus-plc' and rule='level_low' and opened_ts >= '$t0' order by opened_ts limit 1")
num "${cvalue:-0}" 20 ge && pass "cerrada con valor $cvalue % (>= 15 + histéresis 5 = 20)" || bad "cerrada con valor $cvalue (< 20)"
n=$(sql "select count(*) from alarms where device='modbus-plc' and rule='level_low' and opened_ts >= '$t0'")
[ "$n" = 1 ] && pass "una sola alarma en todo el episodio" || bad "$n alarmas level_low (esperaba 1)"
hi=$(sql "select count(*) from alarms where rule='level_high' and opened_ts >= '$t0'")
[ "$hi" = 0 ] && pass "no se abrió level_high (el nivel solo bajó)" || bad "$hi alarmas level_high inesperadas"
fi

# ---------------------------------------------------------------------------------------------------------------
if run F; then
step "F. Unit id Modbus mal configurado en el gateway: el PLC responde con excepción (dispositivo 'up', sin dato válido)"
no_active_any || sleep 5
t0=$(now)
MODBUS_UNIT_ID=2 docker compose up -d gateway >/dev/null 2>&1
wait_for 60 "gateway healthy con unit id 2" gw_healthy
wait_for 40 "7 alarmas 'sin dato válido' (stale) abiertas en modbus-plc" five_stale modbus-plc "$t0" 7
d=$(sql "select count(*) from source_events where device='modbus-plc' and state='down' and ts >= '$t0'")
[ "$d" = 0 ] && pass "el dispositivo nunca se declaró caído: respondía (con excepción), no había desconexión" || bad "se declaró caído $d veces"
c=$(sql "select count(*) from alarms where device='modbus-plc' and rule='comm_loss' and opened_ts >= '$t0'")
[ "$c" = 0 ] && pass "sin alarma comm_loss: es un fallo distinto a perder la comunicación" || bad "$c alarmas comm_loss inesperadas"
bq=$(sql "select count(*) from measurements where device='modbus-plc' and quality='bad' and value is null and ts >= '$t0'")
[ "${bq:-0}" -ge 7 ] && pass "las muestras quedaron como calidad bad y sin valor ($bq)" || bad "muestras bad insuficientes ($bq)"
codes=$(sql "select string_agg(distinct raw->>'exception', ',') from raw_log where device='modbus-plc' and ts >= '$t0' and raw ? 'exception'")
[ "$codes" = 11 ] && pass "raw_log guarda la causa: excepción Modbus 11 (0x0B, dispositivo de destino no responde)" || bad "evidencia de excepción inesperada: '$codes'"
ok_other=$(sql "select count(*) from measurements where device <> 'modbus-plc' and quality='good' and ts > now() - interval '10 seconds'")
[ "${ok_other:-0}" -gt 0 ] && pass "los otros dispositivos siguieron con datos buenos" || bad "los otros dispositivos no tienen datos buenos"

docker compose up -d gateway >/dev/null 2>&1           # sin la variable: vuelve a unit id 1
wait_for 60 "gateway healthy con unit id 1" gw_healthy
wait_for 40 "las alarmas stale de Modbus se CIERRAN al volver los datos válidos" five_stale modbus-plc "$t0" 0
n=$(sql "select count(*) from alarms where device='modbus-plc' and rule='stale' and state='cleared' and opened_ts >= '$t0' and cleared_ts > opened_ts")
[ "$n" -ge 7 ] 2>/dev/null && pass "$n alarmas stale cerradas con cleared_ts > opened_ts" || bad "$n alarmas stale cerradas correctamente (esperaba >= 7)"
fi

# ---------------------------------------------------------------------------------------------------------------
step "Cierre: todo queda cerrado"
wait_for 60 "no queda ninguna alarma activa" no_active_any || sql "select device, variable, rule, opened_ts from alarms where state='active'" | sed 's/^/        activa: /'
gw_healthy && pass "gateway healthy" || bad "gateway no healthy"

step "Resumen: alarmas del ensayo"
sql "select to_char(opened_ts,'HH24:MI:SS')||' -> '||coalesce(to_char(cleared_ts,'HH24:MI:SS'),'(activa)')||'  '||severity||'  '||device||' '||variable||' '||rule||'  abierta='||coalesce(round(opened_value::numeric,1)::text,'-')||' cerrada='||coalesce(round(cleared_value::numeric,1)::text,'-') from alarms order by opened_ts" | sed 's/^/  /' | tail -30
echo
[ "$fail" = 0 ] && echo "Fase 3 (alarmas): todo OK" || { echo "Fase 3 (alarmas): hay fallos"; exit 1; }
