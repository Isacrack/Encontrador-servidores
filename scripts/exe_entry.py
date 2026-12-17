"""Punto de entrada para el ejecutable autocontenido (PyInstaller).

Se usa solo al empaquetar: ``scripts/build_exe.py`` construye con este script un
binario que se comporta igual que el comando ``mctracker`` (``--help``, ``scan``,
``find``, ``serve``...). En modo congelado (``sys.frozen``) se fuerza
``prog_name="mctracker"`` para que la ayuda diga siempre ``mctracker`` y no el
nombre del archivo (``Mctracker-0.6.0-Windows.exe``).

Si se abre **sin argumentos** (doble clic en Windows o en Finder en macOS) se
muestra el **menú interactivo** dentro del propio ejecutable, para no tener que
escribir comandos en la consola: se elige una opción con un número y se pulsa
Enter. Al terminar se espera a que el usuario pulse Enter antes de cerrar la
ventana (solo en Windows, donde la consola desaparece al salir el proceso).
"""

from __future__ import annotations

import os
import sys

from mctracker.cli import app


def _force_utf8() -> None:
    """Fuerza UTF-8 en la consola del ejecutable (Windows suele usar cp1252/cp850).

    Evita que los acentos y las barras del menú salgan como � en el cmd/PowerShell.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.SetConsoleOutputCP(65001)
            kernel32.SetConsoleCP(65001)
        except Exception:  # noqa: BLE001 - si no hay consola (redirección) no pasa nada
            pass


def _pause(message: str) -> None:
    """Espera a que el usuario pulse Enter (evita que la consola se cierre sola)."""
    try:
        input(message)
    except (EOFError, KeyboardInterrupt):
        pass


def _run_menu() -> int:
    """Abre el menú interactivo con la configuración por defecto/entorno."""
    from mctracker.config import resolve_settings
    from mctracker.menu import run_menu

    try:
        return run_menu(resolve_settings())
    except KeyboardInterrupt:
        print("\nCancelado.")
        return 130
    except Exception as exc:  # noqa: BLE001 - el menú nunca debe cerrarse con un traceback
        print(f"Error inesperado: {exc}")
        return 1


def main() -> None:
    _force_utf8()
    frozen = getattr(sys, "frozen", False)
    if frozen and not sys.argv[1:]:
        code = _run_menu()
        if os.name == "nt":
            _pause("\nPulsa Enter para cerrar esta ventana…")
        raise SystemExit(code)
    app(prog_name="mctracker" if frozen else None)


if __name__ == "__main__":
    main()
