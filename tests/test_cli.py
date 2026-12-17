"""Pruebas de la CLI (Typer) y de la API/web (FastAPI) con servidores SLP falsos."""

import json
import time
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from mctracker.cli import app
from mctracker.database import Database
from mctracker.models import SamplePlayer, ScanResult, ServerTarget, StatusSnapshot

runner = CliRunner()

BOBY = "069a79f4-44e9-4726-a5be-fca90e38aaf5"
STEVE = "8667ba71-b85a-4004-af54-457a9734eed7"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_help_y_version():
    r = runner.invoke(app, ["--help"])
    assert r.exit_code == 0
    for cmd in ("scan", "find", "servers", "players", "stats", "check", "serve"):
        assert cmd in r.output
    r = runner.invoke(app, ["--version"])
    assert r.exit_code == 0 and "mctracker" in r.output


def test_cli_init_crea_db_y_servers_txt(tmp_path: Path):
    db = tmp_path / "data" / "x.db"
    servers = tmp_path / "servers.txt"
    r = runner.invoke(app, ["--db", str(db), "--servers", str(servers), "init"])
    assert r.exit_code == 0, r.output
    assert db.exists() and servers.exists()
    assert "mc.hypixel.net" in servers.read_text(encoding="utf-8")


def test_cli_scan_y_find_con_servidor_falso(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread, status_payload

    db = tmp_path / "cli.db"
    servers = tmp_path / "servers.txt"
    payload = status_payload(
        online=2,
        players=[{"name": "Bobycraft", "id": BOBY}, {"name": "Steve", "id": STEVE}],
    )
    with FakeServerThread(payload) as fake:
        servers.write_text(f"127.0.0.1:{fake.port} | Fake\n", encoding="utf-8")
        base = ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "--utc"]
        r = runner.invoke(app, base + ["scan", "--once"])
        assert r.exit_code == 0, r.output
        assert "Fake" in r.output

        r = runner.invoke(app, base + ["find", "Bobycraft"])
        assert r.exit_code == 0, r.output
        assert "Bobycraft" in r.output
        assert "Fake" in r.output

        r = runner.invoke(app, base + ["find", "bob", "--partial", "--json"])
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)
        assert data[0]["name"] == "Bobycraft"
        assert data[0]["sightings"][0]["address"] == f"127.0.0.1:{fake.port}"
        assert data[0]["sightings"][0]["label"] == "Fake"
        assert data[0]["sightings"][0]["online_now"] is True

        r = runner.invoke(app, base + ["servers", "--json"])
        assert r.exit_code == 0, r.output
        srv = json.loads(r.stdout)
        assert srv[0]["online"] is True and srv[0]["players_online"] == 2

        r = runner.invoke(app, base + ["players", "--search", "steve", "--json"])
        assert r.exit_code == 0, r.output
        assert [p["name"] for p in json.loads(r.stdout)] == ["Steve"]

        r = runner.invoke(app, base + ["server", f"127.0.0.1:{fake.port}", "--json"])
        assert r.exit_code == 0, r.output
        assert {p["name"] for p in json.loads(r.stdout)} == {"Bobycraft", "Steve"}

        r = runner.invoke(app, base + ["stats", "--json"])
        assert r.exit_code == 0, r.output
        stats = json.loads(r.stdout)
        assert stats["servers"] == 1 and stats["players"] == 2

        r = runner.invoke(app, base + ["find", "Nadie"])
        assert r.exit_code == 1

        r = runner.invoke(app, base + ["find", "Nadie", "--json"])
        assert r.exit_code == 1 and json.loads(r.stdout) == []


def test_cli_check_suelto(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread

    db = tmp_path / "check.db"
    with FakeServerThread() as fake:
        base = ["--db", str(db), "--timeout", "1.5", "--utc"]
        r = runner.invoke(app, base + ["check", f"127.0.0.1:{fake.port}", "--json"])
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)
        assert data["online"] is True and data["players_online"] == 2
        assert [p["name"] for p in data["players"]] == ["Bobycraft", "Steve"]

        r = runner.invoke(app, base + ["check", f"127.0.0.1:{fake.port}", "--save", "--json"])
        assert r.exit_code == 0, r.output
        assert db.exists()

        r = runner.invoke(app, base + ["check", "dirección rota::"])
        assert r.exit_code == 2

        r = runner.invoke(app, base + ["check", "127.0.0.1:1", "--json"])
        assert r.exit_code == 0, r.output
        assert json.loads(r.stdout)["online"] is False


def test_cli_scan_sin_servers_txt(tmp_path: Path):
    r = runner.invoke(
        app, ["--db", str(tmp_path / "x.db"), "--servers", str(tmp_path / "noexiste.txt"), "scan"]
    )
    assert r.exit_code == 2


def test_cli_find_sin_db(tmp_path: Path):
    r = runner.invoke(app, ["--db", str(tmp_path / "no.db"), "find", "Bobycraft"])
    assert r.exit_code == 1


def test_cli_scan_json_once(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread

    db = tmp_path / "cli2.db"
    servers = tmp_path / "s.txt"
    with FakeServerThread() as fake:
        servers.write_text(f"127.0.0.1:{fake.port}\nroto : :\n", encoding="utf-8")
        r = runner.invoke(
            app,
            ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "scan", "--once", "--json"],
        )
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)  # los avisos de parseo van a stderr
        assert data["total"] == 1 and data["online"] == 1
        assert data["results"][0]["players_online"] == 2
        assert len(data["parse_errors"]) == 1 and data["parse_errors"][0]["line"] == 2


# --------------------------------------------------------------------------- #
# API / Web
# --------------------------------------------------------------------------- #
@pytest.fixture
async def api_client(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "api.db"
    servers = tmp_path / "servers.txt"
    servers.write_text("127.0.0.1:1\n", encoding="utf-8")
    monkeypatch.setenv("MCTRACKER_DB", str(db_path))
    monkeypatch.setenv("MCTRACKER_SERVERS", str(servers))
    monkeypatch.setenv("MCTRACKER_TIMEOUT", "1.0")
    monkeypatch.setenv("MCTRACKER_SCAN_ON_START", "0")

    import importlib
    import mctracker.web.app as web_app

    now = int(time.time()) - 300  # hace 5 min: dentro de la ventana de frescura

    importlib.reload(web_app)

    async with web_app.app.router.lifespan_context(web_app.app):
        # Sembrar datos directamente en la base de datos
        db: Database = web_app.state.db
        for ts, names in [(now, ["Bobycraft", "Steve"]), (now + 120, ["Bobycraft"])]:
            snapshot = StatusSnapshot(
                players_online=len(names),
                players_max=20,
                sample=tuple(SamplePlayer(n, {"Bobycraft": BOBY, "Steve": STEVE}[n]) for n in names),
                version_name="1.20.4",
                motd="MOTD",
                latency_ms=5.0,
                source="test",
            )
            await db.record_scan(
                ScanResult(
                    target=ServerTarget("mc.ejemplo.net", 25565, label="Ejemplo"),
                    online=True,
                    scanned_at=ts,
                    resolved_host="mc.ejemplo.net",
                    resolved_port=25565,
                    status=snapshot,
                )
            )
        transport = httpx.ASGITransport(app=web_app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, web_app


async def test_api_indice_y_health(api_client):
    client, _ = api_client
    r = await client.get("/")
    assert r.status_code == 200 and "mctracker" in r.text
    r = await client.get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


async def test_api_player_historial(api_client):
    client, _ = api_client
    r = await client.get("/api/players/Bobycraft")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 1
    p = data["players"][0]
    assert p["name"] == "Bobycraft" and p["uuid"] == BOBY
    assert p["servers_count"] == 1
    s = p["sightings"][0]
    assert s["address"] == "mc.ejemplo.net:25565" and s["label"] == "Ejemplo"
    assert s["last_seen"] - s["first_seen"] == 120
    assert s["online_now"] is True
    assert "sessions" not in s

    r = await client.get("/api/players/Bobycraft?history=true")
    sessions = r.json()["players"][0]["sightings"][0]["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["last_seen"] - sessions[0]["first_seen"] == 120
    assert sessions[0]["first_seen_iso"].endswith("+00:00")


async def test_api_player_no_encontrado_y_parcial(api_client):
    client, _ = api_client
    r = await client.get("/api/players/Desconocido")
    assert r.status_code == 404
    r = await client.get("/api/players/bob?partial=true")
    assert r.status_code == 200 and r.json()["players"][0]["name"] == "Bobycraft"
    r = await client.get("/api/players/steve")
    assert r.status_code == 200
    assert r.json()["players"][0]["sightings"][0]["online_now"] is False


async def test_api_servers_y_stats(api_client):
    client, _ = api_client
    r = await client.get("/api/servers")
    data = r.json()
    assert data["count"] == 1
    s = data["servers"][0]
    assert s["address"] == "mc.ejemplo.net:25565" and s["online"] is True
    assert s["players_online"] == 1 and s["players_max"] == 20

    r = await client.get("/api/servers/mc.ejemplo.net:25565/players")
    assert r.status_code == 200
    names = {p["name"] for p in r.json()["players"]}
    assert names == {"Bobycraft", "Steve"}
    boby = next(p for p in r.json()["players"] if p["name"] == "Bobycraft")
    steve = next(p for p in r.json()["players"] if p["name"] == "Steve")
    assert boby["online_now"] is True and steve["online_now"] is False

    r = await client.get("/api/servers/otro:25565/players")
    assert r.status_code == 404

    r = await client.get("/api/stats")
    stats = r.json()
    assert stats["servers"] == 1 and stats["players"] == 2 and stats["sightings"] == 2
    assert stats["scanner_running"] is False


async def test_api_lista_jugadores_y_filtro(api_client):
    client, _ = api_client
    r = await client.get("/api/players")
    assert {p["name"] for p in r.json()["players"]} == {"Bobycraft", "Steve"}
    r = await client.get("/api/players?search=bob")
    assert [p["name"] for p in r.json()["players"]] == ["Bobycraft"]


async def test_api_scan_bajo_demanda(api_client, tmp_path: Path):
    client, web_app = api_client
    from tests.slp_fakes import FakeSLPServer
    from tests.slp_fakes import status_payload

    async with FakeSLPServer(status_payload(online=1, players=[{"name": "Alex", "id": "ec561538-f3fd-461d-aff5-086b22154bce"}])) as fake:
        (tmp_path / "servers.txt").write_text(f"127.0.0.1:{fake.port} | Nuevo\n", encoding="utf-8")
        r = await client.post("/api/scan")
        assert r.status_code == 200, r.text
        payload = r.json()
        assert payload["total"] == 1 and payload["online"] == 1
        assert payload["new_sightings"] == 1

        # Un segundo escaneo inmediato actualiza en lugar de duplicar
        r2 = await client.post("/api/scan")
        assert r2.status_code == 200
        assert r2.json()["updated_sightings"] == 1 and r2.json()["new_sightings"] == 0

    r = await client.get("/api/players/Alex")
    assert r.status_code == 200 and r.json()["players"][0]["sightings"][0]["label"] == "Nuevo"


async def test_api_scan_sin_servers_txt(api_client, tmp_path: Path):
    client, web_app = api_client
    (tmp_path / "servers.txt").unlink()
    r = await client.post("/api/scan")
    assert r.status_code == 400


# --------------------------------------------------------------------------- #
# Búsqueda múltiple (CLI y API)
# --------------------------------------------------------------------------- #
def test_cli_find_varios_por_espacios_y_por_comas(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread, status_payload

    db = tmp_path / "multi.db"
    servers = tmp_path / "servers.txt"
    payload = status_payload(
        online=2,
        players=[{"name": "Bobycraft", "id": BOBY}, {"name": "Steve", "id": STEVE}],
    )
    with FakeServerThread(payload) as fake:
        servers.write_text(f"127.0.0.1:{fake.port} | Fake\n", encoding="utf-8")
        base = ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "--utc"]
        r = runner.invoke(app, base + ["scan", "--once", "-q"])
        assert r.exit_code == 0, r.output

        # Varios argumentos separados por espacios
        r = runner.invoke(app, base + ["find", "Bobycraft", "Steve"])
        assert r.exit_code == 0, r.output
        assert "Bobycraft" in r.output and "Steve" in r.output
        assert r.output.count("Servidores donde ha sido visto") == 2
        assert "Conectado ahora en:" in r.output
        assert "Duración total" in r.output and "Visitas" in r.output

        # Varios en un solo argumento separados por comas
        r = runner.invoke(app, base + ["find", "Bobycraft,Steve"])
        assert r.exit_code == 0, r.output
        assert r.output.count("Servidores donde ha sido visto") == 2

        # Mezcla: encontrado + no encontrado (sigue saliendo con código 0)
        r = runner.invoke(app, base + ["find", "Bobycraft, Nadie"])
        assert r.exit_code == 0, r.output
        assert "Bobycraft" in r.output
        assert "No se ha encontrado a" in r.output and "Nadie" in r.output

        # Ninguno encontrado -> código 1
        r = runner.invoke(app, base + ["find", "Nadie1", "Nadie2"])
        assert r.exit_code == 1, r.output
        assert "Nadie1" in r.output and "Nadie2" in r.output

        # --partial con varios términos (dos coincidencias para 'bob' no aplica; usamos 'b' y 'st')
        r = runner.invoke(app, base + ["find", "bob", "ste", "--partial", "--json"])
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)
        assert [e["query"] for e in data] == ["bob", "ste"]
        assert [p["name"] for p in data[0]["players"]] == ["Bobycraft"]
        assert [p["name"] for p in data[1]["players"]] == ["Steve"]
        assert data[0]["online_now"] is True
        assert data[0]["players"][0]["sightings"][0]["label"] == "Fake"

        # --history con varios
        r = runner.invoke(app, base + ["find", "Bobycraft,Steve", "--history"])
        assert r.exit_code == 0, r.output
        assert r.output.count("Historial en Fake") == 2


def test_cli_find_un_solo_termino_mantiene_formato_json(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread, status_payload

    db = tmp_path / "uno.db"
    servers = tmp_path / "servers.txt"
    with FakeServerThread(
        status_payload(online=1, players=[{"name": "Bobycraft", "id": BOBY}])
    ) as fake:
        servers.write_text(f"127.0.0.1:{fake.port} | Fake\n", encoding="utf-8")
        base = ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "--utc"]
        assert runner.invoke(app, base + ["scan", "--once", "-q"]).exit_code == 0
        r = runner.invoke(app, base + ["find", "Bobycraft", "--json"])
        assert r.exit_code == 0, r.output
        data = json.loads(r.stdout)
        # Lista plana de jugadores (compatible con versiones anteriores)
        assert isinstance(data, list) and data[0]["name"] == "Bobycraft"
        assert data[0]["online_now"] is True and data[0]["online_servers"] == [f"127.0.0.1:{fake.port}"]
        assert "total_seconds" in data[0] and data[0]["sightings"][0]["total_seconds"] == 0


def test_cli_find_avisa_de_servidores_con_lista_oculta(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread, status_payload

    db = tmp_path / "hidden.db"
    servers = tmp_path / "servers.txt"
    with FakeServerThread(
        status_payload(online=50, maximum=100, include_sample=False)
    ) as fake:
        servers.write_text(f"127.0.0.1:{fake.port} | Oculto\n", encoding="utf-8")
        base = ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "--utc"]
        assert runner.invoke(app, base + ["scan", "--once", "-q"]).exit_code == 0
        r = runner.invoke(app, base + ["find", "Bobycraft"])
        assert r.exit_code == 1, r.output
        assert "No se ha encontrado a" in r.output
        assert "ocultan la lista de jugadores" in r.output
        assert f"127.0.0.1:{fake.port}" in r.output


def test_cli_find_sin_lista_oculta_explica_el_caso_hypixel(tmp_path: Path):
    """Si nadie oculta la lista y el jugador no aparece, se explica el caso Hypixel/CubeCraft."""
    from tests.slp_fakes import FakeServerThread, status_payload

    db = tmp_path / "normal.db"
    servers = tmp_path / "servers.txt"
    with FakeServerThread(
        status_payload(online=2, players=[{"name": "Bobycraft", "id": BOBY}])
    ) as fake:
        servers.write_text(f"127.0.0.1:{fake.port} | Normal\n", encoding="utf-8")
        base = ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "--utc"]
        assert runner.invoke(app, base + ["scan", "--once", "-q"]).exit_code == 0
        r = runner.invoke(app, base + ["find", "MiCuentaPremium"])
        assert r.exit_code == 1, r.output
        assert "No se ha encontrado a" in r.output
        assert "ocultan la lista de jugadores" in r.output
        flat = " ".join(r.output.split())
        assert "Hypixel" in flat and "CubeCraft" in flat
        assert "mctracker check mc.hypixel.net" in flat

        # Con --json: stdout sigue siendo JSON válido y el aviso va a stderr.
        r = runner.invoke(app, base + ["find", "MiCuentaPremium", "--json"])
        assert r.exit_code == 1, r.output
        assert json.loads(r.stdout) == []
        assert "Hypixel" in (r.stderr or "")


def test_cli_scan_y_check_avisan_de_lista_oculta(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread, status_payload

    db = tmp_path / "hidden2.db"
    servers = tmp_path / "servers.txt"
    payload = status_payload(online=27745, maximum=200000, include_sample=False)
    with FakeServerThread(payload) as fake:
        servers.write_text(f"127.0.0.1:{fake.port} | Hypixel\n", encoding="utf-8")
        base = ["--db", str(db), "--servers", str(servers), "--timeout", "1.5", "--utc"]
        r = runner.invoke(app, base + ["scan", "--once", "-q"])
        assert r.exit_code == 0, r.output
        assert "ocultan la lista de jugadores" in r.output
        assert "Hypixel, CubeCraft" in r.output
        assert "no es un fallo de mctracker" in r.output

        r = runner.invoke(app, base + ["scan", "--once", "-q", "--json"])
        data = json.loads(r.stdout)
        assert data["sample_hidden"] == 1
        assert "Hypixel" in data["hidden_sample_note"]
        assert data["results"][0]["sample_visible"] is False
        assert data["results"][0]["sample_hidden"] is True
        assert "no es un fallo de mctracker" in data["results"][0]["hidden_sample_note"]

        r = runner.invoke(
            app, ["--db", str(db), "--timeout", "1.5", "check", f"127.0.0.1:{fake.port}"]
        )
        assert r.exit_code == 0, r.output
        assert "oculta la lista de jugadores" in r.output
        assert "Hypixel, CubeCraft" in r.output
        r = runner.invoke(
            app, ["--db", str(db), "--timeout", "1.5", "check", f"127.0.0.1:{fake.port}", "--json"]
        )
        data = json.loads(r.stdout)
        assert data["sample_visible"] is False and data["sample_hidden"] is True
        assert "Hypixel, CubeCraft" in data["hidden_sample_note"]

        # Ver servidores: se marca cuál oculta la lista.
        r = runner.invoke(app, base + ["servers"])
        assert r.exit_code == 0, r.output
        assert "oculta" in r.output


def test_cli_find_sin_terminos_validos(tmp_path: Path):
    from tests.slp_fakes import FakeServerThread

    db = tmp_path / "vacio.db"
    with FakeServerThread() as fake:
        base = ["--db", str(db), "--servers", str(tmp_path / "s.txt"), "--timeout", "1.5"]
        (tmp_path / "s.txt").write_text(f"127.0.0.1:{fake.port}\n", encoding="utf-8")
        assert runner.invoke(app, base + ["scan", "--once", "-q"]).exit_code == 0
        # Un argumento que solo contiene comas/espacios -> sin términos
        r = runner.invoke(app, base + ["find", ",,,"])
        assert r.exit_code == 2, r.output


async def test_api_players_search_multiples(api_client):
    client, _ = api_client
    r = await client.get("/api/players/search?names=Bobycraft,Steve,Nadie&history=true")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["queries"] == ["Bobycraft", "Steve", "Nadie"]
    assert data["found"] is True
    assert data["found_players"] == 2 and data["count"] == 2
    assert data["not_found"] == ["Nadie"]
    assert [x["query"] for x in data["results"]] == ["Bobycraft", "Steve", "Nadie"]
    assert [x["found"] for x in data["results"]] == [True, True, False]

    boby = data["results"][0]["players"][0]
    assert boby["name"] == "Bobycraft" and boby["uuid"] == BOBY
    assert boby["online_now"] is True
    assert boby["online_servers"] == ["mc.ejemplo.net:25565"]
    assert boby["sightings"][0]["label"] == "Ejemplo"
    assert "sessions" in boby["sightings"][0]  # history=true
    assert data["online_players"][0]["name"] == "Bobycraft"
    assert data["online_players"][0]["servers"][0]["label"] == "Ejemplo"
    assert data["results"][2]["players"] == []

    # Sin history: no se envían las sesiones
    r = await client.get("/api/players/search?names=Bobycraft")
    assert r.status_code == 200
    assert "sessions" not in r.json()["results"][0]["players"][0]["sightings"][0]

    # Búsqueda parcial sobre varios términos
    r = await client.get("/api/players/search?names=bob,ste&partial=true")
    data = r.json()
    assert [x["players"][0]["name"] for x in data["results"]] == ["Bobycraft", "Steve"]

    # Ninguno encontrado: 200 con found=false (no es un error)
    r = await client.get("/api/players/search?names=Nadie,Otra")
    assert r.status_code == 200
    data = r.json()
    assert data["found"] is False and data["count"] == 0
    assert data["not_found"] == ["Nadie", "Otra"]

    # Sin nombres -> 400
    r = await client.get("/api/players/search?names=,;")
    assert r.status_code == 400
    r = await client.get("/api/players/search")
    assert r.status_code == 422


async def test_api_players_search_incluye_servidores_con_lista_oculta(api_client):
    client, web_app = api_client
    from mctracker.database import Database
    from mctracker.models import ScanResult, ServerTarget, StatusSnapshot

    db: Database = web_app.state.db
    await db.record_scan(
        ScanResult(
            target=ServerTarget("oculto.ejemplo.net", 25565, label="Oculto"),
            online=True,
            scanned_at=int(time.time()),
            resolved_host="oculto.ejemplo.net",
            resolved_port=25565,
            status=StatusSnapshot(
                players_online=80, players_max=100, sample=None, version_name="1.20.4", source="test"
            ),
        )
    )
    r = await client.get("/api/players/search?names=Bobycraft,Nadie")
    data = r.json()
    assert [h["address"] for h in data["hidden_servers"]] == ["oculto.ejemplo.net:25565"]
    assert data["hidden_servers"][0]["label"] == "Oculto"
    assert data["hidden_servers"][0]["last_scan_at_iso"].endswith("+00:00")


async def test_api_players_search_avisa_de_lista_oculta_o_de_hypixel(api_client):
    client, web_app = api_client
    from mctracker.database import Database
    from mctracker.models import ScanResult, ServerTarget, StatusSnapshot

    # Sin servidores con lista oculta: aviso genérico cuando algo no se encuentra.
    r = await client.get("/api/players/search?names=Bobycraft,Nadie")
    data = r.json()
    assert data["not_found"] == ["Nadie"]
    assert data["hidden_servers"] == []
    assert data["hidden_sample_note"] is None
    assert "Hypixel" in data["not_found_hint"]
    # Si se encuentra todo, no hace falta el recordatorio.
    r = await client.get("/api/players/search?names=Bobycraft")
    assert r.json()["not_found_hint"] is None and r.json()["hidden_sample_note"] is None

    # Con un servidor que oculta la lista: aviso con nombres y explicación.
    db: Database = web_app.state.db
    await db.record_scan(
        ScanResult(
            target=ServerTarget("mc.hypixel.net", 25565, label="Hypixel"),
            online=True,
            scanned_at=int(time.time()),
            resolved_host="mc.hypixel.net",
            resolved_port=25565,
            status=StatusSnapshot(
                players_online=27000, players_max=200000, sample=(), version_name="1.8/26.4", source="test"
            ),
        )
    )
    r = await client.get("/api/players/search?names=Nadie")
    data = r.json()
    assert [h["address"] for h in data["hidden_servers"]] == ["mc.hypixel.net:25565"]
    note = data["hidden_sample_note"]
    assert "Hypixel (mc.hypixel.net:25565)" in note
    assert "no es un fallo de mctracker" in note
    assert "Hypixel, CubeCraft" in note
    assert data["not_found_hint"] is None


async def test_api_player_incluye_servidores_con_lista_oculta(api_client):
    client, web_app = api_client
    from mctracker.database import Database
    from mctracker.models import ScanResult, ServerTarget, StatusSnapshot

    db: Database = web_app.state.db
    await db.record_scan(
        ScanResult(
            target=ServerTarget("mc.hypixel.net", 25565, label="Hypixel"),
            online=True,
            scanned_at=int(time.time()),
            resolved_host="mc.hypixel.net",
            resolved_port=25565,
            status=StatusSnapshot(
                players_online=27000, players_max=200000, sample=(), version_name="1.8/26.4", source="test"
            ),
        )
    )
    r = await client.get("/api/players/Bobycraft")
    assert r.status_code == 200
    hidden = r.json()["hidden_servers"]
    assert [h["address"] for h in hidden] == ["mc.hypixel.net:25565"]
    assert hidden[0]["label"] == "Hypixel"
    assert hidden[0]["last_scan_at_iso"].endswith("+00:00")


async def test_api_players_search_no_duplica_jugador(api_client):
    client, _ = api_client
    r = await client.get(f"/api/players/search?names={BOBY},Bobycraft")
    data = r.json()
    assert [len(x["players"]) for x in data["results"]] == [1, 0]
    assert data["found_players"] == 1


# --------------------------------------------------------------------------- #
# Menú interactivo (pensado para el ejecutable)
# --------------------------------------------------------------------------- #
def test_menu_lista_todas_las_opciones_y_sale(tmp_path: Path):
    import io

    from rich.console import Console

    from mctracker.config import resolve_settings
    from mctracker.menu import MENU_ITEMS, render_menu, run_menu

    settings = resolve_settings(db=tmp_path / "m.db", servers=tmp_path / "servers.txt")
    render = Console(file=io.StringIO(), width=140)
    render.print(render_menu(settings))
    rendered = render.file.getvalue()
    for _key, title, _desc in MENU_ITEMS:
        assert title in rendered, f"falta '{title}' en el menú"
    assert str(settings.db_path) in rendered and str(settings.servers_path) in rendered

    console = Console(file=io.StringIO(), width=140, force_terminal=False)
    answers = iter(["99", "0"])
    console.input = lambda *a, **k: next(answers)  # type: ignore[method-assign]
    assert run_menu(settings, console=console) == 0
    out = console.file.getvalue()
    assert "Hasta luego" in out and "menú" in out


def test_menu_inicializa_y_muestra_resumen(tmp_path: Path, capsys):
    import io

    from rich.console import Console

    from mctracker.config import resolve_settings
    from mctracker.menu import run_menu

    settings = resolve_settings(db=tmp_path / "data" / "m.db", servers=tmp_path / "servers.txt")
    console = Console(file=io.StringIO(), width=140, force_terminal=False)
    answers = iter(["1", "7", "5", "6", "0"])
    console.input = lambda *a, **k: next(answers)  # type: ignore[method-assign]
    assert run_menu(settings, console=console) == 0
    out = console.file.getvalue() + capsys.readouterr().out
    assert settings.db_path.exists(), "la opción 1 debe crear la base de datos"
    assert settings.servers_path.exists(), "la opción 1 debe crear servers.txt"
    assert "Resumen" in out and "Todavía no hay servidores" in out


def test_menu_opcion_invalida_y_busqueda_de_jugador(tmp_path: Path, capsys):
    import asyncio
    import io
    import time

    from rich.console import Console

    from mctracker.config import resolve_settings
    from mctracker.database import Database
    from mctracker.menu import run_menu

    settings = resolve_settings(db=tmp_path / "m.db", servers=tmp_path / "servers.txt", timeout=1.5)

    async def seed() -> None:
        async with Database(settings.db_path, gap_limit=settings.gap_limit) as db:
            now = int(time.time()) - 120
            snapshot = StatusSnapshot(
                players_online=1,
                players_max=20,
                sample=(SamplePlayer("Bobycraft", BOBY),),
                version_name="1.20.4",
                motd="MOTD",
                latency_ms=5.0,
                source="test",
            )
            await db.record_scan(
                ScanResult(
                    target=ServerTarget("mc.ejemplo.net", 25565, label="Ejemplo"),
                    online=True,
                    scanned_at=now,
                    resolved_host="mc.ejemplo.net",
                    resolved_port=25565,
                    status=snapshot,
                )
            )

    asyncio.run(seed())
    console = Console(file=io.StringIO(), width=140, force_terminal=False)
    answers = iter(["42", "4", "Bobycraft", "0"])
    console.input = lambda *a, **k: next(answers)  # type: ignore[method-assign]
    assert run_menu(settings, console=console) == 0
    out = console.file.getvalue() + capsys.readouterr().out
    assert "Opción no válida" in out, "una opción fuera de rango debe avisar y volver al menú"
    assert "Bobycraft" in out and "mc.ejemplo.net" in out


def test_menu_tiene_opcion_de_buscar_en_todo_el_mundo(tmp_path: Path, capsys):
    import io

    from rich.console import Console

    from mctracker.config import resolve_settings
    from mctracker.menu import MENU_ITEMS, run_menu

    titles = [title for _key, title, _desc in MENU_ITEMS]
    assert "Buscar en todo el mundo" in titles

    settings = resolve_settings(db=tmp_path / "m.db", servers=tmp_path / "servers.txt")
    console = Console(file=io.StringIO(), width=140, force_terminal=False)
    answers = iter(["10", "", "0"])
    console.input = lambda *a, **k: next(answers)  # type: ignore[method-assign]
    assert run_menu(settings, console=console) == 0
    out = console.file.getvalue() + capsys.readouterr().out
    assert "No has escrito ningún nombre" in out


def test_comando_menu_existe_en_la_cli():
    r = runner.invoke(app, ["--help"])
    assert r.exit_code == 0
    assert "menu" in r.output


def test_ejecutable_sin_argumentos_abre_el_menu(monkeypatch):
    """El ejecutable congelado sin argumentos abre el menú (no la ayuda)."""
    import sys

    from scripts import exe_entry

    called = {"menu": 0, "cli": 0}

    def fake_menu() -> int:
        called["menu"] += 1
        return 0

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["Mctracker-0.8.0-Windows.exe"])
    monkeypatch.setattr(exe_entry, "_run_menu", fake_menu)
    monkeypatch.setattr(exe_entry, "_pause", lambda *_: None)
    with pytest.raises(SystemExit) as excinfo:
        exe_entry.main()
    assert excinfo.value.code == 0
    assert called["menu"] == 1

    # Con argumentos sí se comporta como la CLI (sin tocar el menú).
    monkeypatch.setattr(sys, "argv", ["Mctracker-0.8.0-Windows.exe", "--version"])
    seen: dict[str, object] = {}

    def fake_app(*, prog_name=None, **kwargs):
        seen["prog_name"] = prog_name

    monkeypatch.setattr(exe_entry, "app", fake_app)
    exe_entry.main()
    assert seen["prog_name"] == "mctracker"
    assert called["menu"] == 1
