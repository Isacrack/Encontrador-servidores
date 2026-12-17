#!/usr/bin/env python3
"""Construye el ejecutable autocontenido de mctracker con PyInstaller.

Genera **un solo archivo** por sistema operativo que incluye Python, todas las
dependencias y la interfaz web local:

* Windows → ``dist/Mctracker-<versión>-Windows.exe``
* macOS   → ``dist/Mctracker-<versión>-Mac.zip`` (contiene ``Mctracker-<versión>-Mac``)
* macOS Intel (``--label MacIntel``) → ``dist/Mctracker-<versión>-MacIntel.zip``

El nombre de los archivos sale de ``__version__`` (ver ``scripts/sync_version.py``)
y la versión también queda dentro del propio ejecutable (``mctracker --version``).

Uso (normalmente lo llama el workflow ``.github/workflows/release.yml``)::

    python scripts/build_exe.py                 # construye para el SO actual
    python scripts/build_exe.py --label MacIntel  # cambia la etiqueta del SO
    python scripts/build_exe.py --check         # solo muestra el nombre del asset

PyInstaller **no** hace compilación cruzada: el ejecutable de Windows se
construye en Windows y el de macOS en macOS.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.sync_version import read_package_version  # noqa: E402

ENTRY = ROOT / "scripts" / "exe_entry.py"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build" / "pyinstaller"

#: Etiquetas admitidas de sistema operativo → extensión del asset y separador de --add-data
LABELS = {
    "Windows": ("exe", ";"),
    "Mac": ("zip", ":"),
    "MacIntel": ("zip", ":"),
    "Linux": ("zip", ":"),
}


def default_label() -> str:
    """Etiqueta del sistema operativo actual: Windows | Mac | Linux."""
    system = platform.system()
    if system == "Windows":
        return "Windows"
    if system == "Darwin":
        return "Mac"
    return "Linux"


def asset_name(version: str, label: str | None = None) -> str:
    """Nombre del archivo publicado en la Release, sin extensión: ``Mctracker-0.8.0-Windows``.

    Todas las partes van separadas con guiones: nombre, versión y sistema operativo.
    """
    return f"Mctracker-{version}-{label or default_label()}"


def release_filename(version: str, label: str | None = None) -> str:
    """Nombre completo del asset: ``.exe`` en Windows y ``.zip`` en macOS/Linux."""
    key = label or default_label()
    ext, _sep = LABELS[key]
    return f"{asset_name(version, key)}.{ext}"


def _reconfigure_stdio() -> None:
    """Fuerza UTF-8 en consolas de Windows (cp1252 no puede imprimir «✔»)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover
                pass


def _run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=str(ROOT))


def build(version: str, label: str | None = None) -> Path:
    """Ejecuta PyInstaller, verifica el binario y empaqueta el resultado."""
    key = label or default_label()
    ext, sep = LABELS[key]
    base = asset_name(version, key)

    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    static_dir = ROOT / "mctracker" / "web" / "static"
    if not static_dir.is_dir():
        raise SystemExit(f"No existe la carpeta de la web: {static_dir}")

    check = subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--version"], capture_output=True, text=True, check=False
    )
    if check.returncode != 0:  # pragma: no cover
        raise SystemExit("Falta PyInstaller: pip install pyinstaller")

    args = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--name",
        base,
        "--paths",
        str(ROOT),
        "--collect-submodules",
        "mctracker",
        "--collect-submodules",
        "mcstatus",
        "--collect-submodules",
        "dns",
        "--copy-metadata",
        "mcstatus",
        "--add-data",
        f"{static_dir}{sep}mctracker/web/static",
        "--hidden-import",
        "dns.asyncresolver",
        "--hidden-import",
        "dns.resolver",
        "--hidden-import",
        "dns.exception",
        "--hidden-import",
        "encodings.idna",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        "--specpath",
        str(BUILD_DIR),
        str(ENTRY),
    ]
    _run(args)

    binary = DIST_DIR / (f"{base}.exe" if ext == "exe" else base)
    if not binary.exists():
        raise SystemExit(f"PyInstaller no generó {binary}")

    # Comprobación rápida de que el ejecutable arranca y dice su versión.
    probe = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180
    )
    expected = f"mctracker {version}"
    output = (probe.stdout or "").strip()
    if probe.returncode != 0 or expected not in output:
        raise SystemExit(f"El ejecutable no responde bien a --version: rc={probe.returncode} salida={output!r}")
    print("OK", f"{binary.name} responde: {output}")

    if ext == "exe":
        return binary

    binary.chmod(0o755)
    # En macOS/Linux se publica un ZIP que conserva el permiso de ejecución.
    archive = DIST_DIR / f"{base}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo(base)
        info.external_attr = 0o755 << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(info, binary.read_bytes())
    return archive


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdio()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", choices=sorted(LABELS), help="Etiqueta del sistema operativo para el nombre del archivo.")
    parser.add_argument("--check", action="store_true", help="Muestra el nombre del asset y sale.")
    args = parser.parse_args(argv)

    version = read_package_version()
    if args.check:
        print(release_filename(version, args.label))
        return 0

    asset = build(version, args.label)
    print(f"\nAsset listo: {asset} ({asset.stat().st_size / 1_048_576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
