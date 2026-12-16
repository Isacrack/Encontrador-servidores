"""Servidor SLP falso para los tests (sin red externa)."""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Any, Callable

from mctracker.slp_raw import decode_varint, encode_varint


def status_payload(
    *,
    online: int = 2,
    maximum: int = 20,
    players: list[dict[str, str]] | None = None,
    description: Any = "Servidor de prueba",
    version: str = "1.20.4",
    include_sample: bool = True,
) -> dict[str, Any]:
    players_obj: dict[str, Any] = {"online": online, "max": maximum}
    if include_sample:
        players_obj["sample"] = players if players is not None else [
            {"name": "Bobycraft", "id": "069a79f4-44e9-4726-a5be-fca90e38aaf5"},
            {"name": "Steve", "id": "8667ba71-b85a-4004-af54-457a9734eed7"},
        ]
    return {
        "version": {"name": version, "protocol": 765},
        "players": players_obj,
        "description": description,
    }


async def _read_varint(reader: asyncio.StreamReader) -> int:
    value = 0
    shift = 0
    while True:
        raw = await reader.readexactly(1)
        byte = raw[0]
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value
        shift += 7


async def _read_packet(reader: asyncio.StreamReader) -> bytes:
    length = await _read_varint(reader)
    return await reader.readexactly(length)


class FakeSLPServer:
    """Servidor TCP que responde a un Server List Ping con el payload indicado."""

    def __init__(self, payload: dict[str, Any] | Callable[[], dict[str, Any]] | None = None) -> None:
        self.payload = payload if payload is not None else status_payload()
        self.server: asyncio.AbstractServer | None = None
        self.port: int = 0
        self.connections: int = 0
        self.handshakes: list[tuple[str, int, int]] = []
        self._behaviour: str = "ok"

    def fail_with(self, behaviour: str) -> None:
        """``ok`` | ``close`` | ``garbage`` | ``hang`` | ``reset``."""
        self._behaviour = behaviour

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            if self._behaviour == "close":
                writer.close()
                return
            if self._behaviour == "hang":
                await asyncio.sleep(10)
                return
            if self._behaviour == "reset":
                import socket

                sock = writer.get_extra_info("socket")
                if sock is not None:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

            packet = await _read_packet(reader)
            _pid, pos = decode_varint(packet, 0)
            _proto, pos = decode_varint(packet, pos)
            host_len, pos = decode_varint(packet, pos)
            host = packet[pos : pos + host_len].decode("utf-8")
            pos += host_len
            port = struct.unpack(">H", packet[pos : pos + 2])[0]
            self.handshakes.append((host, port, self._behaviour))  # noqa: E501

            # Petición de estado
            await _read_packet(reader)
            if self._behaviour == "garbage":
                junk = b"\x00\x05not-json"
                writer.write(encode_varint(len(junk)) + junk)
                await writer.drain()
                return

            payload = self.payload() if callable(self.payload) else self.payload
            encoded = json.dumps(payload).encode("utf-8")
            body = encode_varint(0) + encode_varint(len(encoded)) + encoded
            writer.write(encode_varint(len(body)) + body)
            await writer.drain()

            # Ping opcional (algunos clientes lo envían)
            try:
                ping = await asyncio.wait_for(_read_packet(reader), timeout=0.5)
                token = ping[1:9]
                response = encode_varint(1) + token
                writer.write(encode_varint(len(response)) + response)
                await writer.drain()
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def start(self) -> "FakeSLPServer":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def __aenter__(self) -> "FakeSLPServer":
        return await self.start()

    async def __aexit__(self, *_: object) -> None:
        await self.stop()


class FakeServerThread:
    """Ejecuta un :class:`FakeSLPServer` en un hilo con su propio bucle de eventos.

    Útil para tests síncronos (p. ej. la CLI, que llama a ``asyncio.run``).
    """

    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.payload = payload
        self.port: int = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: Any = None
        self._fake: FakeSLPServer | None = None
        self._ready = None

    def start(self) -> "FakeServerThread":
        import threading

        self._ready = threading.Event()

        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._fake = FakeSLPServer(self.payload)
            loop.run_until_complete(self._fake.start())
            self.port = self._fake.port
            self._ready.set()
            loop.run_forever()
            loop.run_until_complete(self._fake.stop())
            loop.close()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)
        if not self.port:
            raise RuntimeError("no se pudo arrancar el servidor falso")
        return self

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> "FakeServerThread":
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()
