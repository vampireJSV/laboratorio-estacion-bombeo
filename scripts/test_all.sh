#!/usr/bin/env bash
# Ejecutor único de pruebas: lanza las pruebas unitarias, de integración y de fallo, y resume el resultado.
#
# Uso:  scripts/test_all.sh [--quick | --full] [--up] [--list]
#   --quick  (por defecto, ~3 min) unitarias + smoke + interfaz en navegador + raw contra el cable, con sus controles negativos
#   --full   (~14 min)             lo anterior + latencia + resiliencia (fase 2) + alarmas (fase 3, escenarios A-F)
#   --up     arranca el sistema antes (docker compose up -d --build) y espera a que esté sano
#   --list   solo muestra las etapas
#
# Salida: tabla resumen, código 0 si todas pasan (las omitidas por falta de herramientas no cuentan como fallo), 1 si alguna falla.
# El detalle de cada etapa queda en .test-logs/<n>-<nombre>.log (se ignora en git).
set -uo pipefail
cd "$(dirname "$0")/.."

mode=quick; up=0; list=0
for a in "$@"; do
  case "$a" in
    --quick) mode=quick ;; --full) mode=full ;; --up) up=1 ;; --list) list=1 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "opción desconocida: $a (usa --help)" >&2; exit 2 ;;
  esac
done

# nombre | tipo (quick/full) | comando
STAGES=(
  "Unitarias: simuladores|quick|(cd simulators && python3 -I -m unittest discover -s tests -t .)"
  "Unitarias: gateway|quick|(cd gateway && python3 -I -m unittest discover -s tests -t .)"
  "Smoke: salud, un dato por protocolo, BD y web|quick|scripts/smoke.sh"
  "Interfaz en navegador (JavaScript)|quick|node scripts/ui_check.mjs"
  "Interfaz: control negativo|quick|node scripts/ui_check.mjs --selftest"
  "Raw del gateway contra el cable (TShark)|quick|python3 scripts/audit_wire.py 10"
  "Raw contra el cable: control negativo|quick|python3 scripts/audit_wire.py 6 --selftest"
  "Latencia simulador -> interfaz|full|python3 scripts/fase4_latency.py 15"
  "Resiliencia: caídas de fuentes, broker y BD|full|scripts/fase2_resilience.sh"
  "Alarmas: inyección de fallos (A-F)|full|scripts/fase3_alarms.sh"
)

selected=()
for s in "${STAGES[@]}"; do
  kind=$(cut -d'|' -f2 <<<"$s")
  if [ "$mode" = full ] || [ "$kind" = quick ]; then selected+=("$s"); fi
done

if [ "$list" = 1 ]; then
  printf 'Modo %s: %d etapas\n' "$mode" "${#selected[@]}"
  for s in "${selected[@]}"; do printf '  - %s\n' "$(cut -d'|' -f1 <<<"$s")"; done
  exit 0
fi

if [ "$up" = 1 ]; then
  echo "Arrancando el sistema…"
  docker compose up -d --build >/dev/null 2>&1 || { echo "docker compose up falló" >&2; exit 1; }
  for _ in $(seq 1 60); do
    n=$(docker compose ps --format '{{.Health}}' 2>/dev/null | grep -c '^healthy$')
    [ "$n" = 6 ] && break; sleep 2
  done
fi
if [ "$(docker compose ps --format '{{.Health}}' 2>/dev/null | grep -c '^healthy$')" != 6 ]; then
  echo "El sistema no está en marcha y sano (6 servicios). Ejecuta: docker compose up -d --build   (o usa --up)" >&2
  exit 1
fi

logdir=.test-logs; rm -rf "$logdir"; mkdir -p "$logdir"
names=(); results=(); times=(); notes=(); fail=0; i=0
printf 'Modo %s: %d etapas\n' "$mode" "${#selected[@]}"
for s in "${selected[@]}"; do
  i=$((i + 1)); name=$(cut -d'|' -f1 <<<"$s"); cmd=$(cut -d'|' -f3- <<<"$s")
  log="$logdir/$(printf '%02d' "$i")-$(tr -c 'A-Za-z0-9\n' '-' <<<"$name" | cut -c1-40).log"
  printf '\n[%d/%d] %s\n' "$i" "${#selected[@]}" "$name"
  start=$SECONDS
  bash -c "$cmd" >"$log" 2>&1; rc=$?
  dur=$((SECONDS - start))
  note=$(sed 's/\x1b\[[0-9;]*m//g' "$log" | grep -av '^$' | tail -1 | cut -c1-70)
  case "$name" in Unitarias*) note=$(grep -aE "^Ran [0-9]+ tests" "$log" | tail -1) ;; esac
  case "$rc" in
    0)  res=OK;       printf '      \033[32mOK\033[0m (%ds)  %s\n' "$dur" "$note" ;;
    77) res=OMITIDA;  printf '      \033[33mOMITIDA\033[0m (%s)\n' "$(grep -a OMITIDO "$log" | head -1)" ;;
    *)  res=FALLO; fail=1; printf '      \033[31mFALLO\033[0m (código %s, %ds): ver %s\n' "$rc" "$dur" "$log"
        sed 's/\x1b\[[0-9;]*m//g' "$log" | grep -aE "FALLO|FAIL|Error|✗" | head -8 | sed 's/^/        /' ;;
  esac
  names+=("$name"); results+=("$res"); times+=("$dur"); notes+=("$note")
done

echo; echo "================ RESUMEN ($mode) ================"
{
  printf '%-48s %-8s %6s  %s\n' "Etapa" "Estado" "Tiempo" "Detalle"
  for k in "${!names[@]}"; do printf '%-48s %-8s %5ss  %s\n' "${names[$k]}" "${results[$k]}" "${times[$k]}" "${notes[$k]}"; done
} | tee "$logdir/resumen.txt"
total=0; for t in "${times[@]}"; do total=$((total + t)); done
ok=$(printf '%s\n' "${results[@]}" | grep -c '^OK$'); ko=$(printf '%s\n' "${results[@]}" | grep -c '^FALLO$'); sk=$(printf '%s\n' "${results[@]}" | grep -c '^OMITIDA$')
echo; printf '%d correctas, %d fallidas, %d omitidas en %ds\n' "$ok" "$ko" "$sk" "$total" | tee -a "$logdir/resumen.txt"
[ "$fail" = 0 ] && echo "RESULTADO: todo OK" || echo "RESULTADO: HAY FALLOS (detalle en $logdir/)"
exit "$fail"
