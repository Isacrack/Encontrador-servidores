from mctracker.models import SamplePlayer, StatusSnapshot
from mctracker.normalize import (
    clean_player_name,
    is_uuid,
    normalize_uuid,
    sanitize_sample,
)

BOBY = "069a79f4-44e9-4726-a5be-fca90e38aaf5"
NIL = "00000000-0000-0000-0000-000000000000"


def test_normalize_uuid_con_y_sin_guiones_y_mayusculas():
    assert normalize_uuid(BOBY.upper()) == BOBY
    assert normalize_uuid(BOBY.replace("-", "")) == BOBY
    assert normalize_uuid(f"  {BOBY}  ") == BOBY


def test_normalize_uuid_invalido_o_nulo():
    assert normalize_uuid(NIL) is None
    assert normalize_uuid("no-es-un-uuid") is None
    assert normalize_uuid("") is None
    assert normalize_uuid(None) is None
    assert normalize_uuid(123) is None


def test_is_uuid():
    assert is_uuid(BOBY)
    assert is_uuid(BOBY.replace("-", "").upper())
    assert not is_uuid("Bobycraft")
    assert not is_uuid("")


def test_clean_player_name_descarta_basura():
    assert clean_player_name("Bobycraft") == "Bobycraft"
    assert clean_player_name("  Steve  ") == "Steve"
    assert clean_player_name("") is None
    assert clean_player_name("§6Compra rangos en miweb") is None  # códigos de color
    assert clean_player_name("x" * 100) is None
    assert clean_player_name(42) is None


def test_sanitize_sample_filtra_publicidad_y_duplicados():
    entries = [
        SamplePlayer("Bobycraft", BOBY),
        SamplePlayer("Bobycraft", BOBY),  # duplicado exacto
        SamplePlayer("§aAnuncio", "11111111-2222-3333-4444-555555555555"),
        SamplePlayer("SIN_UUID_PERO_VALIDO", None),
        SamplePlayer("uuid-nulo", NIL),
        SamplePlayer("uuid-roto", "xyz"),
        SamplePlayer("", BOBY),
    ]
    result = sanitize_sample(entries)
    assert [(p.name, p.uuid) for p in result] == [
        ("Bobycraft", BOBY),
        ("SIN_UUID_PERO_VALIDO", None),
    ]


def _snap(online: int, sample):
    return StatusSnapshot(players_online=online, players_max=100, sample=sample)


def test_sample_visible():
    assert _snap(3, (SamplePlayer("A", None),)).sample_visible is True
    assert _snap(0, ()).sample_visible is True  # vacío pero coherente con 0 jugadores
    assert _snap(0, None).sample_visible is True
    assert _snap(50, ()) .sample_visible is False  # anuncia 50 y no da nombres
    assert _snap(50, None).sample_visible is False


# --------------------------------------------------------------------------- #
# split_player_queries
# --------------------------------------------------------------------------- #
from mctracker.normalize import split_player_queries  # noqa: E402


def test_split_player_queries_varios_formatos():
    assert split_player_queries("Bobycraft") == ["Bobycraft"]
    assert split_player_queries("Bobycraft,Jugador2") == ["Bobycraft", "Jugador2"]
    assert split_player_queries("Bobycraft, Jugador2 ; Steve") == ["Bobycraft", "Jugador2", "Steve"]
    assert split_player_queries(["Bobycraft", "Jugador2"]) == ["Bobycraft", "Jugador2"]
    assert split_player_queries(["Bobycraft,Jugador2", "Steve"]) == ["Bobycraft", "Jugador2", "Steve"]
    assert split_player_queries("  A ,, B , A ") == ["A", "B"]  # dedupe sin distinguir mayúsculas
    assert split_player_queries(["A", "a"]) == ["A"]
    assert split_player_queries("") == []
    assert split_player_queries(None) == []
    assert split_player_queries(["  ", ","]) == []


def test_split_player_queries_preserva_orden_y_uuid():
    uuid = "069a79f4-44e9-4726-a5be-fca90e38aaf5"
    assert split_player_queries(f"Steve,{uuid},Bobycraft") == ["Steve", uuid, "Bobycraft"]
