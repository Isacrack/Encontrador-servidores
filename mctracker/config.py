"""Configuración de la aplicación (argumentos CLI > variables de entorno > valores por defecto)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB_PATH = Path("data/mctracker.db")
DEFAULT_SERVERS_PATH = Path("servers.txt")
DEFAULT_TIMEOUT = 5.0
DEFAULT_CONCURRENCY = 5
DEFAULT_INTERVAL = 120.0
#: Modo «todo el mundo»: máximo de servidores a recorrer y ritmo para 100 000.
DEFAULT_WORLD_LIMIT = 100_000
DEFAULT_WORLD_CONCURRENCY = 100
DEFAULT_WORLD_TIMEOUT = 3.0
#: Nombre del fichero con la lista de servidores descubiertos en los catálogos.
DISCOVERED_FILE_NAME = "discovered.txt"

ENV_DB = "MCTRACKER_DB"
ENV_SERVERS = "MCTRACKER_SERVERS"
ENV_TIMEOUT = "MCTRACKER_TIMEOUT"
ENV_CONCURRENCY = "MCTRACKER_CONCURRENCY"
ENV_INTERVAL = "MCTRACKER_INTERVAL"
ENV_SRV = "MCTRACKER_SRV"

_TRUE_VALUES = {"1", "true", "yes", "on", "si", "sí"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    return default


@dataclass(frozen=True)
class Settings:
    db_path: Path = DEFAULT_DB_PATH
    servers_path: Path = DEFAULT_SERVERS_PATH
    timeout: float = DEFAULT_TIMEOUT
    concurrency: int = DEFAULT_CONCURRENCY
    interval: float = DEFAULT_INTERVAL
    use_srv: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=Path(os.environ.get(ENV_DB) or DEFAULT_DB_PATH),
            servers_path=Path(os.environ.get(ENV_SERVERS) or DEFAULT_SERVERS_PATH),
            timeout=_env_float(ENV_TIMEOUT, DEFAULT_TIMEOUT),
            concurrency=max(1, _env_int(ENV_CONCURRENCY, DEFAULT_CONCURRENCY)),
            interval=max(1.0, _env_float(ENV_INTERVAL, DEFAULT_INTERVAL)),
            use_srv=_env_bool(ENV_SRV, True),
        )

    @property
    def discovered_path(self) -> Path:
        """Fichero con la lista mundial de servidores (junto a ``servers.txt``)."""
        return Path(self.servers_path).parent / DISCOVERED_FILE_NAME

    @property
    def gap_limit(self) -> int:
        """Hueco máximo (s) entre dos muestreos para considerar continua una visita."""
        return max(3600, int(self.interval * 5))

    def with_overrides(
        self,
        *,
        db_path: Path | None = None,
        servers_path: Path | None = None,
        timeout: float | None = None,
        concurrency: int | None = None,
        interval: float | None = None,
        use_srv: bool | None = None,
    ) -> "Settings":
        return Settings(
            db_path=Path(db_path) if db_path is not None else self.db_path,
            servers_path=Path(servers_path) if servers_path is not None else self.servers_path,
            timeout=max(0.5, float(timeout)) if timeout is not None else self.timeout,
            concurrency=max(1, int(concurrency)) if concurrency is not None else self.concurrency,
            interval=max(1.0, float(interval)) if interval is not None else self.interval,
            use_srv=bool(use_srv) if use_srv is not None else self.use_srv,
        )


def resolve_settings(
    *,
    db: Path | None = None,
    servers: Path | None = None,
    timeout: float | None = None,
    concurrency: int | None = None,
    interval: float | None = None,
    use_srv: bool | None = None,
) -> Settings:
    """Combina los valores de la CLI con el entorno y los valores por defecto."""
    return Settings.from_env().with_overrides(
        db_path=db,
        servers_path=servers,
        timeout=timeout,
        concurrency=concurrency,
        interval=interval,
        use_srv=use_srv,
    )
