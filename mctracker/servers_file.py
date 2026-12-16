"""Lectura y validación del archivo ``servers.txt``."""

from __future__ import annotations

from pathlib import Path

from .models import DEFAULT_PORT, ServerTarget


class ServersFileError(Exception):
    """El archivo de servidores no existe o no es legible."""


def parse_server_line(raw_line: str, line_no: int | None = None) -> ServerTarget | None:
    """Convierte una línea en un :class:`ServerTarget`.

    Formatos aceptados::

        mc.hypixel.net
        mc.hypixel.net:25565
        play.ejemplo.net:19132   # puerto personalizado
        192.168.1.50:25565
        [::1]:25565               # IPv6 con puerto
        ::1                       # IPv6 sin puerto (25565)
        play.ejemplo.net | Mi servidor        # etiqueta opcional (a la derecha)
        Mi servidor | play.ejemplo.net:25570  # etiqueta opcional (a la izquierda)

    Las líneas vacías y las que empiezan por ``#`` se ignoran (devuelve ``None``).
    Lanza :class:`ValueError` si la línea no es válida.
    """
    line = raw_line.strip()
    if not line or line.startswith("#"):
        return None

    label: str | None = None
    if "|" in line:
        left, right = (part.strip() for part in line.split("|", 1))
        if not left or not right:
            raise ValueError("formato 'dirección | etiqueta' incompleto")
        # ¿Cuál de los dos lados es la dirección? Se admiten ambos órdenes
        # ("dirección | etiqueta" y "etiqueta | dirección"); si los dos podrían
        # ser direcciones, gana el que más "pinta de dirección" tenga.
        left_score = _looks_like_address(left)
        right_score = _looks_like_address(right)
        if left_score is None and right_score is None:
            raise ValueError(f"ninguno de los dos lados es una dirección válida: {left!r} | {right!r}")
        if left_score is not None and right_score is not None:
            if right_score > left_score:
                label, line = left, right
            else:
                line, label = left, right
        elif left_score is not None:
            line, label = left, right
        else:
            label, line = left, right

    # Comentario al final de la línea: "host  # nota"
    if "#" in line:
        line = line.split("#", 1)[0].strip()
        if not line:
            return None

    host, port = _split_host_port(line)
    if port < 1 or port > 65535:
        raise ValueError(f"puerto fuera de rango: {port}")
    if not host or any(ch.isspace() for ch in host):
        raise ValueError(f"host inválido: {host!r}")

    return ServerTarget(host=host, port=port, label=label, line_no=line_no)


def _looks_like_address(value: str) -> int | None:
    """Puntúa cuánto se parece ``value`` a una dirección (``None`` si no lo es).

    Se usa para decidir qué lado de ``a | b`` es la dirección y cuál la etiqueta.
    """
    try:
        host, port = _split_host_port(value)
    except ValueError:
        return None
    if not host or port < 1 or port > 65535 or any(ch.isspace() for ch in host):
        return None

    score = 0
    if ":" in value:  # puerto explícito (una etiqueta no suele llevarlo)
        score += 4
    try:
        import ipaddress

        ipaddress.ip_address(host)
        score += 4  # es una IP literal
    except ValueError:
        if "." in host:
            score += 2  # parece un dominio
        else:
            score += 1  # nombre simple
    return score


def _split_host_port(value: str) -> tuple[str, int]:
    """Separa ``host[:puerto]`` respetando direcciones IPv6 entre corchetes."""
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            raise ValueError(f"falta ']' en la dirección IPv6: {value!r}")
        host = value[1:end]
        rest = value[end + 1 :]
        if not rest:
            return host, DEFAULT_PORT
        if not rest.startswith(":"):
            raise ValueError(f"dirección inválida: {value!r}")
        return host, _parse_port(rest[1:], value)

    if value.count(":") == 0:
        return value, DEFAULT_PORT
    if value.count(":") == 1:
        host, port_text = value.rsplit(":", 1)
        if not host:
            raise ValueError(f"falta el host en: {value!r}")
        return host, _parse_port(port_text, value)

    # Varios ':' sin corchetes -> IPv6 sin puerto
    try:
        import ipaddress

        ipaddress.IPv6Address(value)
    except ValueError as exc:  # pragma: no cover - mensaje de error
        raise ValueError(f"dirección inválida (usa [ipv6]:puerto): {value!r}") from exc
    return value, DEFAULT_PORT


def _parse_port(text: str, original: str) -> int:
    if not text.isdigit():
        raise ValueError(f"puerto inválido en {original!r}: {text!r}")
    return int(text)


def parse_servers_text(text: str) -> tuple[list[ServerTarget], list[tuple[int, str, str]]]:
    """Parsea el contenido completo.

    Devuelve ``(objetivos, errores)``. Los errores son tuplas
    ``(num_linea, linea, mensaje)`` y no abortan el resto del archivo.
    Las direcciones duplicadas se eliminan conservando la primera aparición.
    """
    targets: list[ServerTarget] = []
    errors: list[tuple[int, str, str]] = []
    seen: set[tuple[str, int]] = set()

    for line_no, raw in enumerate(text.splitlines(), start=1):
        try:
            target = parse_server_line(raw, line_no)
        except ValueError as exc:
            errors.append((line_no, raw.strip(), str(exc)))
            continue
        if target is None:
            continue
        key = (target.host.lower(), target.port)
        if key in seen:
            continue
        seen.add(key)
        targets.append(target)

    return targets, errors


def load_servers_file(path: Path) -> tuple[list[ServerTarget], list[tuple[int, str, str]]]:
    """Lee y parsea un archivo de servidores."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ServersFileError(f"no existe el archivo de servidores: {path}") from exc
    except OSError as exc:
        raise ServersFileError(f"no se puede leer {path}: {exc}") from exc
    return parse_servers_text(text)
