#!/usr/bin/env bash
# Captura el tráfico de un ejercicio de la fase 1 con tshark (sin instalar nada en el host).
#
# Uso: labs/fase1/capture.sh modbus|opcua|mqtt
#
# Cómo funciona: tshark corre en un contenedor que comparte el espacio de red del servidor
# (`--net container:`), y el cliente del ejercicio corre en OTRO contenedor de la red de Compose,
# de modo que el tráfico pasa por la red real y no por loopback.
#
# Genera en docs/capturas/:  <proto>.pcapng  <proto>-ejercicio.txt  <proto>-resumen.txt
set -euo pipefail
cd "$(dirname "$0")/../.."

proto=${1:?uso: capture.sh modbus|opcua|mqtt}
TSHARK_IMG=nicolaka/netshoot:latest
out=docs/capturas
mkdir -p "$out"

case "$proto" in
  modbus) server=modbus-plc;     port=502;  dissect=();                        client=modbus-plc
          script=modbus_walkthrough.py; cargs=(--host modbus-plc --port 502) ;;
  opcua)  server=opcua-station;  port=4840; dissect=();                        client=opcua-station
          script=opcua_walkthrough.py;  cargs=(--url opc.tcp://opcua-station:4840/lab/pumping-station) ;;
  mqtt)   server=mosquitto;      port=1883; dissect=();                        client=mqtt-sensors
          script=mqtt_walkthrough.py;   cargs=(--host mosquitto) ;;
  *) echo "protocolo desconocido: $proto" >&2; exit 2 ;;
esac

docker compose up -d >/dev/null
cid=$(docker compose ps -q "$server")
name="lab-capture-$proto"
docker rm -f "$name" >/dev/null 2>&1 || true

# Captura a stdout y redirige en el host: el fichero queda a nombre del usuario, no de root.
docker run --rm --name "$name" --cap-add NET_RAW --cap-add NET_ADMIN --net "container:$cid" \
  "$TSHARK_IMG" tshark -q -i eth0 -f "tcp port $port" -w - >"$out/$proto.pcapng" 2>"$out/$proto.err" &
cap_pid=$!

for _ in $(seq 1 20); do grep -q "Capturing on" "$out/$proto.err" 2>/dev/null && break; sleep 0.5; done
grep -q "Capturing on" "$out/$proto.err" || { echo "tshark no arrancó:"; cat "$out/$proto.err"; exit 1; }

echo ">> ejecutando el ejercicio de $proto"
docker compose run --rm --no-deps -T -v "$PWD/labs/fase1:/labs:ro" -e PYTHONPATH=/app \
  --entrypoint python "$client" "/labs/$script" "${cargs[@]}" | tee "$out/$proto-ejercicio.txt"

sleep 1
docker kill -s INT "$name" >/dev/null
wait "$cap_pid" || true
rm -f "$out/$proto.err"

docker run --rm -i "$TSHARK_IMG" tshark "${dissect[@]}" -r - <"$out/$proto.pcapng" >"$out/$proto-resumen.txt"
echo ">> $(wc -l <"$out/$proto-resumen.txt") paquetes en $out/$proto.pcapng"
