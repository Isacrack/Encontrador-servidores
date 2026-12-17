#!/usr/bin/env python3
"""Prueba de humo del ejecutable autocontenido (sin red externa).

Arranca un servidor SLP falso en 127.0.0.1 y ejecuta el ejecutable como lo haría
un usuario: ``--version``, ``--help``, ``scan --once``, ``find``, ``check``,
``stats``/``servers``/``players`` y ``serve`` (web + API).

Uso::

    python scripts/smoke_exe.py dist/Mctracker-0.8.0-Windows.exe
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.slp_fakes import FakeServerThread  # noqa: E402

TIMEOUT_VERSION = 180
TIMEOUT_CMD = 180


def _unpack_if_zip(path: Path) -> Path:
    """Si el asset es un .zip (macOS/Linux), lo descomprime y devuelve el ejecutable de dentro."""
    if path.suffix.lower() != ".zip":
        return path
    import stat
    import zipfile

    target = path.with_suffix("")  # valor provisional si el ZIP solo tuviera el binario
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        if not names:
            raise SystemExit(f"El ZIP está vacío: {path}")
        # El ejecutable es el archivo sin extensión dentro del ZIP (o el primero).
        binary_name = next((n for n in names if Path(n).suffix == ""), names[0])
        target = path.with_name(binary_name)  # conserva el nombre real: Mctracker-0.8.0-Mac
        target.write_bytes(zf.read(binary_name))
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"OK ZIP descomprimido → {target.name}")
    return target


def _run(exe: Path, args: list[str], env: dict[str, str], timeout: int = TIMEOUT_CMD) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [str(exe), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env
    )
    if proc.returncode != 0:
        raise SystemExit(
            f"FALLÓ: {exe.name} {' '.join(args)}\n  rc={proc.returncode}\n"
            f"  stdout={proc.stdout[:800]!r}\n  stderr={proc.stderr[:800]!r}"
        )
    return proc


def _wait_http(url: str, proc: subprocess.Popen[str], timeout: float = 90.0) -> str:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise SystemExit(f"El servidor web terminó antes de tiempo (rc={proc.returncode}):\n{out[-1500:]}")
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as exc:  # el servidor aún está arrancando
            last_error = exc
            time.sleep(1)
    raise SystemExit(f"El servidor web no respondió en {timeout:.0f} s ({url}): {last_error}")


def _stop_process_tree(proc: subprocess.Popen[str]) -> None:
    """Detiene el proceso y sus hijos (en Windows el .exe onefile lanza un proceso hijo)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:  # pragma: no cover
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("exe", help="Ruta del ejecutable generado por scripts/build_exe.py")
    parser.add_argument("--port", type=int, default=8765, help="Puerto para probar `serve`.")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover
                pass

    asset = Path(args.exe).resolve()
    if not asset.exists():
        raise SystemExit(f"No existe el ejecutable: {asset}")
    exe = _unpack_if_zip(asset)

    out = _run(exe, ["--version"], os.environ, timeout=TIMEOUT_VERSION).stdout.strip()
    print(f"OK --version → {out}")

    help_text = _run(exe, ["--help"], os.environ, timeout=TIMEOUT_VERSION).stdout
    for cmd in ("scan", "find", "serve", "discover", "world", "sources"):
        assert cmd in help_text, f"falta el subcomando {cmd}: {help_text[:500]}"
    print("OK --help lista los subcomandos (incluidos discover/world/sources)")

    # Sin argumentos, el ejecutable abre el menú interactivo (doble clic en Windows/macOS).
    menu_proc = subprocess.run(
        [str(exe)], input="0\n", capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=TIMEOUT_CMD, env=os.environ,
    )
    menu_out = (menu_proc.stdout or "") + (menu_proc.stderr or "")
    assert menu_proc.returncode == 0, f"el menú devolvió {menu_proc.returncode}: {menu_out[-800:]}"
    # Comparación sin tildes (y aceptando U+FFFD) para no depender de la codificación de la consola.
    norm = (
        unicodedata.normalize("NFKD", menu_out).encode("ascii", "ignore").decode("ascii").lower()
    )
    for word in ("menu", "inicializar", "buscar jugador", "mundo", "salir"):
        assert word in norm, f"falta {word!r} en el menú: {menu_out[:800]}"
    assert "\ufffd" not in menu_out, f"el menú tiene caracteres mal codificados: {menu_out[:400]}"
    print("OK menú interactivo (sin argumentos)")

    with tempfile.TemporaryDirectory(prefix="mctracker-smoke-", ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        fake = FakeServerThread()
        fake.start()
        try:
            servers = tmp_path / "servers.txt"
            servers.write_text(f"127.0.0.1:{fake.port} | Fake\n", encoding="utf-8")
            db = tmp_path / "data" / "mctracker.db"
            env = dict(os.environ)
            env["MCTRACKER_SERVERS"] = str(servers)
            env["MCTRACKER_DB"] = str(db)
            env["MCTRACKER_TIMEOUT"] = "3"

            _run(exe, ["scan", "--once", "--json"], env)
            print("OK scan --once")

            found = _run(exe, ["find", "Bobycraft", "--json"], env).stdout
            assert "Bobycraft" in found, found[:500]
            print("OK find Bobycraft")

            checked = _run(exe, ["check", f"127.0.0.1:{fake.port}", "--json"], env).stdout
            assert "Bobycraft" in checked, checked[:500]
            print("OK check (DNS/SLP con mcstatus)")

            for cmd in ("stats", "servers", "players"):
                _run(exe, [cmd, "--json"], env)
            print("OK stats / servers / players")

            # Modo mundo: catálogos disponibles y lista mundial a partir de un
            # fichero propio (sin red externa; Internet no está garantizada en el CI).
            sources_out = _run(exe, ["sources", "--json"], env).stdout
            for src in ("ccl", "minecraft-java-servers", "cornbread", "minescan", "slowstack"):
                assert src in sources_out, f"falta la fuente {src}: {sources_out[:400]}"
            print("OK sources (catálogos y escáneres globales)")

            world_list = tmp_path / "discovered.txt"
            world_env = dict(env)
            world_env["MCTRACKER_TIMEOUT"] = "2"
            discovered = _run(
                exe,
                ["discover", "--source", "ccl", "--from-file", str(servers), "--out", str(world_list), "--json"],
                world_env,
            ).stdout
            assert world_list.exists(), discovered[:400]
            assert f"127.0.0.1:{fake.port}" in world_list.read_text(encoding="utf-8")
            print("OK discover (guarda discovered.txt)")

            world_out = _run(
                exe,
                ["world", "Bobycraft", "--no-refresh", "--limit", "1", "--json"],
                world_env,
            ).stdout
            assert "Bobycraft" in world_out and "servers_queried" in world_out, world_out[:600]
            print("OK world (busca en la lista mundial)")

            # `serve`: la web y la API deben responder con el servidor falso vivo.
            proc = subprocess.Popen(
                [str(exe), "serve", "--port", str(args.port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            try:
                health = _wait_http(f"http://127.0.0.1:{args.port}/api/health", proc)
                assert '"status":"ok"' in health.replace(" ", ""), health[:300]
                index = _wait_http(f"http://127.0.0.1:{args.port}/", proc)
                assert "mctracker" in index and len(index) > 1000, index[:300]
                players = _wait_http(f"http://127.0.0.1:{args.port}/api/players/Bobycraft", proc)
                assert "Bobycraft" in players, players[:300]
                print("OK serve (index.html + /api/health + /api/players/Bobycraft)")
            finally:
                _stop_process_tree(proc)
                time.sleep(1.5)
        finally:
            fake.stop()

    print(f"\nOK: prueba de humo superada para {exe.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
