import time
from pathlib import Path

import pytest

from mctracker.database import Database
from mctracker.models import SamplePlayer, ScanResult, ServerTarget, StatusSnapshot

BOBY_UUID = "069a79f4-44e9-4726-a5be-fca90e38aaf5"
STEVE_UUID = "8667ba71-b85a-4004-af54-457a9734eed7"

#: Base de tiempos: los tests de "online_now" necesitan timestamps recientes
#: porque esa marca caduca si el último escaneo es viejo.
NOW = int(time.time()) - 86_400  # ayer: base para pruebas que no miran "online_now"
#: Base reciente (hace 10 min) para las pruebas de "conectado ahora": esa marca
#: caduca si el último escaneo del servidor es más viejo que DEFAULT_STALE_AFTER.
RECENT = int(time.time()) - 600


def result_online(
    host: str,
    port: int,
    ts: int,
    players: list[tuple[str, str | None]],
    *,
    online_count: int | None = None,
    sample_visible: bool = True,
    label: str | None = None,
) -> ScanResult:
    sample = tuple(SamplePlayer(name=n, uuid=u) for n, u in players)
    snapshot = StatusSnapshot(
        players_online=online_count if online_count is not None else len(players),
        players_max=100,
        sample=sample if sample_visible else None,
        version_name="1.20.4",
        motd="MOTD",
        latency_ms=12.5,
        source="test",
    )
    return ScanResult(
        target=ServerTarget(host=host, port=port, label=label),
        online=True,
        scanned_at=ts,
        resolved_host=host,
        resolved_port=port,
        status=snapshot,
    )


def result_offline(host: str, port: int, ts: int, error: str = "tiempo de espera agotado") -> ScanResult:
    return ScanResult(
        target=ServerTarget(host=host, port=port),
        online=False,
        scanned_at=ts,
        error=error,
        error_kind="timeout",
    )


@pytest.fixture
async def db(tmp_path: Path):
    database = await Database(tmp_path / "test.db").connect()
    try:
        yield database
    finally:
        await database.close()


async def test_esquema_tiene_las_tres_tablas(db: Database):
    rows = await db.conn.execute_fetchall(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
    )
    names = {r["name"] for r in rows}
    assert {"servers", "players", "sightings"} <= names


async def test_primer_escaneo_crea_servidor_jugadores_y_avistamientos(db: Database):
    outcome = await db.record_scan(
        result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID), ("Steve", STEVE_UUID)])
    )
    assert (outcome.players_recorded, outcome.new_sightings, outcome.updated_sightings) == (2, 2, 0)

    stats = await db.stats()
    assert stats["servers"] == 1
    assert stats["players"] == 2
    assert stats["sightings"] == 2

    player = await db.find_player("Bobycraft")
    assert len(player) == 1
    p = player[0]
    assert p.uuid == BOBY_UUID
    assert (p.first_seen, p.last_seen) == (NOW, NOW)
    assert len(p.sightings) == 1
    s = p.sightings[0]
    assert (s.address, s.first_seen, s.last_seen, s.visits) == ("mc.ejemplo.net:25565", NOW, NOW, 1)


async def test_segundo_escaneo_actualiza_last_seen_sin_duplicar(db: Database):
    await db.record_scan(
        result_online("mc.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID), ("Steve", STEVE_UUID)])
    )
    outcome = await db.record_scan(
        result_online("mc.ejemplo.net", 25565, RECENT + 120, [("Bobycraft", BOBY_UUID), ("Steve", STEVE_UUID)])
    )
    assert (outcome.new_sightings, outcome.updated_sightings) == (0, 2)

    rows = await db.conn.execute_fetchall("SELECT * FROM sightings")
    assert len(rows) == 2  # ni una fila más
    boby = await db.find_player("Bobycraft")
    s = boby[0].sightings[0]
    assert (s.first_seen, s.last_seen, s.visits) == (RECENT, RECENT + 120, 1)
    assert len(s.sessions) == 1
    assert (s.sessions[0].first_seen, s.sessions[0].last_seen) == (RECENT, RECENT + 120)
    assert s.online_now is True


async def test_jugador_ausente_y_luego_vuelve_abre_nueva_visita(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    # En el siguiente escaneo ya no está (sample visible con otro jugador)
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW + 120, [("Steve", STEVE_UUID)]))
    # Vuelve más tarde
    outcome = await db.record_scan(
        result_online("mc.ejemplo.net", 25565, NOW + 240, [("Bobycraft", BOBY_UUID)])
    )
    assert outcome.new_sightings == 1

    boby = (await db.find_player("Bobycraft"))[0]
    assert len(boby.sightings) == 1
    s = boby.sightings[0]
    assert s.visits == 2
    assert (s.first_seen, s.last_seen) == (NOW, NOW + 240)
    assert [(x.first_seen, x.last_seen) for x in s.sessions] == [(NOW, NOW), (NOW + 240, NOW + 240)]


async def test_servidor_con_lista_oculta_no_toca_avistamientos(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    outcome = await db.record_scan(
        result_online("mc.ejemplo.net", 25565, NOW + 120, [], online_count=80, sample_visible=False)
    )
    assert (outcome.sample_recorded, outcome.players_recorded) == (False, 0)

    boby = (await db.find_player("Bobycraft"))[0]
    s = boby.sightings[0]
    assert (s.last_seen, s.visits) == (NOW, 1)
    assert s.online_now is False  # el último escaneo no le vio

    servers = await db.list_servers()
    assert servers[0].last_online is True
    assert servers[0].sample_hidden is True
    assert servers[0].players_online == 80


async def test_sample_vacio_con_cero_jugadores_es_valido(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW + 120, [], online_count=0))
    servers = await db.list_servers()
    assert servers[0].sample_hidden is False
    boby = (await db.find_player("Bobycraft"))[0]
    assert boby.sightings[0].online_now is False


async def test_servidor_offline_se_registra(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(result_offline("mc.ejemplo.net", 25565, NOW + 120))
    servers = await db.list_servers()
    assert len(servers) == 1
    assert servers[0].last_online is False
    assert servers[0].last_error == "tiempo de espera agotado"
    assert servers[0].last_scan_at == NOW + 120


async def test_servidor_offline_desconocido_se_crea(db: Database):
    await db.record_scan(result_offline("caido.ejemplo.net", 25565, NOW))
    servers = await db.list_servers()
    assert len(servers) == 1 and servers[0].last_online is False
    assert await db.find_player("Bobycraft") == []


async def test_etiqueta_se_actualiza_en_servidores_existentes(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(
        result_online("mc.ejemplo.net", 25565, NOW + 120, [("Bobycraft", BOBY_UUID)], label="Mi Servidor")
    )
    servers = await db.list_servers()
    assert servers[0].label == "Mi Servidor"


async def test_jugador_sin_uuid_se_identifica_por_nombre(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", None)]))
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW + 120, [("Bobycraft", None)]))
    players = await db.list_players()
    assert len(players) == 1
    assert players[0]["name"] == "Bobycraft" and players[0]["uuid"] is None
    assert players[0]["visits"] == 1


async def test_jugador_sin_uuid_aprende_uuid_despues(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", None)]))
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW + 120, [("Bobycraft", BOBY_UUID)]))
    players = await db.list_players()
    assert len(players) == 1
    assert players[0]["uuid"] == BOBY_UUID


async def test_cambio_de_nombre_con_mismo_uuid(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW + 120, [("Bobycraft2", BOBY_UUID)]))
    players = await db.list_players()
    assert len(players) == 1
    assert players[0]["name"] == "Bobycraft2"
    assert players[0]["uuid"] == BOBY_UUID
    assert await db.find_player("Bobycraft") == []  # el nombre antiguo ya no existe
    assert len(await db.find_player("bobycraft2")) == 1  # búsqueda sin distinguir mayúsculas


async def test_mismo_jugador_en_varios_servidores(db: Database):
    await db.record_scan(result_online("uno.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(result_online("dos.ejemplo.net", 25570, RECENT + 120, [("Bobycraft", BOBY_UUID)]))
    boby = (await db.find_player("Bobycraft"))[0]
    assert {s.address for s in boby.sightings} == {"uno.ejemplo.net:25565", "dos.ejemplo.net:25570"}
    assert (boby.first_seen, boby.last_seen) == (RECENT, RECENT + 120)
    # En ambos servidores estaba presente en el último muestreo de cada uno.
    uno = next(s for s in boby.sightings if s.address.startswith("uno"))
    dos = next(s for s in boby.sightings if s.address.startswith("dos"))
    assert uno.online_now is True and dos.online_now is True


async def test_online_now_caduca_si_el_escaneo_es_viejo(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    boby = (await db.find_player("Bobycraft"))[0]
    assert boby.sightings[0].online_now is False
    sp = await db.server_players("mc.ejemplo.net:25565")
    assert sp[0]["online_now"] is False


async def test_hueco_largo_abre_visita_nueva(db: Database):
    """Si el servidor estuvo caído/sin escanear mucho tiempo, no se alarga la visita."""
    db.gap_limit = 3600
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    outcome = await db.record_scan(
        result_online("mc.ejemplo.net", 25565, (NOW + 7200), [("Bobycraft", BOBY_UUID)])
    )
    assert outcome.new_sightings == 1
    boby = (await db.find_player("Bobycraft"))[0]
    assert boby.sightings[0].visits == 2


async def test_servidor_caido_entre_escaneos_abre_visita_nueva(db: Database):
    """Aunque el hueco sea corto, un escaneo offline en medio rompe la continuidad."""
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(result_offline("mc.ejemplo.net", 25565, NOW + 120))
    outcome = await db.record_scan(
        result_online("mc.ejemplo.net", 25565, NOW + 240, [("Bobycraft", BOBY_UUID)])
    )
    assert outcome.new_sightings == 1


async def test_busqueda_por_uuid_y_parcial(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID), ("Steve", STEVE_UUID)]))
    assert [p.name for p in await db.find_player(BOBY_UUID)] == ["Bobycraft"]
    assert [p.name for p in await db.find_player(BOBY_UUID.upper())] == ["Bobycraft"]
    assert [p.name for p in await db.find_player("bob", partial=True)] == ["Bobycraft"]
    assert await db.find_player("bob", partial=False) == []
    assert {p.name for p in await db.find_player("STEVE")} == {"Steve"}


async def test_busqueda_parcial_escapa_comodines(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    assert await db.find_player("%", partial=True) == []
    assert await db.find_player("_", partial=True) == []


async def test_list_players_y_server_players(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID), ("Steve", STEVE_UUID)]))
    listed = await db.list_players(search="bob")
    assert [p["name"] for p in listed] == ["Bobycraft"]
    assert listed[0]["servers"] == 1 and listed[0]["visits"] == 1

    sp = await db.server_players("mc.ejemplo.net:25565")
    assert {p["name"] for p in sp} == {"Bobycraft", "Steve"}
    assert all(p["online_now"] for p in sp)
    assert await db.server_players("otro:25565") == []


async def test_datos_persisten_tras_reabrir(tmp_path: Path):
    path = tmp_path / "persist.db"
    async with Database(path) as db:
        await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    async with Database(path) as db2:
        boby = await db2.find_player("Bobycraft")
        assert len(boby) == 1 and boby[0].uuid == BOBY_UUID


async def test_escaneos_concurrentes_no_duplican(tmp_path: Path):
    import asyncio

    db = await Database(tmp_path / "concurrent.db").connect()
    try:
        results = [
            result_online("mc.ejemplo.net", 25565, (NOW + i), [("Bobycraft", BOBY_UUID)]) for i in range(5)
        ]
        await asyncio.gather(*(db.record_scan(r) for r in results))
        rows = await db.conn.execute_fetchall("SELECT COUNT(*) AS n FROM sightings")
        # Cada transacción ve el estado de la anterior; nunca se duplica el jugador.
        players = await db.list_players()
        assert len(players) == 1
        assert rows[0]["n"] >= 1
    finally:
        await db.close()


# --------------------------------------------------------------------------- #
# Búsqueda múltiple
# --------------------------------------------------------------------------- #
async def test_find_players_varios_terminos_y_no_encontrados(db: Database):
    await db.record_scan(
        result_online("uno.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID), ("Steve", STEVE_UUID)])
    )
    await db.record_scan(result_online("dos.ejemplo.net", 25570, RECENT + 60, [("Bobycraft", BOBY_UUID)]))

    entries = await db.find_players(["Bobycraft", "Nadie", "steve"])
    assert [e.query for e in entries] == ["Bobycraft", "Nadie", "steve"]
    assert [e.found for e in entries] == [True, False, True]

    boby = entries[0].players[0]
    assert boby.name == "Bobycraft" and boby.uuid == BOBY_UUID
    assert {s.address for s in boby.sightings} == {"uno.ejemplo.net:25565", "dos.ejemplo.net:25570"}
    assert boby.online_now is True  # está en el último muestreo de ambos servidores
    assert {s.address for s in boby.online_sightings} == {"uno.ejemplo.net:25565", "dos.ejemplo.net:25570"}
    assert boby.visits == 2

    steve = entries[2].players[0]
    assert steve.name == "Steve" and len(steve.sightings) == 1
    assert steve.online_now is True


async def test_find_players_parcial_puede_devolver_varios_por_termino(db: Database):
    await db.record_scan(
        result_online(
            "mc.ejemplo.net",
            25565,
            RECENT,
            [("Bobycraft", BOBY_UUID), ("Bobytwo", "11111111-2222-3333-4444-555555555555")],
        )
    )
    entries = await db.find_players(["bob"], partial=True)
    assert len(entries) == 1
    assert {p.name for p in entries[0].players} == {"Bobycraft", "Bobytwo"}
    assert entries[0].online_now is True


async def test_find_players_no_duplica_jugador_entre_terminos(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID)]))
    entries = await db.find_players(["Bobycraft", "bob"], partial=False)
    found = [p for e in entries for p in e.players]
    assert [p.name for p in found] == ["Bobycraft"]

    # Un término por UUID y otro por nombre que apuntan al mismo jugador
    entries = await db.find_players([BOBY_UUID, "Bobycraft"])
    assert [len(e.players) for e in entries] == [1, 0]
    assert entries[0].players[0].name == "Bobycraft"


async def test_find_players_uuid_y_terminos_repetidos(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID)]))
    # Término repetido (sin distinguir mayúsculas): se ignora
    entries = await db.find_players(["Bobycraft", "bobycraft", "BOBYCRAFT"])
    assert [e.query for e in entries] == ["Bobycraft"]
    assert entries[0].players[0].online_now is True

    # UUID y nombre apuntan al mismo jugador: no se duplica en los resultados
    entries = await db.find_players([BOBY_UUID, "Bobycraft"])
    assert [e.query for e in entries] == [BOBY_UUID, "Bobycraft"]
    assert entries[0].players[0].uuid == BOBY_UUID
    assert entries[1].players == []  # ya devuelto con el primer término


async def test_find_players_online_now_falso_si_escaneo_viejo(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, NOW, [("Bobycraft", BOBY_UUID)]))
    entries = await db.find_players(["Bobycraft"])
    player = entries[0].players[0]
    assert player.online_now is False
    assert player.online_sightings == []
    assert player.to_dict()["online_servers"] == []
    assert player.to_dict()["servers_count"] == 1


async def test_find_players_sin_terminos(db: Database):
    assert await db.find_players([]) == []
    assert await db.find_players(["", "  "]) == []


async def test_hidden_sample_servers(db: Database):
    await db.record_scan(result_online("visible.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(
        result_online("oculto.ejemplo.net", 25565, RECENT, [], online_count=50, sample_visible=False, label="Oculto")
    )
    hidden = await db.hidden_sample_servers()
    assert [h["address"] for h in hidden] == ["oculto.ejemplo.net:25565"]
    assert hidden[0]["label"] == "Oculto"
    assert hidden[0]["players_online"] == 50


async def test_to_dict_incluye_duracion_y_estado(db: Database):
    await db.record_scan(result_online("mc.ejemplo.net", 25565, RECENT, [("Bobycraft", BOBY_UUID)]))
    await db.record_scan(result_online("mc.ejemplo.net", 25565, RECENT + 60, [("Bobycraft", BOBY_UUID)]))
    player = (await db.find_player("Bobycraft"))[0]
    d = player.to_dict()
    assert d["total_seconds"] == 60
    assert d["visits"] == 1
    assert d["online_now"] is True
    assert d["online_servers"] == ["mc.ejemplo.net:25565"]
    assert d["servers_count"] == 1
    assert d["sightings"][0]["total_seconds"] == 60
