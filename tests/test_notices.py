"""Pruebas de los avisos sobre servidores que ocultan la lista de jugadores."""

from mctracker.notices import (
    GENERIC_HIDDEN_HINT,
    HIDDEN_SAMPLE_EXPLANATION,
    MAX_HIDDEN_LISTING,
    hidden_addresses,
    hidden_sample_note,
)


def test_hidden_sample_note_sin_servidores_es_none():
    assert hidden_sample_note([]) is None
    assert hidden_sample_note(None) is None  # type: ignore[arg-type]


def test_hidden_sample_note_incluye_etiqueta_direccion_y_explicacion():
    note = hidden_sample_note(
        [{"address": "mc.hypixel.net:25565", "label": "Hypixel", "players_online": 27000}]
    )
    assert note is not None
    assert "1 servidor(es) ocultan la lista de jugadores" in note
    assert "Hypixel (mc.hypixel.net:25565)" in note
    assert "no se puede confirmar si alguien está conectado" in note
    assert "Hypixel, CubeCraft" in note
    assert HIDDEN_SAMPLE_EXPLANATION in note


def test_hidden_sample_note_recorta_listas_largas():
    servers = [
        {"address": f"play.servidor{i}.net:25565", "label": None} for i in range(MAX_HIDDEN_LISTING + 5)
    ]
    note = hidden_sample_note(servers)
    assert note is not None
    assert f"{len(servers)} servidor(es)" in note
    assert "play.servidor0.net:25565" in note
    assert f"play.servidor{MAX_HIDDEN_LISTING}.net:25565" not in note
    assert "y 5 más" in note


def test_hidden_addresses_usa_etiqueta_o_direccion():
    listed, rest = hidden_addresses(
        [
            {"address": "a.net:25565", "label": "A"},
            {"address": "b.net:25565", "label": None},
            {"address": "c.net:25565", "label": "C"},
        ],
        limit=2,
    )
    assert listed == "A (a.net:25565), b.net:25565"
    assert rest == 1


def test_aviso_generico_menciona_hypixel_y_el_comando_check():
    assert "Hypixel" in GENERIC_HIDDEN_HINT
    assert "mctracker check" in GENERIC_HIDDEN_HINT
    assert "ocultan la lista" in GENERIC_HIDDEN_HINT
