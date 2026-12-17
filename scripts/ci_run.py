#!/usr/bin/env python3
"""Ejecuta un comando en CI y publica su salida como anotación si falla.

Los logs de los runners no siempre son accesibles desde fuera, pero las
anotaciones (``::error ...``) sí se pueden consultar con la API. Este ayudante
ejecuta el comando, muestra la salida en directo y, si el código de salida no
es 0, publica el final de la salida como anotación de error (en trozos, porque
GitHub corta cada anotación a ~4 KB).

Uso::

    python scripts/ci_run.py "Construir el ejecutable" -- python scripts/build_exe.py --label Windows
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

#: Tamaño máximo del texto que va en cada anotación (GitHub corta sobre 4 KB).
ANNOTATION_CHUNK = 3600
#: Cuánto final de la salida se publica como anotación.
ANNOTATION_MAX_CHARS = 12000


def _reconfigure_stdio() -> None:
    """Evita UnicodeEncodeError en consolas de Windows con codificación antigua."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover
                pass


def _escape(data: str) -> str:
    """Escapa el mensaje para el formato de comandos de GitHub Actions."""
    return data.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _emit_error(title: str, text: str) -> None:
    """Publica el texto como una o varias anotaciones de error."""
    data = text[-ANNOTATION_MAX_CHARS:] or "(sin salida)"
    chunks = [data[i : i + ANNOTATION_CHUNK] for i in range(0, len(data), ANNOTATION_CHUNK)] or [data]
    for index, chunk in enumerate(chunks, start=1):
        suffix = f" ({index}/{len(chunks)})" if len(chunks) > 1 else ""
        print(f"::error title={_escape(title + suffix)}::{_escape(chunk)}", flush=True)


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdio()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("title", help="Título de la anotación si el comando falla.")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Comando a ejecutar (después de --).")
    args = parser.parse_args(argv)

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        parser.error("falta el comando a ejecutar (usa: ci_run.py TÍTULO -- comando ...)")

    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    print("$", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", env=env)
    output = (proc.stdout or "") + (proc.stderr or "")
    print(output, flush=True)

    if proc.returncode != 0:
        _emit_error(args.title, output.strip() or f"(sin salida; código {proc.returncode})")
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
