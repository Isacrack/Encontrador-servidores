"""Limpieza y validación de nombres de jugador y UUIDs recibidos de los servidores."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .models import SamplePlayer

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_UUID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
NIL_UUID = "00000000-0000-0000-0000-000000000000"

#: Minecraft Java permite 3-16 caracteres [A-Za-z0-9_]; se acepta algo más de
#: margen (p. ej. jugadores de Bedrock vía Geyser, con prefijo "." o espacios).
MAX_NAME_LENGTH = 32


def normalize_uuid(value: object) -> str | None:
    """Normaliza un UUID a minúsculas con guiones.

    Devuelve ``None`` si el valor no es un UUID válido o si es el UUID nulo
    (habitual en las "listas de jugadores" falsas que usan algunos servidores
    para mostrar publicidad).
    """
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if _UUID_HEX_RE.match(text):
        text = f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"
    if not UUID_RE.match(text):
        return None
    if text == NIL_UUID:
        return None
    return text


def is_uuid(value: object) -> bool:
    """True si ``value`` es un UUID (con guiones o 32 hex)."""
    if not isinstance(value, str):
        return False
    text = value.strip().lower()
    return bool(UUID_RE.match(text) or _UUID_HEX_RE.match(text))


def clean_player_name(value: object) -> str | None:
    """Devuelve un nombre utilizable o ``None`` si parece publicidad/basura."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        return None
    if "\u00a7" in name:  # códigos de color de Minecraft (§)
        return None
    if any(ord(ch) < 32 for ch in name):
        return None
    return name


def sanitize_sample(entries: Sequence[SamplePlayer]) -> tuple[SamplePlayer, ...]:
    """Filtra entradas no jugables de ``players.sample``.

    - Descarta nombres vacíos, con códigos de color o absurdamente largos.
    - Descarta entradas cuyo UUID venga informado pero sea inválido o nulo
      (típico de muestras usadas como cartel publicitario).
    - Acepta entradas sin UUID (el nombre se usará como identidad).
    - Elimina duplicados dentro de la misma muestra.
    """
    result: list[SamplePlayer] = []
    seen: set[tuple[str | None, str]] = set()
    for entry in entries:
        name = clean_player_name(entry.name)
        if name is None:
            continue
        if entry.uuid is None:
            uuid: str | None = None
        else:
            uuid = normalize_uuid(entry.uuid)
            if uuid is None:
                continue  # UUID inválido o nulo -> publicidad / dato corrupto
        key = (uuid, name.lower())
        if key in seen:
            continue
        seen.add(key)
        result.append(SamplePlayer(name=name, uuid=uuid))
    return tuple(result)
