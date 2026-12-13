"""Healthcheck del contenedor: el bucle de eventos del gateway late (el fichero se renueva cada 5 s).

Un dispositivo caído NO hace "unhealthy" al gateway: justo ese es su trabajo (registrar la caída).
"""

from __future__ import annotations

import os
import sys
import time

MAX_AGE_S = 20.0


def main() -> int:
    path = os.getenv("HEALTH_FILE", "/tmp/gateway.alive")
    try:
        age = time.time() - float(open(path, encoding="utf-8").read())
    except (OSError, ValueError) as exc:
        print(f"sin latido: {exc}", file=sys.stderr)
        return 1
    if age > MAX_AGE_S:
        print(f"latido antiguo: {age:.0f} s", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
