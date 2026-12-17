"""Punto de entrada para el ejecutable autocontenido (PyInstaller).

Se usa solo al empaquetar: ``scripts/build_exe.py`` construye con este script un
binario que se comporta igual que el comando ``mctracker`` (``--help``, ``scan``,
``find``, ``serve``...). En modo congelado (``sys.frozen``) se fuerza
``prog_name="mctracker"`` para que la ayuda diga siempre ``mctracker`` y no el
nombre del archivo (``Mctracker0.5.0Windows.exe``).
"""

from __future__ import annotations

import sys

from mctracker.cli import app


def main() -> None:
    prog_name = "mctracker" if getattr(sys, "frozen", False) else None
    app(prog_name=prog_name)


if __name__ == "__main__":
    main()
