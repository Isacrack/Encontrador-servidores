#!/usr/bin/env python3
"""Ejecuta un comando en CI y publica su salida como anotación si falla.

Los logs de los runners no siempre son accesibles desde fuera, pero las
anotaciones (``::error ...``) sí se pueden consultar con la API. Este ayudante
ejecuta el comando, muestra la salida en directo y, si el código de salida no
es 0, publica las últimas líneas como anotación de error.

Uso::

    python scripts/ci_run.py "Construir el ejecutable" -- python scripts/build_exe.py --label Windows
"""

from __future__ import annotations

import argparse
import subprocess
import sys

MAX_ANNOTATION_CHARS = 6000


def _escape(data: str) -> str:
    """Escapa el mensaje para el formato de comandos de GitHub Actions."""
    return data.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("title", help="Título de la anotación si el comando falla.")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Comando a ejecutar (después de --).")
    args = parser.parse_args(argv)

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("falta el comando a ejecutar (usa: ci_run.py TÍTULO -- comando ...)")

    print("$", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    tail: list[str] = []
    for line in (proc.stdout + proc.stderr).splitlines():
        print(line, flush=True)
        tail.append(line)
        if sum(len(item) for item in tail) > MAX_ANNOTATION_CHARS:
            tail.pop(0)

    if proc.returncode != 0:
        message = "\n".join(tail)[-MAX_ANNOTATION_CHARS:] or f"(sin salida; código {proc.returncode})"
        print(f"::error title={_escape(args.title)}::{_escape(message)}", flush=True)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
