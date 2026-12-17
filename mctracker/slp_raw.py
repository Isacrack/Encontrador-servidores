"""Cliente mínimo del protocolo Minecraft Server List Ping (SLP).

Se usa como alternativa cuando ``mcstatus`` no está disponible o falla al
interpretar una respuesta poco convencional, y también cuando un registro SRV
obliga a conectar a un host/puerto distinto del anunciado (el handshake debe
llevar el nombre original y la conexión TCP el destino resuelto).
"""

from __future__ import annotations

import asyncio
import json
import struct
import time
from typing import Any

from .models import SamplePlayer, StatusSnapshot
from .normalize import sanitize_sample

MAX_PACKET_SIZE = 2 * 1024 * 1024  # 2 MiB, de sobra para una respuesta de estado
DEFAULT_PROTOCOL_VERSION = 778  # Minecraft 26.4 (dic. 2026); vale cualquier versión para el status


class SLPError(Exception):
    """Error hablando el protocolo SLP."""

    def __init__(self, message: str, kind: str = "protocol") -> None:
        super().__init__(message)
        self.kind = kind


def encode_varint(value: int) -> bytes:
    """Codifica un entero con signo de 32 bits como VarInt de Minecraft."""
    value &= 0xFFFFFFFF
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def decode_varint(data: bytes, offset: int = 0) -> tuple[int, int]:
    """Decodifica un VarInt desde ``data``. Devuelve ``(valor, nueva_posición)``."""
    value = 0
    shift = 0
    for index in range(offset, len(data)):
        byte = data[index]
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            if value >= 0x80000000:
                value -= 0x100000000
            return value, index + 1
        shift += 7
        if shift > 35:
            break
    raise SLPError("VarInt incompleto o demasiado largo")


async def _read_varint(stream: asyncio.StreamReader, deadline: float) -> int:
    value = 0
    shift = 0
    for _ in range(5):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise asyncio.TimeoutError
        raw = await asyncio.wait_for(stream.readexactly(1), timeout=remaining)
        byte = raw[0]
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            if value >= 0x80000000:
                value -= 0x100000000
            return value
        shift += 7
    raise SLPError("VarInt de longitud inválida")


async def _read_exact(stream: asyncio.StreamReader, length: int, deadline: float) -> bytes:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise asyncio.TimeoutError
    try:
        return await asyncio.wait_for(stream.readexactly(length), timeout=remaining)
    except asyncio.IncompleteReadError as exc:
        raise SLPError("el servidor cerró la conexión antes de completar la respuesta", "connection") from exc


def _packet(packet_id: int, payload: bytes = b"") -> bytes:
    body = encode_varint(packet_id) + payload
    return encode_varint(len(body)) + body


def _handshake_packet(host: str, port: int, protocol_version: int) -> bytes:
    host_bytes = host.encode("utf-8")
    payload = (
        encode_varint(protocol_version)
        + encode_varint(len(host_bytes))
        + host_bytes
        + struct.pack(">H", port & 0xFFFF)
        + encode_varint(1)  # next state: status
    )
    return _packet(0x00, payload)


def _flatten_description(value: Any) -> str | None:
    """Extrae texto plano de un ``description`` (str, dict de componentes o lista)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = [_flatten_description(item) for item in value]
        return "".join(p for p in parts if p)
    if isinstance(value, dict):
        parts: list[str] = []
        text = value.get("text")
        if isinstance(text, str):
            parts.append(text)
        extra = value.get("extra")
        if isinstance(extra, list):
            parts.append(_flatten_description(extra) or "")
        return "".join(parts)
    return None


def _sample_from_raw(players_raw: Any) -> list[SamplePlayer] | None:
    if not isinstance(players_raw, dict):
        return None
    sample_raw = players_raw.get("sample")
    if sample_raw is None:
        return None
    if not isinstance(sample_raw, list):
        return None
    entries: list[SamplePlayer] = []
    for item in sample_raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        raw_id = item.get("id")
        entries.append(
            SamplePlayer(
                name=name if isinstance(name, str) else "",
                uuid=raw_id if isinstance(raw_id, str) and raw_id else None,
            )
        )
    return entries


def parse_status_json(data: dict[str, Any], *, latency_ms: float | None = None) -> StatusSnapshot:
    """Convierte el JSON de estado de un servidor en un :class:`StatusSnapshot`."""
    if not isinstance(data, dict):
        raise SLPError("la respuesta JSON no es un objeto")

    players_raw = data.get("players")
    if not isinstance(players_raw, dict):
        raise SLPError("la respuesta no contiene 'players'")

    try:
        online = int(players_raw.get("online", 0) or 0)
        maximum = int(players_raw.get("max", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise SLPError("los contadores de jugadores no son números") from exc

    raw_entries = _sample_from_raw(players_raw)
    sample: tuple[SamplePlayer, ...] | None = None
    if raw_entries is not None:
        sample = sanitize_sample(raw_entries)

    version_name: str | None = None
    version_raw = data.get("version")
    if isinstance(version_raw, dict) and isinstance(version_raw.get("name"), str):
        version_name = version_raw["name"]

    motd = _flatten_description(data.get("description"))

    return StatusSnapshot(
        players_online=max(0, online),
        players_max=max(0, maximum),
        sample=sample,
        version_name=version_name,
        motd=motd,
        latency_ms=latency_ms,
        source="raw",
    )


async def raw_status(
    connect_host: str,
    connect_port: int,
    *,
    handshake_host: str,
    handshake_port: int,
    timeout: float = 5.0,
    protocol_version: int = DEFAULT_PROTOCOL_VERSION,
) -> StatusSnapshot:
    """Realiza un Server List Ping completo usando sockets asyncio.

    :param connect_host: host al que abrir la conexión TCP (puede ser el destino de un SRV).
    :param handshake_host: nombre que se envía en el handshake (el que el usuario escribió).
    """
    deadline = time.monotonic() + timeout
    writer: asyncio.StreamWriter | None = None
    try:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(connect_host, connect_port), timeout=timeout
            )
        except asyncio.TimeoutError:
            raise asyncio.TimeoutError from None

        writer.write(_handshake_packet(handshake_host, handshake_port, protocol_version))
        writer.write(_packet(0x00))  # solicitud de estado
        await asyncio.wait_for(writer.drain(), timeout=max(0.001, deadline - time.monotonic()))

        started = time.monotonic()
        length = await _read_varint(reader, deadline)
        if length <= 0 or length > MAX_PACKET_SIZE:
            raise SLPError(f"tamaño de paquete inválido: {length}")
        body = await _read_exact(reader, length, deadline)
        latency_ms = (time.monotonic() - started) * 1000.0

        packet_id, pos = decode_varint(body, 0)
        if packet_id != 0x00:
            raise SLPError(f"id de paquete inesperado: {packet_id:#x}")
        json_len, pos = decode_varint(body, pos)
        if json_len < 0 or pos + json_len > len(body):
            raise SLPError("longitud de cadena JSON inválida")
        try:
            text = body[pos : pos + json_len].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SLPError("la respuesta no es UTF-8 válido") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SLPError("la respuesta no es JSON válido") from exc

        return parse_status_json(data, latency_ms=latency_ms)
    finally:
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001 - cerrar nunca debe tapar el error real
                pass
