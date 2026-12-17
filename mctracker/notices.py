"""Avisos compartidos (CLI, web y API) sobre servidores que ocultan la lista de jugadores.

Algunos servidores grandes (Hypixel, CubeCraft…) responden al Server List Ping con
``players.online``, pero sin ``players.sample``: no publican quién está dentro. En
esos casos mctracker no puede ver nombres, así que en vez de dejar un «no
encontrado» a medias se explica claramente por qué y qué sí funciona.
"""

from __future__ import annotations

from typing import Any, Sequence

#: Cuántas direcciones se enumeran como máximo en un aviso (el resto se resume).
MAX_HIDDEN_LISTING = 8

#: Explicación de por qué en esos servidores no aparecen nombres.
HIDDEN_SAMPLE_EXPLANATION = (
    "Los servidores grandes (Hypixel, CubeCraft…) ocultan la lista de jugadores a "
    "propósito: responden al ping y dicen cuánta gente hay, pero no quién está dentro. "
    "Ahí no se pueden ver nombres por Server List Ping (no es un fallo de mctracker); "
    "para encontrar a alguien por nombre hace falta un servidor que publique la lista "
    "(vanilla, comunidad pequeña o mediana, Minehut o uno propio)."
)

#: Recordatorio corto cuando no se encontró a nadie y no hay servidores con lista oculta.
GENERIC_HIDDEN_HINT = (
    "Nota: los servidores grandes (Hypixel, CubeCraft…) ocultan la lista de jugadores a "
    "propósito: el ping dice cuánta gente hay, pero no sus nombres. Si buscabas ahí, por "
    "Server List Ping no se pueden ver; compruébalo con «mctracker check mc.hypixel.net»."
)


def hidden_addresses(
    hidden_servers: Sequence[dict[str, Any]], *, limit: int = MAX_HIDDEN_LISTING
) -> tuple[str, int]:
    """Enumera las direcciones de ``hidden_servers``.

    Devuelve ``(texto, restantes)``: las primeras ``limit`` direcciones (con su
    etiqueta si la tienen) y cuántas se han quedado fuera.
    """
    names: list[str] = []
    for server in list(hidden_servers)[: max(0, limit)]:
        label = str(server.get("label") or "").strip()
        address = str(server.get("address") or "").strip()
        if label and address:
            names.append(f"{label} ({address})")
        elif label or address:
            names.append(label or address)
    rest = max(0, len(hidden_servers) - len(names))
    return ", ".join(n for n in names if n), rest


def hidden_sample_note(
    hidden_servers: Sequence[dict[str, Any]], *, limit: int = MAX_HIDDEN_LISTING
) -> str | None:
    """Aviso completo en texto plano si hay servidores con la lista oculta.

    Devuelve ``None`` si la lista está vacía. La enumeración se recorta a ``limit``
    direcciones (útil tras un ``world`` con miles de servidores): el resto se
    resume como «y N más».
    """
    if not hidden_servers:
        return None
    listed, rest = hidden_addresses(hidden_servers, limit=limit)
    if listed and rest:
        listed = f"{listed} y {rest} más"
    detail = f" ({listed})" if listed else ""
    return (
        f"{len(hidden_servers)} servidor(es) ocultan la lista de jugadores{detail}: en ellos "
        f"no se puede confirmar si alguien está conectado. {HIDDEN_SAMPLE_EXPLANATION}"
    )
