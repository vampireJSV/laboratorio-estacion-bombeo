#!/usr/bin/env bash
# Muestra una captura ya hecha con tshark (en contenedor).
#
# Uso: labs/fase1/decode.sh <proto> [filtro de visualización] [-V]
#   labs/fase1/decode.sh modbus "mbtcp"            # resumen de los paquetes Modbus
#   labs/fase1/decode.sh modbus "frame.number==8" -V   # detalle de campos de un paquete
set -euo pipefail
cd "$(dirname "$0")/../.."
proto=${1:?uso: decode.sh <proto> [filtro] [-V]}
filtro=${2:-}
extra=${3:-}
args=(-r -)
[ -n "$filtro" ] && args+=(-Y "$filtro")
[ -n "$extra" ] && args+=("$extra")
docker run --rm -i nicolaka/netshoot:latest tshark "${args[@]}" <"docs/capturas/$proto.pcapng"
