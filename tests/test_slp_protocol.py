import asyncio
import json

import pytest

from mctracker.checker import check_server
from mctracker.models import ServerTarget
from mctracker.slp_raw import (
    SLPError,
    decode_varint,
    encode_varint,
    parse_status_json,
    raw_status,
)
from tests.slp_fakes import FakeSLPServer, status_payload


def test_varint_roundtrip():
    for value in [0, 1, 127, 128, 255, 25565, 2_000_000, 2**31 - 1]:
        encoded = encode_varint(value)
        assert decode_varint(encoded) == (value, len(encoded))


def test_varint_negativo():
    encoded = encode_varint(-1)
    assert encoded == b"\xff\xff\xff\xff\x0f"
    assert decode_varint(encoded) == (-1, 5)


def test_decode_varint_incompleto():
    with pytest.raises(SLPError):
        decode_varint(b"\x80\x80")


def test_parse_status_json_basico():
    payload = status_payload(online=2, maximum=20)
    snap = parse_status_json(payload)
    assert snap.players_online == 2 and snap.players_max == 20
    assert [p.name for p in snap.sample or ()] == ["Bobycraft", "Steve"]
    assert snap.version_name == "1.20.4"
    assert snap.motd == "Servidor de prueba"


def test_parse_status_json_sin_sample():
    payload = status_payload(online=50, maximum=100, include_sample=False)
    snap = parse_status_json(payload)
    assert snap.sample is None
    assert snap.sample_visible is False


def test_parse_status_json_sample_vacio_con_jugadores_es_lista_oculta():
    payload = status_payload(online=50, maximum=100, players=[])
    snap = parse_status_json(payload)
    assert snap.sample == ()
    assert snap.sample_visible is False


def test_parse_status_json_description_por_componentes():
    payload = status_payload(description={"text": "Hola ", "extra": [{"text": "mundo"}, "!"]})
    snap = parse_status_json(payload)
    assert snap.motd == "Hola mundo!"


def test_parse_status_json_muestra_usada_como_anuncio():
    payload = status_payload(
        online=100,
        maximum=1000,
        players=[
            {"name": "§6¡Visita nuestra tienda!", "id": "00000000-0000-0000-0000-000000000000"},
            {"name": "Bobycraft", "id": "069a79f4-44e9-4726-a5be-fca90e38aaf5"},
        ],
    )
    snap = parse_status_json(payload)
    # El anuncio se descarta, pero el jugador real se conserva.
    assert [p.name for p in snap.sample or ()] == ["Bobycraft"]


def test_parse_status_json_invalido():
    with pytest.raises(SLPError):
        parse_status_json(["no", "es", "dict"])
    with pytest.raises(SLPError):
        parse_status_json({"version": {"name": "1.20"}, "description": "x"})


async def test_raw_status_contra_servidor_falso():
    async with FakeSLPServer() as fake:
        snap = await raw_status("127.0.0.1", fake.port, handshake_host="play.ejemplo.net", handshake_port=25565, timeout=3)
    assert snap.players_online == 2
    assert snap.source == "raw"
    assert fake.handshakes == [("play.ejemplo.net", 25565, "ok")]
    assert snap.latency_ms is not None and snap.latency_ms >= 0


async def test_raw_status_servidor_cierra_sin_responder():
    async with FakeSLPServer() as fake:
        fake.fail_with("close")
        with pytest.raises(Exception):
            await raw_status("127.0.0.1", fake.port, handshake_host="127.0.0.1", handshake_port=fake.port, timeout=1)


async def test_raw_status_basura_no_json():
    async with FakeSLPServer() as fake:
        fake.fail_with("garbage")
        with pytest.raises(SLPError):
            await raw_status("127.0.0.1", fake.port, handshake_host="127.0.0.1", handshake_port=fake.port, timeout=1)


async def test_raw_status_timeout():
    async with FakeSLPServer() as fake:
        fake.fail_with("hang")
        with pytest.raises(asyncio.TimeoutError):
            await raw_status("127.0.0.1", fake.port, handshake_host="127.0.0.1", handshake_port=fake.port, timeout=0.3)


async def test_check_server_online_con_mcstatus():
    async with FakeSLPServer() as fake:
        result = await check_server(ServerTarget("127.0.0.1", fake.port), timeout=3, use_srv=False)
    assert result.online is True
    assert result.status is not None
    assert result.status.players_online == 2
    assert [p.name for p in result.status.sample or ()] == ["Bobycraft", "Steve"]
    assert result.error is None


async def test_check_server_puerto_cerrado():
    # Puerto 1 en loopback: nadie escucha -> conexión rechazada.
    result = await check_server(ServerTarget("127.0.0.1", 1), timeout=1, use_srv=False)
    assert result.online is False
    assert result.error_kind in {"refused", "timeout", "reset"}
    assert result.status is None


async def test_check_server_timeout_no_se_cuelga():
    async with FakeSLPServer() as fake:
        fake.fail_with("hang")
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await check_server(ServerTarget("127.0.0.1", fake.port), timeout=0.5, use_srv=False)
        elapsed = loop.time() - started
    assert result.online is False
    assert result.error_kind == "timeout"
    assert elapsed < 1.5


async def test_check_server_respuesta_no_json_se_reporta():
    async with FakeSLPServer() as fake:
        fake.fail_with("garbage")
        result = await check_server(ServerTarget("127.0.0.1", fake.port), timeout=2, use_srv=False)
    assert result.online is False
    assert result.error_kind == "protocol"


async def test_check_server_lista_oculta():
    payload = status_payload(online=42, maximum=100, include_sample=False)
    async with FakeSLPServer(payload) as fake:
        result = await check_server(ServerTarget("127.0.0.1", fake.port), timeout=3, use_srv=False)
    assert result.online is True
    assert result.status is not None
    assert result.status.sample is None
    assert result.status.sample_visible is False
    assert result.status.players_online == 42


async def test_check_server_nombre_local_usa_handshake_original(monkeypatch):
    """Un nombre de la LAN (p. ej. 'localhost') conecta al host real y el handshake lleva el nombre."""
    import socket

    real_getaddrinfo = socket.getaddrinfo

    async with FakeSLPServer() as fake:
        def fake_getaddrinfo(host, port, *args, **kwargs):
            if host == "mi-servidor.local":
                return real_getaddrinfo("127.0.0.1", fake.port, *args, **kwargs)
            return real_getaddrinfo(host, port, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        result = await check_server(ServerTarget("mi-servidor.local", fake.port), timeout=3, use_srv=False)

    assert result.online is True, result.error
    assert fake.handshakes and fake.handshakes[0][0] == "mi-servidor.local"
    assert result.resolved_host == "mi-servidor.local"


async def test_check_server_dominio_inexistente_falla_rapido():
    import time

    started = time.monotonic()
    # '.invalid' está reservado por la RFC 2606: nunca existe.
    result = await check_server(ServerTarget("no-existe-de-verdad.invalid", 25565), timeout=2.0, use_srv=False)
    elapsed = time.monotonic() - started
    assert result.online is False
    assert result.error_kind in {"dns", "timeout"}
    assert elapsed < 3.0


def test_json_serializable_para_la_web():
    payload = status_payload()
    snap = parse_status_json(payload)
    assert json.dumps([p.name for p in snap.sample or ()])
