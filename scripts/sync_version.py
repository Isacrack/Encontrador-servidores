#!/usr/bin/env python3
"""Mantiene la versión sincronizada en el paquete, pyproject.toml y el README.

La **fuente de verdad** es ``__version__`` en ``mctracker/__init__.py``. Este
script la propaga a:

* ``pyproject.toml`` (``version = "X.Y.Z"``)
* ``README.md`` (línea ``**Versión X.Y.Z** · ...``, ``**Novedades en X.Y.Z**``
  y el ejemplo ``mctracker --version   # mctracker X.Y.Z``)

Uso::

    python scripts/sync_version.py                 # sincroniza con la versión actual del paquete
    python scripts/sync_version.py --bump patch    # sube la versión (patch|minor|major) y sincroniza
    python scripts/sync_version.py --set 1.2.3     # fija una versión concreta y sincroniza
    python scripts/sync_version.py --check         # solo comprueba (código de salida 1 si hay desajustes)
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INIT_FILE = ROOT / "mctracker" / "__init__.py"
PYPROJECT_FILE = ROOT / "pyproject.toml"
README_FILE = ROOT / "README.md"

VERSION_RE = re.compile(r"^__version__\s*=\s*[\"']([^\"']+)[\"']", re.MULTILINE)
PYPROJECT_VERSION_RE = re.compile(r"^(version\s*=\s*)([\"'])([^\"']+)\2", re.MULTILINE)
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

README_VERSION_LINE_RE = re.compile(r"(^\*\*Versión\s+)([^*(]+?)(\*\*\s*·)", re.MULTILINE)
README_NEWS_RE = re.compile(r"(^\*\*Novedades en\s+)([^*]+?)(\*\*:)", re.MULTILINE)
README_CLI_EXAMPLE_RE = re.compile(r"(mctracker --version\s+#\s*mctracker\s+)(\S+)")


# --------------------------------------------------------------------------- #
# Lectura / escritura de la versión
# --------------------------------------------------------------------------- #
def read_package_version(init_path: Path = INIT_FILE) -> str:
    match = VERSION_RE.search(init_path.read_text(encoding="utf-8"))
    if not match:
        raise SystemExit(f"No se encontró __version__ en {init_path}")
    return match.group(1)


def write_package_version(version: str, init_path: Path = INIT_FILE) -> None:
    text = init_path.read_text(encoding="utf-8")
    new_text, count = VERSION_RE.subn(f'__version__ = "{version}"', text, count=1)
    if count == 0:
        raise SystemExit(f"No se pudo actualizar __version__ en {init_path}")
    init_path.write_text(new_text, encoding="utf-8")


def bump(version: str, part: str) -> str:
    """Sube la versión semántica indicada (``patch`` | ``minor`` | ``major``)."""
    match = SEMVER_RE.match(version)
    if not match:
        raise SystemExit(f"La versión actual {version!r} no es semántica (X.Y.Z)")
    major, minor, patch = (int(g) for g in match.groups())
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


# --------------------------------------------------------------------------- #
# Sincronización
# --------------------------------------------------------------------------- #
def sync_pyproject(version: str, path: Path = PYPROJECT_FILE) -> bool:
    """Actualiza la versión de pyproject.toml. Devuelve True si hubo cambios."""
    text = path.read_text(encoding="utf-8")
    new_text, count = PYPROJECT_VERSION_RE.subn(lambda m: f"{m.group(1)}{m.group(2)}{version}{m.group(2)}", text, count=1)
    if count == 0:
        raise SystemExit(f"No se encontró 'version = ...' en {path}")
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        return True
    return False


def sync_readme(version: str, path: Path = README_FILE) -> bool:
    """Actualiza las menciones de versión del README. Devuelve True si hubo cambios."""
    text = path.read_text(encoding="utf-8")
    new_text = README_VERSION_LINE_RE.sub(lambda m: f"{m.group(1)}{version}{m.group(3)}", text)
    new_text = README_NEWS_RE.sub(lambda m: f"{m.group(1)}{version}{m.group(3)}", new_text)
    new_text = README_CLI_EXAMPLE_RE.sub(lambda m: f"{m.group(1)}{version}", new_text)
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        return True
    return False


def find_mismatches(version: str) -> list[str]:
    """Lista de archivos cuya versión no coincide con la del paquete."""
    problems: list[str] = []

    py_text = PYPROJECT_FILE.read_text(encoding="utf-8")
    match = PYPROJECT_VERSION_RE.search(py_text)
    py_version = match.group(3) if match else "?"
    if py_version != version:
        problems.append(f"pyproject.toml: {py_version} (esperado {version})")

    readme = README_FILE.read_text(encoding="utf-8")
    for name, regex in (
        ("README.md (línea 'Versión')", README_VERSION_LINE_RE),
        ("README.md ('Novedades en')", README_NEWS_RE),
        ("README.md (ejemplo 'mctracker --version')", README_CLI_EXAMPLE_RE),
    ):
        m = regex.search(readme)
        found = m.group(2).strip() if m else "?"
        if found != version:
            problems.append(f"{name}: {found} (esperado {version})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bump", choices=["patch", "minor", "major"], help="Sube la versión del paquete antes de sincronizar.")
    parser.add_argument("--set", dest="explicit", help="Fija la versión del paquete (X.Y.Z) antes de sincronizar.")
    parser.add_argument("--check", action="store_true", help="Solo comprueba; sale con 1 si hay desajustes.")
    parser.add_argument("--quiet", action="store_true", help="No imprime el resumen.")
    args = parser.parse_args(argv)

    current = read_package_version()

    if args.check:
        problems = find_mismatches(current)
        if problems:
            print(f"Versión del paquete: {current}")
            for problem in problems:
                print(f"  ✗ {problem}")
            print("Ejecuta: python scripts/sync_version.py")
            return 1
        if not args.quiet:
            print(f"Versión sincronizada: {current} (paquete, pyproject.toml y README.md)")
        return 0

    target = current
    if args.explicit:
        if not SEMVER_RE.match(args.explicit):
            raise SystemExit(f"Versión inválida {args.explicit!r} (usa X.Y.Z)")
        target = args.explicit
    elif args.bump:
        target = bump(current, args.bump)

    if target != current:
        write_package_version(target)

    changed = []
    if sync_pyproject(target):
        changed.append("pyproject.toml")
    if sync_readme(target):
        changed.append("README.md")

    if not args.quiet:
        if target != current:
            print(f"Versión: {current} → {target}")
        print(f"Versión del paquete: {target}")
        print("Actualizados: " + (", ".join(changed) if changed else "ninguno (ya estaba todo al día)"))
        print("Recuerda revisar el texto de 'Novedades en' en el README si has cambiado de versión.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
