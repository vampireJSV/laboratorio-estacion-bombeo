#!/usr/bin/env python3
"""Mide CPU y memoria de los contenedores del laboratorio, y el ritmo de muestras, con método declarado.

Método: `docker stats --no-stream` sobre los 6 contenedores del proyecto, N muestras separadas ~INTERVALO s.
En la MISMA ventana lee /api/stats del gateway (muestras escritas, variables, clientes web) para dar el ritmo real.
Dos escenarios: A) tal como está el sistema; B) con 3 clientes SSE adicionales (curl) abiertos en /api/stream.

CPU% es el de Docker: 100 % = un núcleo completo (puede pasar de 100 en multinúcleo). Memoria = uso del contenedor
(incluye caché de página en TimescaleDB). Relojes, CPU y carga son los de esta máquina: no es extrapolable a otra.

Uso: python3 scripts/measure_resources.py [muestras=20] [intervalo_s=3]
"""
import json, re, statistics, subprocess, sys, time, urllib.request

N = int(sys.argv[1]) if len(sys.argv) > 1 else 20
INTERVALO = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
WEB = "http://127.0.0.1:8080"


def sh(*a):
    return subprocess.run(a, capture_output=True, text=True, check=True).stdout


def stats_api():
    with urllib.request.urlopen(WEB + "/api/stats", timeout=5) as r:
        return json.load(r)


def mib(txt):
    m = re.match(r"([\d.]+)\s*([KMG]i?B)", txt)
    v, u = float(m.group(1)), m.group(2)
    return v * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "KB": 1 / 1024, "MB": 1, "GB": 1024}[u]


def medir(etiqueta):
    ids = sh("docker", "compose", "ps", "-q").split()
    cpu, mem = {}, {}
    a0 = stats_api()
    t0 = time.time()
    for i in range(N):
        out = sh("docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}", *ids)
        for line in out.strip().splitlines():
            name, c, m = line.split("|")
            name = name.replace("industrial-lab-", "").rsplit("-", 1)[0]
            cpu.setdefault(name, []).append(float(c.strip("%")))
            mem.setdefault(name, []).append(mib(m.split("/")[0].strip()))
        if i < N - 1:
            time.sleep(INTERVALO)
    t1 = time.time()
    a1 = stats_api()
    dt = t1 - t0
    escritas = a1["store"]["written"] - a0["store"]["written"]
    print(f"\n== {etiqueta} ==  ventana {dt:.0f} s, {N} muestras, clientes web: {a0['web_clients']} -> {a1['web_clients']}")
    print(f"   muestras escritas en la ventana: {escritas} = {escritas / dt:.1f}/s (descartadas: {a1['buffer']['dropped']})")
    print(f"   {'servicio':<14}{'CPU media %':>12}{'CPU máx %':>11}{'Mem media MiB':>15}{'Mem máx MiB':>13}")
    total_c = total_m = 0
    for name in sorted(cpu):
        print(f"   {name:<14}{statistics.mean(cpu[name]):>12.2f}{max(cpu[name]):>11.2f}{statistics.mean(mem[name]):>15.1f}{max(mem[name]):>13.1f}")
        total_c += statistics.mean(cpu[name]); total_m += statistics.mean(mem[name])
    print(f"   {'TOTAL':<14}{total_c:>12.2f}{'':>11}{total_m:>15.1f}")


print(f"Host: {sh('nproc').strip()} núcleos, {sh('bash', '-c', 'free -m | awk \'/Mem/{print $2}\'').strip()} MiB de RAM; otros contenedores ajenos al proyecto pueden estar en marcha.")
st = stats_api()
print(f"Variables con dato: {len(json.load(urllib.request.urlopen(WEB + '/api/state'))['samples'])}; "
      f"gateway en marcha desde hace {st['uptime_s']:.0f} s")
medir("A) sistema tal como está")
clientes = [subprocess.Popen(["curl", "-s", "-N", WEB + "/api/stream"], stdout=subprocess.DEVNULL) for _ in range(3)]
try:
    time.sleep(2)
    medir("B) con 3 clientes SSE adicionales")
finally:
    for c in clientes:
        c.terminate()
