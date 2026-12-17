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
    is_global_ipv4,
    iter_full_ipv4,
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


def test_cli_world_avisa_de_servidores_con_lista_oculta(tmp_path: Path, monkeypatch):
    """Si los servidores consultados ocultan la lista, world lo explica (no un «no encontrado» seco)."""
    import mctracker.cli as cli_mod
    from mctracker.models import ScanResult, ServerTarget, StatusSnapshot
    from mctracker.scanner import CycleSummary

    db = tmp_path / "m.db"
    servers = tmp_path / "servers.txt"

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return _json_result(url, {"servers": [{"address": "mc.hypixel.net"}]})

    monkeypatch.setattr(catalog, "fetch", fake_fetch)

    async def fake_batched(db, targets, *, timeout, concurrency, use_srv, parse_errors, batch_size, on_progress, keep_results):
        await db.record_scan(
            ScanResult(
                target=ServerTarget("mc.hypixel.net", 25565, label="Hypixel"),
                online=True,
                scanned_at=int(__import__("time").time()),
                resolved_host="mc.hypixel.net",
                resolved_port=25565,
                status=StatusSnapshot(
                    players_online=27000, players_max=200000, sample=(), version_name="1.8/26.4", source="test"
                ),
            )
        )
        return CycleSummary(
            started_at=int(__import__("time").time()),
            finished_at=int(__import__("time").time()),
            total=len(targets),
            online=1,
            sample_hidden=1,
            duration_seconds=0.1,
        )

    monkeypatch.setattr(cli_mod, "run_batched_cycle", fake_batched)
    r = runner.invoke(
        app,
        ["--db", str(db), "--servers", str(servers), "world", "MiCuenta", "--source", "ccl"],
    )
    assert r.exit_code == 1, r.output
    flat = " ".join(r.output.split())
    assert "1 servidor(es) ocultan la lista de jugadores" in flat
    assert "Hypixel (mc.hypixel.net:25565)" in flat
    assert "no es un fallo de mctracker" in flat

    r = runner.invoke(
        app,
        ["--db", str(db), "--servers", str(servers), "world", "MiCuenta", "--source", "ccl", "--json"],
    )
    payload = json.loads(r.output[r.output.index("{") :])
    assert payload["world"]["servers_queried"] == 1
    assert [h["address"] for h in payload["hidden_sample_servers"]] == ["mc.hypixel.net:25565"]
    assert "no es un fallo de mctracker" in payload["hidden_sample_note"]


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


# --------------------------------------------------------------------------- #
# Escáneres globales (estilo slowstack): IPs numéricas, muestreo aleatorio,
# clave de API y barrido de todo el espacio IPv4
# --------------------------------------------------------------------------- #
def test_normalize_host_convierte_ip_entera_de_32_bits():
    # Los escáneres globales dan la IP como entero (a veces con signo)
    # 115.161.246.79 == 1939994191
    assert normalize_host(1939994191) == ("115.161.246.79", 25565)
    assert normalize_host(1939994191, 25570) == ("115.161.246.79", 25570)
    # entero con signo (int32 negativo): 0x80000000 -> 128.0.0.0 (rango público)
    assert normalize_host(-2147483648) == ("128.0.0.0", 25565)
    # rangos privados siguen descartándose aunque vengan como entero
    assert normalize_host(2130706433) is None  # 127.0.0.1


def test_fuente_aleatoria_recolecta_hasta_el_limit_sin_repetir(monkeypatch):
    """Cornbread/MineScan devuelven una muestra distinta en cada llamada."""
    source = resolve_source("cornbread")
    calls = {"n": 0}

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        calls["n"] += 1
        base = 167772160  # 10.x.x.x privada: se descarta
        # IPs públicas: 1.0.0.(n) y repetimos una para probar el deduplicado
        # 3 IPs públicas nuevas por llamada + una privada que se descarta
        items = [
            {"ip": 1 * (1 << 24) + calls["n"] * 10 + k, "port": 25565, "description": f"S{calls['n']}-{k}"}
            for k in range(3)
        ] + [{"ip": base, "port": 25565, "description": "privada"}]
        return _json_result(url, {"data": items})

    entries, stats = source.collect(limit=5, fetch_fn=fake_fetch, sleep=lambda *_: None)
    assert len(entries) == 5
    assert stats.valid == 5
    assert calls["n"] == 2  # 3 nuevas por llamada: hacen falta 2 para llegar a 5
    assert [e.address for e in entries] == [
        "1.0.0.10:25565", "1.0.0.11:25565", "1.0.0.12:25565", "1.0.0.20:25565", "1.0.0.21:25565"
    ]


def test_fuente_slowstack_sin_clave_se_onmite_con_aviso(monkeypatch):
    monkeypatch.delenv("MCTRACKER_SLOWSTACK_KEY", raising=False)
    source = resolve_source("slowstack")
    entries, stats = source.collect()
    assert entries == []
    assert stats.skipped is True
    assert "MCTRACKER_SLOWSTACK_KEY" in stats.note


def test_fuente_slowstack_con_clave_usa_authorization(monkeypatch):
    monkeypatch.setenv("MCTRACKER_SLOWSTACK_KEY", "secreto123")
    source = resolve_source("slowstack")
    seen: dict[str, Any] = {}

    def fake_fetch(url: str, timeout: float = 0, headers=None, **_: Any) -> HttpResult:
        seen["headers"] = headers
        return _json_result(url, {"data": [{"ipAddress": 1 * (1 << 24) + 7, "port": 25565}], "meta": {"hasMore": False}})

    entries, stats = source.collect(limit=1, fetch_fn=fake_fetch, sleep=lambda *_: None)
    assert stats.skipped is False and stats.error is None
    assert seen["headers"] == {"Authorization": "Bearer secreto123"}
    assert [e.address for e in entries] == ["1.0.0.7:25565"]


def test_fuente_con_mas_paginas_sigue_mientras_more_diga_que_hay():
    source = resolve_source("slowstack")
    monkeypatch_env = {"MCTRACKER_SLOWSTACK_KEY": "k"}
    import os

    old = os.environ.get("MCTRACKER_SLOWSTACK_KEY")
    os.environ["MCTRACKER_SLOWSTACK_KEY"] = "k"
    try:
        state = {"page": 0}

        def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
            state["page"] += 1
            n = state["page"]
            ip = 1 * (1 << 24) + n
            return _json_result(url, {"data": [{"ipAddress": ip, "port": 25565}], "meta": {"hasMore": n < 3}})

        entries, stats = source.collect(limit=10, fetch_fn=fake_fetch, sleep=lambda *_: None)
    finally:
        if old is None:
            os.environ.pop("MCTRACKER_SLOWSTACK_KEY", None)
        else:
            os.environ["MCTRACKER_SLOWSTACK_KEY"] = old
    assert [e.host for e in entries] == ["1.0.0.1", "1.0.0.2", "1.0.0.3"]
    assert stats.pages == 3
    _ = monkeypatch_env


def test_grupo_scanners_y_alias_de_escaneres():
    scanners = source_ids_argument("scanners")
    assert scanners == ["cornbread", "minescan", "slowstack", "breakblocks", "mcscans"]
    todos = source_ids_argument("all")
    assert scanners[0] in todos and "msl" in todos
    assert resolve_source("minescan.xyz").id == "minescan"
    assert resolve_source("breakblocks.com").id == "breakblocks"


def test_barrido_ipv4_completo_excluye_redes_privadas_y_respeta_limit():
    import ipaddress

    assert is_global_ipv4(ipaddress.IPv4Address("1.0.0.1")) is True
    assert is_global_ipv4(ipaddress.IPv4Address("192.168.1.1")) is False
    assert is_global_ipv4(ipaddress.IPv4Address("127.0.0.1")) is False
    assert is_global_ipv4(ipaddress.IPv4Address("224.0.0.1")) is False

    first5 = list(iter_full_ipv4(limit=5))
    assert [e.address for e in first5] == [
        "1.0.0.0:25565",
        "1.0.0.1:25565",
        "1.0.0.2:25565",
        "1.0.0.3:25565",
        "1.0.0.4:25565",
    ]
    # Al entrar en 10.0.0.0/8 (privada) la salta y sigue en 11.0.0.0
    after_private = list(iter_full_ipv4(limit=2, first=10 * (1 << 24)))
    assert [e.host for e in after_private] == ["11.0.0.0", "11.0.0.1"]
    # Con puerto personalizado
    assert list(iter_full_ipv4(limit=1, port=25570))[0].port == 25570


def test_download_catalog_combina_escaneres_globales_simulados(tmp_path: Path, monkeypatch):
    """discover con --source scanners usa las APIs de los escáneres (simuladas)."""
    from mctracker import catalog as catalog_mod

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        if "cornbread2100" in url:
            return _json_result(url, {"data": [{"ip": 1 * (1 << 24) + 5, "port": 25565}]})
        if "minescan.xyz" in url:
            return _json_result(url, {"servers": [{"serverip": "play.minescan.test", "port": 25570}]})
        if "breakblocks" in url:
            return _json_result(url, {"results": [{"ip": "play.bb.test", "port": 25565}]})
        if "mcscans" in url:
            return _json_result(url, {"servers": [{"hostname": "play.mcscans.test", "port": 25565}], "totalPages": 1})
        return _json_result(url, {"data": [], "meta": {"hasMore": False}})

    monkeypatch.setattr(catalog_mod, "fetch", fake_fetch)
    report = discovery.download_catalog("cornbread,minescan,breakblocks,mcscans")
    addrs = [e.address for e in report.entries]
    assert "1.0.0.5:25565" in addrs
    assert "play.minescan.test:25570" in addrs
    assert "play.bb.test:25565" in addrs
    assert "play.mcscans.test:25565" in addrs
    # slowstack sin clave queda omitida (no es un error)
    report2 = discovery.download_catalog("slowstack")
    skipped = [s for s in report2.stats if s.skipped]
    assert len(skipped) == 1 and report2.entries == [] and report2.errors == []


def test_cli_discover_full_genera_ipv4_publicas(tmp_path: Path):
    db = tmp_path / "m.db"
    servers = tmp_path / "servers.txt"
    r = runner.invoke(
        app,
        [
            "--db", str(db),
            "--servers", str(servers),
            "discover",
            "--source", "ccl",
            "--full",
            "--limit", "4",
            "--json",
        ],
    )
    assert r.exit_code == 0, r.output
    out = (tmp_path / "discovered.txt").read_text(encoding="utf-8")
    assert "1.0.0.0:25565" in out and "1.0.0.3:25565" in out
    payload = json.loads(r.output[r.output.index("{") :])
    assert payload["total"] == 4


# --------------------------------------------------------------------------- #
# 0.9.0: fuentes nuevas, respuestas raras, TLS caducado y versión moderna
# --------------------------------------------------------------------------- #
def test_fuente_minehut_usa_el_nombre_como_subdominio():
    """Minehut: cada servidor es <nombre>.minehut.gg (una sola llamada a la API)."""
    source = resolve_source("minehut")
    calls: list[str] = []

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        calls.append(url)
        return _json_result(
            url,
            {
                "servers": [
                    {"name": "TechMines", "motd": "BOX PVP", "maxPlayers": 500},
                    {"name": "unstablegamz"},
                    {"name": "ya.con.punto.net"},
                    {"name": "con espacio"},
                    {"name": "Malo!", "port": 25565},
                ],
                "total_servers": 5,
            },
        )

    entries, stats = source.collect(fetch_fn=fake_fetch, sleep=lambda *_: None)
    assert stats.error is None
    assert len(calls) == 1  # la API devuelve todos los públicos de una vez
    assert [e.address for e in entries] == [
        "techmines.minehut.gg:25565",
        "unstablegamz.minehut.gg:25565",
        "ya.con.punto.net:25565",
    ]
    assert source.host_suffix == ".minehut.gg"
    assert source_ids_argument("hosting") == ["minehut"]
    assert "minehut" in source_ids_argument("all")


def test_fuente_breakblocks_lee_address_y_pagina_por_displayed():
    """BreakBlocks devuelve «address» (no «ip») y no trae totalPages."""
    source = resolve_source("breakblocks")
    pages = {"n": 0}

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        pages["n"] += 1
        n = pages["n"]
        return _json_result(
            url,
            {
                "displayed": 2,
                "total": 6,
                "results": [
                    {"address": f"178.33.226.{n}", "port": 25565, "version": "Paper 1.21.11"},
                    {"address": f"play.bb{n}.test", "port": 25570},
                ],
            },
        )

    entries, stats = source.collect(limit=10, fetch_fn=fake_fetch, sleep=lambda *_: None)
    assert stats.error is None
    assert [e.address for e in entries] == [
        "178.33.226.1:25565",
        "play.bb1.test:25570",
        "178.33.226.2:25565",
        "play.bb2.test:25570",
        "178.33.226.3:25565",
        "play.bb3.test:25570",
    ]
    assert stats.pages == 3


def test_fuente_minescan_tolera_texto_y_avisa():
    """MineScan devuelve «minescan is dead :(»: aviso con texto, no error críptico."""
    source = resolve_source("minescan")
    assert source.tolerate_text is True

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return HttpResult(status=200, url=url, body=b"minescan is dead :(")

    entries, stats = source.collect(limit=10, fetch_fn=fake_fetch, sleep=lambda *_: None)
    assert entries == []
    assert "respuesta no JSON" in (stats.error or "")
    assert "minescan is dead" in (stats.error or "")


def test_fuente_tolera_texto_con_direcciones():
    """Si una API caída devuelve HTML con host:puerto, se aprovechan igual."""

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return HttpResult(
            status=200,
            url=url,
            body=b"<html><body>play.caido.net:25570 y mc.otro.org</body></html>",
        )

    src = CatalogSource(
        id="texto",
        name="Texto",
        url=lambda page, per: "https://api.test/servers",
        items=lambda data: data.get("servers"),
        pages=lambda data: 1,
        entry_fields=lambda row: (row.get("host"), row.get("port", 25565), None),
        tolerate_text=True,
        max_pages=1,
    )
    entries, stats = src.collect(fetch_fn=fake_fetch)
    assert stats.error is None
    assert [e.address for e in entries] == ["play.caido.net:25570", "mc.otro.org:25565"]


def test_fuente_ccl_prueba_master_y_main():
    """El catálogo CCL vive en la rama master; main queda como alternativa."""
    source = resolve_source("ccl")
    first = source.url(1, 10)
    assert "/master/" in first
    assert any("/main/" in alt(1, 10) for alt in source.extra_urls)

    tried: list[str] = []

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        tried.append(url)
        if "/master/" in url:
            raise HttpError(f"HTTP 404 en {url}")
        return _json_result(url, {"servers": [{"address": "play.mundo.net:25565"}]})

    entries, stats = source.collect(fetch_fn=fake_fetch)
    assert stats.error is None
    assert len(tried) == 2
    assert [e.address for e in entries] == ["play.mundo.net:25565"]


def test_fuente_con_lista_json_directa_y_anidada():
    """Respuestas con forma distinta (lista suelta, data.servers…)."""
    src = CatalogSource(
        id="rara",
        name="Rara",
        url=lambda page, per: "https://api.test/rara",
        items=lambda data: data.get("servers"),
        pages=lambda data: 1,
        entry_fields=lambda row: (row.get("host") or row.get("serverIp"), row.get("port", 25565), None),
        max_pages=1,
    )

    def list_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return _json_result(url, [{"host": "lista.suelta.net"}])

    entries, stats = src.collect(fetch_fn=list_fetch)
    assert [e.address for e in entries] == ["lista.suelta.net:25565"] and stats.error is None

    def nested_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return _json_result(url, {"data": {"servers": [{"serverIp": "anidado.net"}]}})

    entries2, stats2 = src.collect(fetch_fn=nested_fetch)
    assert [e.address for e in entries2] == ["anidado.net:25565"] and stats2.error is None


def test_fuente_paginada_avisa_si_hay_mas_paginas():
    """Si el tope de páginas corta un catálogo más largo, se marca «hay más»."""

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        page = int(url.rsplit("page=", 1)[1])
        return _json_result(url, {"items": [{"host": f"mc{page}.test.net"}], "pages": 5})

    entries, stats = _fake_source(max_pages=2).collect(fetch_fn=fake_fetch)
    assert len(entries) == 2
    assert stats.truncated is True

    complete, stats2 = _fake_source(max_pages=10).collect(fetch_fn=fake_fetch)
    assert len(complete) == 5 and stats2.truncated is False


# --------------------------------------------------------------------------- #
# TLS caducado (opt-in, nunca en silencio)
# --------------------------------------------------------------------------- #
def test_tls_caducado_solo_se_acepta_en_lecturas_publicas(monkeypatch):
    import ssl
    import urllib.error

    assert httpclient.is_cert_error(ssl.SSLCertVerificationError("certificate has expired"))
    assert httpclient.is_cert_error(urllib.error.URLError("CERTIFICATE_VERIFY_FAILED: certificate has expired"))
    assert not httpclient.is_cert_error(OSError("conexión rechazada"))

    monkeypatch.delenv("MCTRACKER_TLS_INSECURE", raising=False)
    monkeypatch.delenv("MCTRACKER_TLS_STRICT", raising=False)
    assert httpclient.insecure_tls_enabled() is False
    assert httpclient.strict_tls_enabled() is False
    monkeypatch.setenv("MCTRACKER_TLS_INSECURE", "1")
    assert httpclient.insecure_tls_enabled() is True
    monkeypatch.setenv("MCTRACKER_TLS_STRICT", "sí")
    assert httpclient.strict_tls_enabled() is True

    ctx = httpclient._ssl_context(True)
    assert ctx.verify_mode == ssl.CERT_NONE and ctx.check_hostname is False
    monkeypatch.delenv("MCTRACKER_TLS_INSECURE", raising=False)
    strict = httpclient._ssl_context(False)
    assert strict.verify_mode == ssl.CERT_REQUIRED


def test_fetch_reintenta_sin_verificar_solo_si_no_hay_credenciales(monkeypatch):
    import urllib.error

    monkeypatch.delenv("MCTRACKER_TLS_STRICT", raising=False)
    monkeypatch.delenv("MCTRACKER_TLS_INSECURE", raising=False)
    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_: object):
            return False

        def read(self, _n: int = -1) -> bytes:
            return b'{"ok": true}'

    class FakeCtx:
        def __init__(self, insecure: bool) -> None:
            self.insecure = insecure

    class FakeOpener:
        def __init__(self, insecure: bool) -> None:
            self.insecure = insecure

        def open(self, _request: Any, timeout: float = 0) -> FakeResponse:
            if not self.insecure:
                raise urllib.error.URLError("CERTIFICATE_VERIFY_FAILED certificate has expired")
            return FakeResponse()

    flags: list[bool] = []

    def fake_ssl_context(insecure: bool = False) -> FakeCtx:
        flags.append(insecure)
        return FakeCtx(insecure)

    def fake_build_opener(*handlers: Any, **_: Any) -> FakeOpener:
        ctx = getattr(handlers[0], "_context", None)
        return FakeOpener(bool(getattr(ctx, "insecure", False)))

    monkeypatch.setattr(httpclient, "_ssl_context", fake_ssl_context)
    monkeypatch.setattr(httpclient.urllib.request, "build_opener", fake_build_opener)

    result = httpclient.fetch("https://caducado.test/servers", retries=0)
    assert result.insecure is True
    assert flags == [False, True]  # primero verifica, luego acepta el caducado
    assert result.json() == {"ok": True}

    # Con cabeceras propias (credenciales) NO se acepta el certificado caducado.
    flags.clear()
    with pytest.raises(HttpError):
        httpclient.fetch("https://caducado.test/servers", retries=0, headers={"Authorization": "Bearer x"})
    assert flags == [False]  # una sola tentativa, siempre verificando


def test_fetch_no_acepta_caducado_con_modo_estricto(monkeypatch):
    import urllib.error

    monkeypatch.setenv("MCTRACKER_TLS_STRICT", "1")
    monkeypatch.delenv("MCTRACKER_TLS_INSECURE", raising=False)

    class FailingOpener:
        def open(self, _request: Any, timeout: float = 0) -> Any:
            raise urllib.error.URLError("CERTIFICATE_VERIFY_FAILED certificate has expired")

    monkeypatch.setattr(httpclient.urllib.request, "build_opener", lambda *a, **_: FailingOpener())
    with pytest.raises(HttpError):
        httpclient.fetch("https://caducado.test/servers", retries=0)


# --------------------------------------------------------------------------- #
# Versión moderna (Minecraft 26.4 = protocolo 778) y recuento del mundo
# --------------------------------------------------------------------------- #
def test_protocolo_moderno_de_minecraft():
    from mctracker import checker, slp_raw

    assert checker.PROTOCOL_VERSION == 778
    assert slp_raw.DEFAULT_PROTOCOL_VERSION == 778
    packet = slp_raw._handshake_packet("play.ejemplo.net", 25565, slp_raw.DEFAULT_PROTOCOL_VERSION)
    _length, pos = slp_raw.decode_varint(packet, 0)  # longitud del paquete
    packet_id, pos = slp_raw.decode_varint(packet, pos)
    proto, _pos = slp_raw.decode_varint(packet, pos)
    assert packet_id == 0
    assert proto == 778


async def test_run_batched_cycle_cuenta_online_y_offline_sin_guardar_resultados(tmp_path: Path):
    from mctracker.models import ServerTarget

    db_path = tmp_path / "contar.db"
    async with FakeSLPServer() as ok, FakeSLPServer() as ok2:
        targets = [
            ServerTarget("127.0.0.1", ok.port),
            ServerTarget("127.0.0.1", ok2.port),
            ServerTarget("127.0.0.1", 1),
        ]
        async with Database(db_path) as db:
            summary = await run_batched_cycle(
                db,
                targets,
                timeout=1.0,
                concurrency=3,
                use_srv=False,
                parse_errors=[],
                batch_size=2,
                on_progress=None,
                keep_results=False,
            )
    assert summary.results == []
    assert summary.online == 2
    assert summary.offline == 1
    assert summary.sample_hidden == 0


def test_cli_world_json_incluye_online_y_offline(tmp_path: Path, monkeypatch):
    """El resumen del mundo (texto y JSON) refleja online/offline reales."""
    import mctracker.cli as cli_mod
    from mctracker.scanner import CycleSummary

    db = tmp_path / "m.db"
    servers = tmp_path / "servers.txt"

    def fake_fetch(url: str, timeout: float = 0, **_: Any) -> HttpResult:
        return _json_result(url, {"servers": [{"address": f"play.sim{i}.net"} for i in range(4)]})

    monkeypatch.setattr(catalog, "fetch", fake_fetch)

    async def fake_batched(db, targets, *, timeout, concurrency, use_srv, parse_errors, batch_size, on_progress, keep_results):
        summary = CycleSummary(
            started_at=int(__import__("time").time()),
            finished_at=int(__import__("time").time()),
            total=len(targets),
            online=1,
            offline=3,
            duration_seconds=0.2,
        )
        return summary

    monkeypatch.setattr(cli_mod, "run_batched_cycle", fake_batched)
    r = runner.invoke(
        app,
        ["--db", str(db), "--servers", str(servers), "world", "Bobycraft", "--source", "ccl"],
    )
    assert "Mundo:" in r.output and "1 online" in r.output and "3 offline" in r.output, r.output
    assert "0 online" not in r.output

    r2 = runner.invoke(
        app,
        ["--db", str(db), "--servers", str(servers), "world", "Bobycraft", "--source", "ccl", "--json"],
    )
    payload = json.loads(r2.output[r2.output.index("{") :])
    assert payload["world"]["online"] == 1
    assert payload["world"]["offline"] == 3
    assert payload["world"]["servers_queried"] == 4
