"""Catálogos públicos de servidores: de dónde salen y cómo se normalizan.

Un *catálogo* es un sitio que publica su lista de servidores Minecraft Java
(casi siempre como JSON con paginación). De un catálogo se obtienen
:class:`CatalogEntry` normalizadas: dirección válida, sin IPs privadas ni
duplicados.

Los catálogos **no** contienen la lista de jugadores conectados de cada
servidor (eso solo lo da el Server List Ping), así que descubrir servidores es
el primer paso: después hay que consultarlos para ver quién está dentro.

Fuentes incluidas por defecto
-----------------------------
* **Escáneres globales** (barridos masivos del espacio IPv4, estilo *slowstack*):
  ``cornbread``, ``minescan``, ``slowstack`` (requiere clave), ``breakblocks``
  y ``mcscans``. Son los que encuentran servidores que no están en ningún
  directorio, incluidos servidores privados.
* ``ccl``: agregado diario de 7 directorios publicado en GitHub (un único
  ``servers.json`` con miles de servidores).
* Directorios directos (cada uno con su API JSON y paginación).
* ``servers.txt`` propio (``--from-file``).
* Rango de IPs (``--range`` / ``--full``) para generar direcciones ``ip:25565``.

La definición de cada fuente es declarativa (:class:`CatalogSource`) para poder
ampliarla o probarla con respuestas simuladas.
"""

from __future__ import annotations

import ipaddress
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from .httpclient import HttpError, HttpResult, fetch

DEFAULT_PORT = 25565

#: Expresión para nombres de host sencillos (etiquetas DNS de hasta 63 caracteres).
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")


@dataclass(frozen=True)
class CatalogEntry:
    """Un servidor descubierto en un catálogo."""

    host: str
    port: int = DEFAULT_PORT
    label: str | None = None

    @property
    def address(self) -> str:
        if ":" in self.host and not self.host.startswith("["):
            return f"[{self.host}]:{self.port}"
        return f"{self.host}:{self.port}"


@dataclass
class FetchStats:
    """Contadores de una descarga de catálogo (para el resumen en pantalla)."""

    source: str
    fetched: int = 0  # entradas leídas en bruto
    valid: int = 0  # entradas con dirección válida y única
    duplicates: int = 0  # repetidas dentro de la misma fuente
    pages: int = 0
    error: str | None = None
    truncated: bool = False
    #: True si se ha omitido por falta de clave de API (ver ``note``).
    skipped: bool = False
    #: Aviso informativo (p. ej. qué variable de entorno define la clave).
    note: str = ""


def normalize_host(host: Any, port: Any = None) -> tuple[str, int] | None:
    """Valida y normaliza ``host``/``port``; devuelve ``None`` si no vale.

    Rechaza IPs privadas/loopback (no tienen sentido en un catálogo público),
    puertos fuera de rango y caracteres raros. Admite ``host:puerto`` dentro
    del propio campo ``host`` (algunos catálogos lo meten ahí).
    """
    if isinstance(host, int) and not isinstance(host, bool):
        # Los escáneres globales dan la IP como entero de 32 bits (a veces con
        # signo): 1939935567 → "115.161.246.79".
        host = ".".join(str((host >> shift) & 0xFF) for shift in (24, 16, 8, 0))
    if not isinstance(host, str):
        return None
    cleaned = host.strip().lower().rstrip(".")
    if not cleaned or len(cleaned) > 253:
        return None

    if port is None:
        port = DEFAULT_PORT
    bracketed = re.fullmatch(r"\[([0-9a-f:.]+)\](?::(\d+))?", cleaned)
    if bracketed:
        cleaned = bracketed.group(1)
        if bracketed.group(2):
            port = bracketed.group(2)
    elif cleaned.count(":") == 1:
        name, embedded = cleaned.rsplit(":", 1)
        if embedded.isdigit():
            cleaned, port = name.rstrip("."), embedded

    if isinstance(port, bool):
        return None
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        return None
    if not 1 <= port_int <= 65535:
        return None

    try:
        ip = ipaddress.ip_address(cleaned.strip("[]"))
    except ValueError:
        if not _HOST_RE.fullmatch(cleaned) or "." not in cleaned:
            return None
        if any(
            not label or label.startswith("-") or label.endswith("-") or len(label) > 63
            for label in cleaned.split(".")
        ):
            return None
        return cleaned, port_int

    if not ip.is_global:
        return None  # nada de 127.0.0.1, 192.168.x.x, etc.
    return str(ip), port_int


def dedupe_entries(entries: list[CatalogEntry]) -> tuple[list[CatalogEntry], int]:
    """Elimina direcciones repetidas conservando la primera aparición."""
    seen: set[tuple[str, int]] = set()
    result: list[CatalogEntry] = []
    repeated = 0
    for entry in entries:
        key = (entry.host.lower().strip("[]"), entry.port)
        if key in seen:
            repeated += 1
            continue
        seen.add(key)
        result.append(entry)
    return result, repeated


# --------------------------------------------------------------------------- #
# Fuentes de catálogos
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CatalogSource:
    """Definición de un catálogo público.

    ``url(page, per_page)`` devuelve la URL de la página; ``items(data)`` la
    lista de entradas; ``pages(data)`` cuántas páginas hay; ``entry_fields(row)``
    los campos ``(host, port, label)`` de una entrada.
    """

    id: str
    name: str
    url: Callable[[int, int], str]
    items: Callable[[dict[str, Any]], Any]
    pages: Callable[[dict[str, Any]], int]
    entry_fields: Callable[[dict[str, Any]], tuple[Any, Any, Any]]
    homepage: str = ""
    max_pages: int = 200  # tope blando de páginas si no se pide un límite
    hard_cap: int = 3000  # tope duro (con --limit muy grande)
    per_page: int = 500
    #: True para fuentes "aleatorias" (devuelven una muestra distinta en cada llamada).
    random: bool = False
    #: Fuentes que no dicen cuántas páginas hay: se sigue mientras ``more(data)`` sea True.
    more: Callable[[dict[str, Any]], bool] | None = None
    #: Pausa (s) entre páginas en fuentes aleatorias/``more`` (cortesía con la API).
    pause: float = 0.0
    #: Cabeceras dinámicas (p. ej. ``Authorization`` con una clave del entorno).
    headers: Callable[[], dict[str, str]] | None = None
    #: Variable de entorno con la clave de API (si la fuente la necesita).
    key_env: str | None = None
    #: Llamadas seguidas sin direcciones nuevas tras las que se deja de insistir.
    empty_streak_limit: int = 5

    def collect(
        self,
        *,
        limit: int | None = None,
        timeout: float = 15.0,
        max_pages: int | None = None,
        fetch_fn: Callable[..., HttpResult] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> tuple[list[CatalogEntry], FetchStats]:
        """Descarga hasta ``limit`` entradas (o todas si ``None``) y las normaliza.

        ``fetch_fn`` permite inyectar un descargador falso en los tests; si se
        omite se usa :func:`mctracker.httpclient.fetch` (resuelto en tiempo de
        llamada, así que se puede sustituir también con ``monkeypatch``).
        """
        fetcher = fetch_fn or fetch
        stats = FetchStats(source=self.id)

        # ¿Hace falta clave de API y no está?
        headers: dict[str, str] = {}
        if self.headers is not None:
            headers = self.headers() or {}
            if self.key_env and not headers:
                stats.skipped = True
                stats.note = f"necesita clave de API: define {self.key_env} en el entorno"
                return [], stats

        entries: list[CatalogEntry] = []
        seen: set[tuple[str, int]] = set()
        effective_limit = limit

        if self.random:
            target = effective_limit if effective_limit is not None else self.max_pages * self.per_page
            budget = max(1, self.hard_cap) if effective_limit is None else max(1, (target // max(1, self.per_page)) * 3 + 10)
            empty_streak = 0
            for _attempt in range(budget):
                try:
                    data = fetcher(
                        self.url(stats.pages + 1, self.per_page), timeout=timeout, headers=headers
                    ).json()
                except HttpError as exc:
                    stats.error = str(exc)
                    break
                if not isinstance(data, dict):
                    stats.error = "respuesta con formato inesperado"
                    break
                stats.pages += 1
                try:
                    rows = self.items(data)
                except Exception as exc:  # noqa: BLE001 - formato inesperado
                    stats.error = f"respuesta inesperada: {exc}"
                    break
                if not isinstance(rows, list):
                    stats.error = "la respuesta no trae una lista de servidores"
                    break
                added = self._absorb(rows, entries, seen, stats, limit=target)
                if added == 0:
                    empty_streak += 1
                    if empty_streak >= self.empty_streak_limit:
                        break
                else:
                    empty_streak = 0
                if len(entries) >= target:
                    break
                if self.pause:
                    sleep(self.pause)
            return entries, stats

        # Fuentes "normales" (paginadas con total conocido)
        page_cap = min(self.max_pages, max_pages) if max_pages else self.max_pages
        if effective_limit is not None:
            page_cap = max(page_cap, self.hard_cap)
        page_cap = min(page_cap, self.hard_cap) if page_cap != self.max_pages else page_cap
        total_pages = 1
        empty_streak = 0

        for page in range(1, page_cap + 1):
            if page > 1 and self.max_pages == 1:
                break
            try:
                data = fetcher(
                    self.url(page, self.per_page), timeout=timeout, headers=headers
                ).json()
            except HttpError as exc:
                stats.error = str(exc)
                break
            if not isinstance(data, dict):
                stats.error = "respuesta con formato inesperado"
                break
            stats.pages += 1
            try:
                rows = self.items(data)
                total_pages = int(self.pages(data)) if self.pages else 0
            except Exception as exc:  # noqa: BLE001 - formato inesperado
                stats.error = f"respuesta inesperada: {exc}"
                break
            if not isinstance(rows, list):
                if page == 1:
                    stats.error = "la respuesta no trae una lista de servidores"
                break
            added = self._absorb(rows, entries, seen, stats, limit=effective_limit)
            if effective_limit is not None and len(entries) >= effective_limit:
                return entries, stats
            if self.more is not None:
                # Sin total de páginas: seguir mientras la API diga que hay más.
                if added == 0:
                    empty_streak += 1
                else:
                    empty_streak = 0
                if empty_streak >= self.empty_streak_limit or not self.more(data):
                    break
                if self.pause:
                    sleep(self.pause)
                continue
            if stats.duplicates and rows:
                # Un catálogo que ya repite direcciones ha entrado en bucle
                # (los listados se ordenan por popularidad): no merece la pena
                # seguir paginando y gastar cuota.
                break
            if page >= total_pages:
                break
            if self.pause:
                sleep(self.pause)
        if stats.error is None and self.more is None and stats.pages >= page_cap and total_pages > page_cap:
            stats.truncated = True
        return entries, stats

    def _absorb(
        self,
        rows: list[Any],
        entries: list[CatalogEntry],
        seen: set[tuple[str, int]],
        stats: FetchStats,
        *,
        limit: int | None = None,
    ) -> int:
        """Normaliza las filas de una página, añade las nuevas y actualiza ``stats``."""
        added = 0
        for row in rows:
            if limit is not None and len(entries) >= limit:
                break
            stats.fetched += 1
            if not isinstance(row, dict):
                continue
            host, port, label = self.entry_fields(row)
            normalized = normalize_host(host, port)
            if normalized is None:
                continue
            host_clean, port_clean = normalized
            key = (host_clean.strip("[]"), port_clean)
            if key in seen:
                stats.duplicates += 1
                continue
            seen.add(key)
            stats.valid += 1
            added += 1
            text = str(label).strip()[:80] if label else None
            entries.append(CatalogEntry(host_clean, port_clean, text or None))
        return added


# Adaptadores para las fuentes (cada API usa nombres de campo distintos)
def _fields_jvs(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # minecraft-java-servers: host, port, name...
    return row.get("host") or row.get("address"), row.get("port", 25565), row.get("name")


def _fields_generic(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # catálogos agregados y directorios: address ("host" o "host:puerto") + name
    return row.get("address") or row.get("host"), row.get("port", 25565), row.get("name")


def _fields_msl(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    return row.get("ipAddress") or row.get("address"), row.get("port", 25565), row.get("name")


def _fields_cornbread(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # API de Cornbread: ip numérica (32 bits), port, description
    return row.get("ip"), row.get("port", 25565), row.get("description")


def _fields_minescan(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # MineScan: serverip, port, motd
    return row.get("serverip") or row.get("ip"), row.get("port", 25565), row.get("motd")


def _fields_slowstack(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # Slowstack: ipAddress (entero), port, description
    return row.get("ipAddress") or row.get("ip"), row.get("port", 25565), row.get("description")


def _fields_breakblocks(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    return row.get("ip") or row.get("ipAddress"), row.get("port", 25565), row.get("motd") or row.get("description")


def _fields_mcscans(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    return row.get("hostname") or row.get("ip") or row.get("host"), row.get("port", 25565), row.get("motd")


def _env_header(env_name: str, prefix: str = "Bearer ") -> Callable[[], dict[str, str]]:
    """Cabecera ``Authorization`` a partir de una variable de entorno (vacío si falta)."""

    def build() -> dict[str, str]:
        value = (os.environ.get(env_name) or "").strip()
        if not value:
            return {}
        return {"Authorization": f"{prefix}{value}" if prefix else value}

    return build


def _bearer_slowstack() -> dict[str, str]:
    return _env_header("MCTRACKER_SLOWSTACK_KEY")()


def _bearer_breakblocks() -> dict[str, str]:
    return _env_header("MCTRACKER_BREAKBLOCKS_KEY")()


def _none_headers() -> dict[str, str]:
    return {}


def _pages_from_total(key: str, size: int) -> Callable[[dict[str, Any]], int]:
    def pages(data: dict[str, Any]) -> int:
        total = int(data.get(key, 0) or 0)
        return max(1, (total + size - 1) // size)

    return pages


def _nested(*path: str) -> Callable[[dict[str, Any]], Any]:
    def get(data: dict[str, Any]) -> Any:
        value: Any = data
        for key in path:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
        return value

    return get


#: Catálogos públicos incluidos (orden = orden de consulta por defecto).
#: Primero los escáneres globales (barras masivas del espacio IPv4: encuentran
#: servidores que no están en ningún directorio) y después los directorios.
CATALOG_SOURCES: tuple[CatalogSource, ...] = (
    CatalogSource(
        id="cornbread",
        name="Cornbread (escáner IPv4, sin clave)",
        homepage="https://www.cornbread2100.com/server-scanner",
        url=lambda page, per: (
            f"https://api.cornbread2100.com/v1/servers/random?limit={min(50, max(1, per))}"
        ),
        items=lambda data: data.get("data") or data.get("servers") or data.get("results"),
        pages=lambda data: 0,
        entry_fields=_fields_cornbread,
        random=True,
        per_page=50,
        max_pages=200,
        hard_cap=1200,
        pause=0.25,
    ),
    CatalogSource(
        id="minescan",
        name="MineScan (escáner IPv4, sin clave)",
        homepage="https://data.minescan.xyz",
        url=lambda page, per: (
            f"https://data.minescan.xyz/servers/random?count={min(20, max(1, per))}"
        ),
        items=lambda data: data.get("servers"),
        pages=lambda data: 0,
        entry_fields=_fields_minescan,
        random=True,
        per_page=20,
        max_pages=500,
        hard_cap=3000,
        pause=0.3,
    ),
    CatalogSource(
        id="slowstack",
        name="Slowstack (escáner IPv4, clave MCTRACKER_SLOWSTACK_KEY)",
        homepage="https://slowstack.tv/",
        url=lambda page, per: (
            f"https://slowstack.tv/api/v1/servers?limit={min(50, max(1, per))}&offset={(page - 1) * min(50, max(1, per))}"
        ),
        items=lambda data: data.get("data") or data.get("servers"),
        pages=lambda data: 0,
        entry_fields=_fields_slowstack,
        more=lambda data: bool((data.get("meta") or {}).get("hasMore")),
        per_page=50,
        max_pages=200,
        hard_cap=2000,
        pause=0.2,
        headers=_bearer_slowstack,
        key_env="MCTRACKER_SLOWSTACK_KEY",
    ),
    CatalogSource(
        id="breakblocks",
        name="BreakBlocks (escáner IPv4, clave opcional)",
        homepage="https://www.breakblocks.com/",
        url=lambda page, per: (
            f"https://api.breakblocks.com/api/v0.1/servers/find?limit={min(100, max(1, per))}&page={page}"
        ),
        items=lambda data: (data.get("results") or data.get("servers") or data.get("data") or []),
        pages=lambda data: max(1, int((data.get("pagination") or {}).get("totalPages", 1) or 1)),
        entry_fields=_fields_breakblocks,
        per_page=100,
        max_pages=300,
        hard_cap=1000,
        headers=_bearer_breakblocks,
        key_env=None,
    ),
    CatalogSource(
        id="mcscans",
        name="MCScans (base global, ~195 000)",
        homepage="https://mcscans.fi/",
        url=lambda page, per: (
            f"https://api.mcscans.fi/public/v1/servers?edition=Java&page={page}&limit={min(100, max(1, per))}"
        ),
        items=lambda data: data.get("servers"),
        pages=lambda data: max(1, int(data.get("totalPages", 1) or 1)),
        entry_fields=_fields_mcscans,
        per_page=100,
        max_pages=300,
        hard_cap=2000,
        empty_streak_limit=2,
    ),
    CatalogSource(
        id="ccl",
        name="CCL Server Catalog (agregado, GitHub)",
        homepage="https://github.com/Zennho/ccl-server-catalog",
        url=lambda page, per: (
            "https://raw.githubusercontent.com/Zennho/ccl-server-catalog/main/data/servers.json"
        ),
        items=lambda data: data.get("servers"),
        pages=lambda data: 1,
        entry_fields=_fields_generic,
        max_pages=1,
    ),
    CatalogSource(
        id="minecraft-java-servers",
        name="minecraft-java-servers.com",
        homepage="https://minecraft-java-servers.com/",
        url=lambda page, per: f"https://minecraft-java-servers.com/api/v1/servers?per_page={per}&page={page}",
        items=lambda data: data.get("data"),
        pages=lambda data: max(1, int((data.get("meta") or {}).get("total_pages", 1) or 1)),
        entry_fields=_fields_jvs,
        per_page=500,
        max_pages=40,
    ),
    CatalogSource(
        id="minecraftservers",
        name="minecraftserve.rs",
        homepage="https://minecraftserve.rs/",
        url=lambda page, per: f"https://minecraftserve.rs/api/servers?edition=java&per=50&page={page}",
        items=lambda data: data.get("servers"),
        pages=lambda data: max(1, int(data.get("pages", 1) or 1)),
        entry_fields=_fields_generic,
        per_page=50,
        max_pages=500,
    ),
    CatalogSource(
        id="mcsrvlist",
        name="mcsrvlist.com",
        homepage="https://mcsrvlist.com/",
        url=lambda page, per: f"https://mcsrvlist.com/api/servers?edition=java&limit=50&page={page}",
        items=lambda data: data.get("items"),
        pages=lambda data: max(1, int(data.get("pages", 1) or 1)),
        entry_fields=_fields_generic,
        per_page=50,
        max_pages=500,
    ),
    CatalogSource(
        id="msid",
        name="minecraftserver.id",
        homepage="https://minecraftserver.id/",
        url=lambda page, per: (
            f"https://api.minecraftserver.id/api/v1/public/servers?edition=JAVA&limit=50&page={page}"
        ),
        items=lambda data: _nested("data", "servers")(data),
        pages=lambda data: max(1, int(_nested("data", "totalPages")(data) or 1)),
        entry_fields=_fields_generic,
        per_page=50,
        max_pages=500,
    ),
    CatalogSource(
        id="anyserver",
        name="anyserver.pro",
        homepage="https://anyserver.pro/",
        url=lambda page, per: (
            f"https://anyserver.pro/api/servers?game=mc_java&limit=100&offset={(page - 1) * 100}"
        ),
        items=lambda data: data.get("servers"),
        pages=_pages_from_total("total", 100),
        entry_fields=_fields_generic,
        per_page=100,
        max_pages=500,
    ),
    CatalogSource(
        id="cloudclient",
        name="cloudclient.gg",
        homepage="https://cloudclient.gg/",
        url=lambda page, per: f"https://api.cloudclient.gg/v1/mclist?perPage=50&page={page}",
        items=lambda data: data.get("items"),
        pages=_pages_from_total("total", 50),
        entry_fields=_fields_generic,
        per_page=50,
        max_pages=500,
    ),
    CatalogSource(
        id="msl",
        name="msl.appahouse.com",
        homepage="https://msl.appahouse.com/",
        url=lambda page, per: f"https://msl.appahouse.com/api/servers?limit=100&offset={(page - 1) * 100}",
        items=lambda data: data.get("servers"),
        pages=lambda data: max(1, int((data.get("pagination") or {}).get("totalPages", 1) or 1)),
        entry_fields=_fields_msl,
        per_page=100,
        max_pages=500,
    ),
)

SOURCES_BY_ID: dict[str, CatalogSource] = {s.id: s for s in CATALOG_SOURCES}
#: Alias útiles para el usuario (ids cortos, nombres de dominio...).
_ALIASES = {
    "ccl-server-catalog": "ccl",
    "cclservercatalog": "ccl",
    "all": "all",
    "todos": "all",
    "world": "all",
    "mundo": "all",
    "minecraft-java": "minecraft-java-servers",
    "jvs": "minecraft-java-servers",
    "corn": "cornbread",
    "cornbread2100": "cornbread",
    "minescan.xyz": "minescan",
    "data.minescan.xyz": "minescan",
    "slowstack.tv": "slowstack",
    "breakblocks.com": "breakblocks",
    "breakblocks": "breakblocks",
    "mcscans.fi": "mcscans",
    "scanners": "scanners-all",
    "scanner": "scanners-all",
    "global": "scanners-all",
    "escaneres": "scanners-all",
    "mcsrvlist.com": "mcsrvlist",
    "minecraftserver.id": "msid",
    "anyserver.pro": "anyserver",
    "cloudclient.gg": "cloudclient",
    "msl.appahouse.com": "msl",
    "minecraftserve.rs": "minecraftservers",
}


def resolve_source(name: str) -> CatalogSource:
    """Devuelve la fuente pedida por id/alias; lanza ``KeyError`` si no existe."""
    key = name.strip().lower().replace(" ", "-")
    key = _ALIASES.get(key, key)
    if key in SOURCES_BY_ID:
        return SOURCES_BY_ID[key]
    raise KeyError(name)


#: Grupos de fuentes que se pueden pedir con ``--source``.
SOURCE_GROUPS: dict[str, tuple[str, ...]] = {
    "all": tuple(),
    "todos": tuple(),
    "world": tuple(),
    "mundo": tuple(),
    "scanners-all": ("cornbread", "minescan", "slowstack", "breakblocks", "mcscans"),
    "directorios": (
        "ccl",
        "minecraft-java-servers",
        "minecraftservers",
        "mcsrvlist",
        "msid",
        "anyserver",
        "cloudclient",
        "msl",
    ),
}


def _expand_token(token: str) -> list[str]:
    """Expande un token de ``--source`` (id, alias o grupo) a ids de fuente."""
    key = token.strip().lower().replace(" ", "-")
    alias = _ALIASES.get(key, key)
    if alias in ("all", "scanners-all", "directorios"):
        if alias == "all":
            return [s.id for s in CATALOG_SOURCES]
        return list(SOURCE_GROUPS[alias])
    return [resolve_source(token).id]


def source_ids_argument(value: str | None) -> list[str]:
    """Interpreta el argumento ``--source`` (``all``, ``scanners``, ``a,b`` o id suelto).

    ``None`` o vacío equivale a ``all`` (todos los catálogos, ya expandidos).
    """
    if value is None or not str(value).strip():
        value = "all"
    tokens = [t.strip() for t in str(value).replace(";", ",").split(",") if t.strip()]
    if not tokens:
        tokens = ["all"]
    expanded: list[str] = []
    for token in tokens:
        for source_id in _expand_token(token):
            if source_id not in expanded:
                expanded.append(source_id)
    return expanded


def list_sources() -> list[CatalogSource]:
    """Fuentes disponibles en el orden por defecto."""
    return list(CATALOG_SOURCES)


# --------------------------------------------------------------------------- #
# Generación de direcciones desde rangos de IP (modo "todo el mundo")
# --------------------------------------------------------------------------- #
#: Rangos que no se recorren en el barrido completo (reservados/no globales),
#: como enteros de 32 bits: (inicio, fin) inclusivos.
_EXCLUDED_RANGES_INT: tuple[tuple[int, int], ...] = tuple(
    (int(net.network_address), int(net.broadcast_address))
    for net in (
        ipaddress.ip_network(cidr)
        for cidr in (
            "0.0.0.0/8",
            "10.0.0.0/8",
            "100.64.0.0/10",
            "127.0.0.0/8",
            "169.254.0.0/16",
            "172.16.0.0/12",
            "192.0.0.0/24",
            "192.0.2.0/24",
            "192.168.0.0/16",
            "198.18.0.0/15",
            "198.51.100.0/24",
            "203.0.113.0/24",
            "224.0.0.0/4",
            "240.0.0.0/4",
        )
    )
)


def is_global_ipv4(ip: ipaddress.IPv4Address | int) -> bool:
    """True si la IPv4 es de Internet (excluye LAN, loopback, multicast…)."""
    value = int(ip)
    for start, end in _EXCLUDED_RANGES_INT:
        if start <= value <= end:
            return False
    return True


def iter_full_ipv4(
    *, port: int = DEFAULT_PORT, limit: int | None = None, first: int = 1 << 24
) -> Iterator[CatalogEntry]:
    """Genera ``ip:puerto`` para TODO el espacio IPv4 público (3 691 626 497 IPs).

    Es el barrido «estilo slowstack»: se empieza por 1.0.0.0 y se recorre el
    espacio entero (sin redes privadas ni reservadas). Sin ``limit`` son ~3 700
    millones de direcciones, así que lo normal es acotarlo (``limit`` en el CLI).
    """
    total = 0
    for value in range(max(0, first), 1 << 32):
        if limit is not None and total >= limit:
            return
        if not is_global_ipv4(value):
            continue
        total += 1
        yield CatalogEntry(str(ipaddress.IPv4Address(value)), port)


def iter_ip_range(cidr: str, *, port: int = DEFAULT_PORT, limit: int | None = None) -> Iterator[CatalogEntry]:
    """Genera entradas ``ip:puerto`` para un rango CIDR (IPv4) o una única IP.

    Lanza ``ValueError`` si el texto no es un rango o una IP válidos. El
    llamante debe acotar con ``limit`` (un /8 tiene 16 millones de IPs).
    """
    try:
        network = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise ValueError(f"rango de IPs inválido: {cidr!r}") from exc
    if network.version != 4:
        raise ValueError("solo se admiten rangos IPv4 (p. ej. 20.0.0.0/16)")
    emitted = 0
    for ip in network.hosts():
        if limit is not None and emitted >= limit:
            break
        emitted += 1
        yield CatalogEntry(str(ip), port)
