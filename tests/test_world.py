"""Pruebas del modo «todo el mundo»: catálogos, descubrimiento y escaneo masivo."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mctracker import catalog, discovery, httpclient
from mctracker.catalog import (
    CatalogEntry,
    CatalogSource,
    dedupe_entries,
    iter_ip_range,
    list_sources,
    normalize_host,
    resolve_source,
    source_ids_argument,
)
from mctracker.cli import app
from mctracker.config import Settings
from mctracker.database import Database
from mctracker.httpclient import HttpError, HttpResult
from mctracker.scanner import run_batched_cycle
from tests.slp_fakes import FakeSLPServer

runner = CliRunner()

BOBY = "069a79f4-44e9-4726-a5be-fca90e38aaf5"


def _json_result(url: str, payload: Any) -> HttpResult:
    return HttpResult(status=200, url=url, body=json.dumps(payload).encode("utf-8"))


# --------------------------------------------------------------------------- #
# Normalización de direcciones
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("Play.Ejemplo.NET.", None, ("play.ejemplo.net", 25565)),
        ("mc.ejemplo.net:25570", None, ("mc.ejemplo.net", 25570)),
        ("mc.ejemplo.net", 25570, ("mc.ejemplo.net", 25570)),
        ("149.56.1.2", None, ("149.56.1.2", 25565)),
        ("[2606:4700:4700::1111]:25566", None, ("2606:4700:4700::1111", 25566)),
    ],
)
def test_normalize_host_acepta_direcciones_validas(host, port, expected):
    assert normalize_host(host, port) == expected


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("127.0.0.1", None),  # loopback
        ("192.168.1.50", None),  # privada
        ("10.0.0.1", None),  # privada
        ("ev" + "il.com/path", None),  # con barra
        ("sin-punto", None),  # nombre sin dominio
        ("-mal.ejemplo.net", None),
        ("mc.ejemplo.net", 0),
        ("mc.ejemplo.net", 70000),
        ("", None),
        (None, None),
    ],
)
def test_normalize_host_rechaza_direcciones_invalidas(host, port):
    assert normalize_host(host, port) is None


def test_dedupe_entries_quita_repetidos():
    entries = [
        CatalogEntry("mc.a.net"),
        CatalogEntry("MC.A.NET", 25565),
        CatalogEntry("mc.a.net", 25570),
        CatalogEntry("mc.b.net"),
    ]
    unique, repeated = dedupe_entries(entries)
    assert repeated == 1
    assert [e.address for e in unique] == ["mc.a.net:25565", "mc.a.net:25570", "mc.b.net:25565"]


def test_catalogo_publico_se_normaliza_a_diccionario_de_ccl():
    """El adaptador genérico entiende el formato del catálogo agregado (servers.json)."""
    source = resolve_source("ccl")
    payload = {
        "servers": [
            {"name": "Frostmc", "address": "mc.frostmc.fr:2103", "status": "online"},
            {"name": "Malo", "address": "127.0.0.1"},
            {"name": "Sin punto", "address": "localhost"},
            {"name": "Repetido", "address": "MC.FROSTMC.FR:2103"},
        ]
    }
    calls: list[str] = []

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        calls.append(url)
        return _json_result(url, payload)

    entries, stats = source.collect(fetch_fn=fake_fetch)
    assert stats.error is None and stats.valid == 1 and stats.duplicates == 1
    assert [e.address for e in entries] == ["mc.frostmc.fr:2103"]
    assert len(calls) == 1  # una sola página: no pide data:,


# --------------------------------------------------------------------------- #
# Fuentes: paginación, límites, errores
# --------------------------------------------------------------------------- #
def _fake_source(max_pages: int = 10) -> CatalogSource:
    return CatalogSource(
        id="fake",
        name="Fake",
        url=lambda page, per: f"https://api.fake.test/servers?limit=2&page={page}",
        items=lambda data: data.get("items"),
        pages=lambda data: int(data.get("pages", 1)),
        entry_fields=lambda row: (row.get("host"), row.get("port", 25565), row.get("name")),
        per_page=2,
        max_pages=max_pages,
    )


def test_fuente_pagina_hasta_el_final_y_respeta_limit():
    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        page = int(url.rsplit("page=", 1)[1])
        items = [{"host": f"mc{page * 10 + i}.test.net"} for i in range(2)]
        return _json_result(url, {"items": items, "pages": 3})

    entries, stats = _fake_source().collect(fetch_fn=fake_fetch)
    assert stats.pages == 3 and stats.valid == 6
    assert [e.host for e in entries][:2] == ["mc10.test.net", "mc11.test.net"]

    limited, stats2 = _fake_source().collect(limit=3, fetch_fn=fake_fetch)
    assert len(limited) == 3 and stats2.pages == 2


def test_fuente_informa_error_de_red_sin_lanzar():
    def failing(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        raise HttpError("sin conexión")

    entries, stats = _fake_source().collect(fetch_fn=failing)
    assert entries == [] and stats.error == "sin conexión"


def test_fuente_detecta_respuesta_sin_lista():
    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return _json_result(url, {"pages": 1})

    entries, stats = _fake_source().collect(fetch_fn=fake_fetch)
    assert entries == [] and "lista" in (stats.error or "")


def test_sources_por_defecto_y_alias():
    ids = [s.id for s in list_sources()]
    assert "ccl" in ids and "minecraft-java-servers" in ids and len(ids) >= 5
    assert resolve_source("ccl-server-catalog").id == "ccl"
    assert resolve_source("Minecraft-Java").id == "minecraft-java-servers"
    assert source_ids_argument(None) == ids
    assert source_ids_argument("ccl,msl") == ["ccl", "msl"]
    with pytest.raises(KeyError):
        resolve_source("no-existe")


def test_iter_ip_range_genera_direcciones_y_valida():
    entries = list(iter_ip_range("149.56.1.0/29", limit=5))
    assert len(entries) == 5
    assert entries[0].address == "149.56.1.1:25565"
    assert len(list(iter_ip_range("149.56.1.7/32"))) == 1
    with pytest.raises(ValueError):
        list(iter_ip_range("no-es-un-rango"))
    with pytest.raises(ValueError):
        list(iter_ip_range("2606:4700::/64"))


def test_httpclient_errores_y_json():
    result = HttpResult(200, "https://x", b"no json")
    with pytest.raises(HttpError):
        result.json()
    assert HttpResult(200, "https://x", b'{"a": 1}').json() == {"a": 1}
    assert httpclient.DEFAULT_USER_AGENT.startswith("mctracker")
    assert httpclient.MAX_BYTES >= 1024 * 1024


# --------------------------------------------------------------------------- #
# Descubrimiento completo (sin red: se sustituye fetch)
# --------------------------------------------------------------------------- #
def test_download_catalog_combina_fuentes_y_ficheros(tmp_path: Path, monkeypatch):
    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        if "ccl-server-catalog" in url:
            return _json_result(url, {"servers": [{"address": "play.mundo.net"}, {"address": "play.mundo.net"}]})
        return _json_result(url, {"data": [{"host": "mc.otro.net", "port": 25570}], "meta": {"total_pages": 1}})

    monkeypatch.setattr(catalog, "fetch", fake_fetch)
    propio = tmp_path / "mi.txt"
    propio.write_text("mia.example.org\n", encoding="utf-8")
    vistos: list[str] = []

    report = discovery.download_catalog(
        "ccl,minecraft-java-servers", from_files=[propio], progress=lambda name, stats: vistos.append(name)
    )
    assert [e.address for e in report.entries] == [
        "play.mundo.net:25565",
        "mc.otro.net:25570",
        "mia.example.org:25565",
    ]
    assert report.duplicates == 1
    assert report.sources == ["ccl", "minecraft-java-servers"]
    assert vistos == ["ccl", "minecraft-java-servers", f"file:{propio}"]

    out = discovery.write_download_file(report.entries, tmp_path / "discovered.txt", sources=report.sources)
    texto = out.read_text(encoding="utf-8")
    assert "play.mundo.net:25565" in texto and "mc.otro.net:25570" in texto
    assert texto.startswith("# Lista de servidores descubiertos por mctracker")


def test_download_catalog_con_fuente_desconocida_lanza_keyerror():
    with pytest.raises(KeyError):
        discovery.download_catalog("no-existe-y-tampoco-fetch")


# --------------------------------------------------------------------------- #
# Escaneo masivo en lotes
# --------------------------------------------------------------------------- #
async def test_run_batched_cycle_guarda_en_lotes_sin_acumular(tmp_path: Path):
    from mctracker.models import ServerTarget

    db_path = tmp_path / "masivo.db"
    async with FakeSLPServer() as ok, FakeSLPServer() as ok2:
        targets = [ServerTarget("127.0.0.1", ok.port), ServerTarget("127.0.0.1", ok2.port), ServerTarget("127.0.0.1", 1)]
        progress: list[tuple[int, int]] = []
        async with Database(db_path) as db:
            summary = await run_batched_cycle(
                db,
                targets,
                timeout=1.0,
                concurrency=3,
                use_srv=False,
                parse_errors=[],
                batch_size=2,
                on_progress=lambda done, total, _r: progress.append((done, total)),
                keep_results=False,
            )
            servers = await db.list_servers()

    assert summary.total == 3
    assert len(servers) == 3
    assert summary.results == []  # no se acumulan resultados en memoria
    assert sorted(done for done, _total in progress) == [1, 2, 3]
    total_recorded = sum(1 for s in servers if s.last_scan_at is not None)
    assert total_recorded == 3


# --------------------------------------------------------------------------- #
# CLI: sources / discover / world
# --------------------------------------------------------------------------- #
def test_cli_sources_lista_los_catalogos():
    r = runner.invoke(app, ["sources"])
    assert r.exit_code == 0, r.output
    assert "ccl" in r.output and "minecraft-java-servers" in r.output
    r = runner.invoke(app, ["sources", "--json"])
    data = json.loads(r.output[r.output.index("[") :])

    assert {item["id"] for item in data} >= {"ccl", "minecraft-java-servers"}


def test_cli_discover_guarda_la_lista_mundial(tmp_path: Path, monkeypatch):
    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        if "ccl-server-catalog" in url:
            return _json_result(
                url,
                {"servers": [{"address": "play.uno.net"}, {"address": "play.dos.net:25570"}]},
            )
        return _json_result(url, {"data": [], "meta": {"total_pages": 1}})

    monkeypatch.setattr(catalog, "fetch", fake_fetch)
    db = tmp_path / "data" / "m.db"
    servers = tmp_path / "servers.txt"
    r = runner.invoke(
        app,
        ["--db", str(db), "--servers", str(servers), "discover", "--source", "ccl"],
    )
    assert r.exit_code == 0, r.output
    out_file = tmp_path / "discovered.txt"
    assert out_file.exists()
    text = out_file.read_text(encoding="utf-8")
    assert "play.uno.net:25565" in text and "play.dos.net:25570" in text
    assert "2 servidores" in r.output

    r = runner.invoke(
        app,
        ["--db", str(db), "--servers", str(servers), "discover", "--source", "ccl", "--json"],
    )
    assert r.exit_code == 0, r.output
    payload = json.loads(r.output[r.output.index("{") :])
    assert payload["total"] == 2 and payload["out"] == str(out_file)


def test_cli_discover_fuente_desconocida_devuelve_2(tmp_path: Path):
    r = runner.invoke(
        app,
        [
            "--db",
            str(tmp_path / "m.db"),
            "--servers",
            str(tmp_path / "servers.txt"),
            "discover",
            "--source",
            "inventado",
        ],
    )
    assert r.exit_code == 2
    assert "Catálogo desconocido" in r.output


def test_cli_world_encuentra_jugador_en_servidor_falso(tmp_path: Path, monkeypatch):
    """world descarga la lista (simulada), escanea los servidores y busca al jugador."""
    import asyncio
    import time

    from mctracker.models import SamplePlayer, ScanResult, ServerTarget, StatusSnapshot

    db = tmp_path / "data" / "m.db"
    servers = tmp_path / "servers.txt"

    fake_port_holder: dict[str, int] = {}

    async def seed_db() -> None:
        # El escaneo real se simula con dobles: el escaneo masivo troceado se
        # sustituye por una función que registra un resultado online para cada
        # objetivo, como si el servidor falso hubiese respondido.
        pass

    # Preparamos un servidor SLP falso y hacemos que la lista mundial lo incluya
    async def run_in_loop() -> int:
        fake = await FakeSLPServer().start()
        fake_port_holder["port"] = fake.port
        try:
            async with Database(db) as database:
                snapshot = StatusSnapshot(
                    players_online=1,
                    players_max=20,
                    sample=(SamplePlayer("Bobycraft", BOBY),),
                    version_name="1.20.4",
                    motd="MOTD",
                    latency_ms=4.0,
                    source="test",
                )
                await database.record_scan(
                    ScanResult(
                        target=ServerTarget("127.0.0.1", fake.port),
                        online=True,
                        scanned_at=int(time.time()) - 5,
                        resolved_host="127.0.0.1",
                        resolved_port=fake.port,
                        status=snapshot,
                    )
                )
        finally:
            await fake.stop()
        return 0

    asyncio.run(run_in_loop())

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        if "ccl-server-catalog" in url:
            return _json_result(url, {"servers": [{"address": "play.simulado.net"}]})
        return _json_result(url, {"data": [], "meta": {"total_pages": 1}})

    monkeypatch.setattr(catalog, "fetch", fake_fetch)

    # El escaneo real de play.simulado.net fallaría (sin DNS en el sandbox):
    # sustituimos run_batched_cycle por uno que use el servidor falso local.
    import mctracker.cli as cli_mod
    from mctracker.scanner import CycleSummary

    async def fake_batched(db, targets, *, timeout, concurrency, use_srv, parse_errors, batch_size, on_progress, keep_results):
        async with FakeSLPServer() as fake:
            target = ServerTarget("127.0.0.1", fake.port, label=None)
            snapshot = StatusSnapshot(
                players_online=1,
                players_max=20,
                sample=(SamplePlayer("Bobycraft", BOBY),),
                version_name="1.20.4",
                motd="MOTD",
                latency_ms=4.0,
                source="test",
            )
            result = ScanResult(
                target=target,
                online=True,
                scanned_at=int(time.time()),
                resolved_host="127.0.0.1",
                resolved_port=fake.port,
                status=snapshot,
            )
            await db.record_scans([result])
            if on_progress is not None:
                await on_progress(1, len(targets), result)
        return CycleSummary(
            started_at=int(time.time()),
            finished_at=int(time.time()),
            total=len(targets),
            online=1,
            players_recorded=1,
            duration_seconds=0.1,
        )

    monkeypatch.setattr(cli_mod, "run_batched_cycle", fake_batched)
    r = runner.invoke(
        app,
        [
            "--db",
            str(db),
            "--servers",
            str(servers),
            "world",
            "Bobycraft",
            "--limit",
            "1",
            "--source",
            "ccl",
        ],
    )
    assert r.exit_code == 0, r.output
    assert "Mundo:" in r.output and "1 servidores consultados" in r.output
    assert "127.0.0.1" in r.output or "Bobycraft" in r.output
    _ = seed_db  # silencia el aviso de función no usada en algunos linters


def test_cli_world_sin_jugador_devuelve_2(tmp_path: Path):
    r = runner.invoke(
        app,
        ["--db", str(tmp_path / "m.db"), "--servers", str(tmp_path / "servers.txt"), "world"],
    )
    assert r.exit_code == 2
    assert "Indica al menos un nombre" in r.output


def test_settings_expone_discovered_path(tmp_path: Path):
    settings = Settings(db_path=tmp_path / "m.db", servers_path=tmp_path / "sub" / "servers.txt")
    assert settings.discovered_path == tmp_path / "sub" / "discovered.txt"
