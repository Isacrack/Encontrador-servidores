#!/usr/bin/env python3
"""Prueba de humo del ejecutable autocontenido (sin red externa).

Arranca un servidor SLP falso en 127.0.0.1 y ejecuta el ejecutable como lo haría
un usuario: ``--version``, ``--help``, ``scan --once``, ``find``, ``check``,
``stats``/``servers``/``players`` y ``serve`` (web + API).

Uso::

    python scripts/smoke_exe.py dist/Mctracker0.5.0Windows.exe
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.slp_fakes import FakeServerThread  # noqa: E402

TIMEOUT_VERSION = 180
TIMEOUT_CMD = 180


def _run(exe: Path, args: list[str], env: dict[str, str], timeout: int = TIMEOUT_CMD) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=timeout, env=env)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("exe", help="Ruta del ejecutable generado por scripts/build_exe.py")
    parser.add_argument("--port", type=int, default=8765, help="Puerto para probar `serve`.")
    args = parser.parse_args(argv)

    exe = Path(args.exe).resolve()
    if not exe.exists():
        raise SystemExit(f"No existe el ejecutable: {exe}")

    out = _run(exe, ["--version"], os.environ, timeout=TIMEOUT_VERSION).stdout.strip()
    print(f"✔ --version → {out}")

    help_text = _run(exe, ["--help"], os.environ, timeout=TIMEOUT_VERSION).stdout
    assert "scan" in help_text and "find" in help_text and "serve" in help_text, help_text[:500]
    print("✔ --help lista los subcomandos")

    with tempfile.TemporaryDirectory(prefix="mctracker-smoke-") as tmp:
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
            print("✔ scan --once")

            found = _run(exe, ["find", "Bobycraft", "--json"], env).stdout
            assert "Bobycraft" in found, found[:500]
            print("✔ find Bobycraft")

            checked = _run(exe, ["check", f"127.0.0.1:{fake.port}", "--json"], env).stdout
            assert "Bobycraft" in checked, checked[:500]
            print("✔ check (DNS/SLP con mcstatus)")

            for cmd in ("stats", "servers", "players"):
                _run(exe, [cmd, "--json"], env)
            print("✔ stats / servers / players")

            # `serve`: la web y la API deben responder con el servidor falso vivo.
            proc = subprocess.Popen(
                [str(exe), "serve", "--port", str(args.port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
            try:
                health = _wait_http(f"http://127.0.0.1:{args.port}/api/health", proc)
                assert '"status":"ok"' in health.replace(" ", ""), health[:300]
                index = _wait_http(f"http://127.0.0.1:{args.port}/", proc)
                assert "mctracker" in index and len(index) > 1000, index[:300]
                players = _wait_http(f"http://127.0.0.1:{args.port}/api/players/Bobycraft", proc)
                assert "Bobycraft" in players, players[:300]
                print("✔ serve (index.html + /api/health + /api/players/Bobycraft)")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:  # pragma: no cover
                    proc.kill()
        finally:
            fake.stop()

    print(f"\n✔ Prueba de humo superada para {exe.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
