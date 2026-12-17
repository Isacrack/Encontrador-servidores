#!/usr/bin/env python3
"""Comprueba que docs/index.html (GitHub Pages) está al día con la versión y el README.

- La versión que muestra la página debe coincidir con ``__version__``.
- La página debe cargar sin recursos externos (funciona en GitHub Pages sin CDNs).
- Debe incluir las secciones clave (explicación fácil, empezar, comandos, web, API, FAQ).

Uso::

    python scripts/check_docs.py          # sale con 1 si algo no cuadra
    python scripts/check_docs.py --fix    # además actualiza la versión en la página
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.sync_version import read_package_version  # noqa: E402

PAGE = ROOT / "docs" / "index.html"
ROOT_INDEX = ROOT / "index.html"

#: Versión de la página en todas sus formas: ``v0.4.0`` y ``mctracker 0.4.0``.
PAGE_VERSION_RE = re.compile(r"(?P<prefix>\bv|mctracker\s+)(?P<version>\d+\.\d+\.\d+)")
#: Recursos que el navegador *carga* (no vale contenido externo); los enlaces <a href> sí pueden ser externos.
EXTERNAL_RESOURCE_RE = re.compile(
    r"""(?:<script[^>]+src=|<img[^>]+src=|<iframe[^>]+src=|<link[^>]+href=|@import\s*(?:url\()?)\s*["']?(https?:)?//""",
    re.IGNORECASE,
)
REQUIRED_IDS = (
    "facil",
    "como-funciona",
    "empezar",
    "comandos",
    "web",
    "mayores",
    "ayuda",
)


def page_versions(text: str) -> set[str]:
    return set(PAGE_VERSION_RE.findall(text) and [m[1] for m in PAGE_VERSION_RE.findall(text)])


def check() -> list[str]:
    problems: list[str] = []
    if not PAGE.exists():
        return [f"no existe {PAGE}"]

    html = PAGE.read_text(encoding="utf-8")
    version = read_package_version()

    found = page_versions(html)
    if found != {version}:
        problems.append(f"docs/index.html muestra {sorted(found) or 'ninguna versión'} (esperado {version})")

    if EXTERNAL_RESOURCE_RE.search(html):
        problems.append("docs/index.html carga algún recurso externo (debe ser autocontenida)")

    for section_id in REQUIRED_IDS:
        if f'id="{section_id}"' not in html:
            problems.append(f"docs/index.html no tiene la sección id=\"{section_id}\"")

    if "Explicación fácil" not in html:
        problems.append("docs/index.html no incluye la 'Explicación fácil'")

    # GitHub Pages en modo «legacy» (rama main, raíz) sirve este index.html:
    # debe redirigir a docs/index.html sin cargar nada externo.
    if not ROOT_INDEX.exists():
        problems.append("falta index.html en la raíz (redirige a docs/index.html)")
    else:
        root_html = ROOT_INDEX.read_text(encoding="utf-8")
        if "docs/index.html" not in root_html:
            problems.append("index.html de la raíz no redirige a docs/index.html")
        if EXTERNAL_RESOURCE_RE.search(root_html):
            problems.append("index.html de la raíz carga algún recurso externo")
    return problems


def fix_versions() -> bool:
    html = PAGE.read_text(encoding="utf-8")
    version = read_package_version()
    new_html = PAGE_VERSION_RE.sub(lambda m: f"{m.group('prefix')}{version}", html)
    if new_html != html:
        PAGE.write_text(new_html, encoding="utf-8")
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fix", action="store_true", help="Actualiza la versión de la página antes de comprobar.")
    args = parser.parse_args(argv)

    if args.fix:
        fix_versions()

    problems = check()
    if problems:
        for problem in problems:
            print(f"✗ {problem}")
        print("Ejecuta: python scripts/sync_version.py   (y revisa docs/index.html)")
        return 1
    print(f"docs/index.html OK (versión {read_package_version()}, autocontenida, secciones completas)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
