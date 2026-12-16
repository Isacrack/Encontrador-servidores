"""Modelos de datos compartidos entre el escáner, la base de datos y las interfaces."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_PORT = 25565


def format_address(host: str, port: int) -> str:
    """Devuelve una dirección canónica ``host:port`` (con corchetes para IPv6)."""
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


@dataclass(frozen=True)
class ServerTarget:
    """Un servidor a consultar."""

    host: str
    port: int = DEFAULT_PORT
    label: str | None = None
    line_no: int | None = None

    @property
    def address(self) -> str:
        return format_address(self.host, self.port)


@dataclass(frozen=True)
class SamplePlayer:
    """Entrada de ``players.sample`` tal y como la anuncia el servidor."""

    name: str
    uuid: str | None = None


@dataclass(frozen=True)
class StatusSnapshot:
    """Datos extraídos de una respuesta SLP correcta."""

    players_online: int
    players_max: int
    sample: tuple[SamplePlayer, ...] | None
    version_name: str | None = None
    motd: str | None = None
    latency_ms: float | None = None
    source: str = "mcstatus"

    @property
    def sample_visible(self) -> bool:
        """True si la lista de jugadores se puede interpretar con seguridad.

        Un servidor con 0 jugadores puede devolver ``sample`` vacío o ausente y
        sigue siendo una respuesta legible (no hay nadie conectado). En cambio,
        si anuncia jugadores conectados pero no envía nombres, oculta la lista.
        """
        if self.sample is not None and len(self.sample) > 0:
            return True
        return self.players_online == 0


@dataclass(frozen=True)
class ScanResult:
    """Resultado de consultar un servidor."""

    target: ServerTarget
    online: bool
    scanned_at: int
    resolved_host: str | None = None
    resolved_port: int | None = None
    status: StatusSnapshot | None = None
    error: str | None = None
    error_kind: str | None = None


@dataclass
class RecordOutcome:
    """Lo que ha cambiado en la base de datos tras registrar un escaneo."""

    server_id: int
    sample_recorded: bool = False
    players_recorded: int = 0
    new_sightings: int = 0
    updated_sightings: int = 0


@dataclass
class SessionRow:
    first_seen: int
    last_seen: int

    def to_dict(self) -> dict[str, Any]:
        return {"first_seen": self.first_seen, "last_seen": self.last_seen}


@dataclass
class SightingRow:
    """Resumen de las visitas de un jugador a un servidor concreto."""

    server_id: int
    address: str
    host: str
    port: int
    label: str | None
    first_seen: int
    last_seen: int
    visits: int
    online_now: bool
    sessions: list[SessionRow] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "host": self.host,
            "port": self.port,
            "label": self.label,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "visits": self.visits,
            "online_now": self.online_now,
            "sessions": [s.to_dict() for s in self.sessions],
        }


@dataclass
class PlayerResult:
    """Jugador encontrado junto con todos los servidores donde ha sido visto."""

    name: str
    uuid: str | None
    first_seen: int
    last_seen: int
    sightings: list[SightingRow] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "uuid": self.uuid,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "servers_count": len(self.sightings),
            "sightings": [s.to_dict() for s in self.sightings],
        }


@dataclass
class ServerRow:
    """Estado persistido de un servidor."""

    id: int
    address: str
    host: str
    port: int
    label: str | None
    first_seen_at: int
    last_scan_at: int | None
    last_online: bool
    last_error: str | None
    players_online: int | None
    players_max: int | None
    version: str | None
    motd: str | None
    latency_ms: float | None
    last_sample_at: int | None
    sample_hidden: bool
    sightings: int = 0
    players_known: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "address": self.address,
            "host": self.host,
            "port": self.port,
            "label": self.label,
            "first_seen_at": self.first_seen_at,
            "last_scan_at": self.last_scan_at,
            "online": self.last_online,
            "last_error": self.last_error,
            "players_online": self.players_online,
            "players_max": self.players_max,
            "version": self.version,
            "motd": self.motd,
            "latency_ms": self.latency_ms,
            "last_sample_at": self.last_sample_at,
            "sample_hidden": self.sample_hidden,
            "sightings": self.sightings,
            "players_known": self.players_known,
        }
