from pathlib import Path

import pytest

from mctracker.models import DEFAULT_PORT
from mctracker.servers_file import (
    ServersFileError,
    load_servers_file,
    parse_server_line,
    parse_servers_text,
)


def test_linea_simple_usa_puerto_por_defecto():
    t = parse_server_line("mc.hypixel.net")
    assert t is not None
    assert (t.host, t.port, t.label) == ("mc.hypixel.net", DEFAULT_PORT, None)
    assert t.address == "mc.hypixel.net:25565"


def test_puerto_personalizado():
    t = parse_server_line("play.ejemplo.net:19132")
    assert t is not None
    assert (t.host, t.port) == ("play.ejemplo.net", 19132)


@pytest.mark.parametrize(
    "linea",
    [
        "Mi Servidor | play.ejemplo.net:25570",
        "play.ejemplo.net:25570 | Mi Servidor",
    ],
)
def test_etiqueta_en_cualquier_lado(linea):
    t = parse_server_line(linea)
    assert t is not None
    assert t.label == "Mi Servidor"
    assert (t.host, t.port) == ("play.ejemplo.net", 25570)


def test_etiqueta_con_direccion_sin_puerto():
    t = parse_server_line("play.ejemplo.net | Mi Servidor")
    assert t is not None and t.label == "Mi Servidor" and t.host == "play.ejemplo.net"


def test_comentario_al_final():
    t = parse_server_line("play.pika-network.net # servidor de prueba")
    assert t is not None and t.host == "play.pika-network.net" and t.label is None


def test_ipv6_con_y_sin_puerto():
    t = parse_server_line("[::1]:25570")
    assert t is not None and (t.host, t.port) == ("::1", 25570)
    t2 = parse_server_line("::1")
    assert t2 is not None and (t2.host, t2.port) == ("::1", 25565)


def test_lineas_vacias_y_comentarios_se_ignoran():
    assert parse_server_line("") is None
    assert parse_server_line("   ") is None
    assert parse_server_line("# comentario") is None
    assert parse_server_line("   # comentario indentado") is None


@pytest.mark.parametrize(
    "linea",
    [
        "host:abc",
        "host:0",
        "host:70000",
        "mal formado con espacios | tampoco vale",
        "solo etiqueta |",
        ":25565",
        "[::1",
    ],
)
def test_lineas_invalidas_lanzan_valueerror(linea):
    with pytest.raises(ValueError):
        parse_server_line(linea)


def test_parse_servers_text_recoge_errores_y_deduplica():
    text = """
    # cabecera
    uno.example
    UNO.example
    dos.example:25570 | Dos
    roto : : :
    tres.example # nota
    """
    targets, errors = parse_servers_text(text)
    assert [t.host for t in targets] == ["uno.example", "dos.example", "tres.example"]
    assert len(errors) == 1
    line_no, raw, message = errors[0]
    assert line_no == 6 and "roto" in raw and message


def test_etiqueta_simple_a_la_derecha_se_acepta():
    """'host | etiqueta' con un nombre simple se interpreta como etiqueta."""
    t = parse_server_line("play.ejemplo.net | Mi servidor")
    assert t is not None and t.host == "play.ejemplo.net" and t.label == "Mi servidor"


def test_load_servers_file_inexistente(tmp_path: Path):
    with pytest.raises(ServersFileError):
        load_servers_file(tmp_path / "no_existe.txt")


def test_load_servers_file_real(tmp_path: Path):
    p = tmp_path / "servers.txt"
    p.write_text("a.example\nB | b.example:25570\n", encoding="utf-8")
    targets, errors = load_servers_file(p)
    assert [t.address for t in targets] == ["a.example:25565", "b.example:25570"]
    assert targets[1].label == "B"
    assert errors == []
