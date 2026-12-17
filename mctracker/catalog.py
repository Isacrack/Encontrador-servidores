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
* ``ccl``: agregado diario de 7 directorios publicado en GitHub (un único
  ``servers.json`` con miles de servidores).
* Directorios directos (cada uno con su API JSON y paginación).
* ``servers.txt`` propio (``--from-file``).
* Rango de IPs (``--range``) para generar direcciones ``ip:25565``.

La definición de cada fuente es declarativa (:class:`CatalogSource`) para poder
ampliarla o probarla con respuestas simuladas.
"""

from __future__ import annotations

import ipaddress
import re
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


def normalize_host(host: Any, port: Any = None) -> tuple[str, int] | None:
    """Valida y normaliza ``host``/``port``; devuelve ``None`` si no vale.

    Rechaza IPs privadas/loopback (no tienen sentido en un catálogo público),
    puertos fuera de rango y caracteres raros. Admite ``host:puerto`` dentro
    del propio campo ``host`` (algunos catálogos lo meten ahí).
    """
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
    max_pages: int = 200  # tope de páginas por ejecución
    per_page: int = 500

    def collect(
        self,
        *,
        limit: int | None = None,
        timeout: float = 15.0,
        max_pages: int | None = None,
        fetch_fn: Callable[..., HttpResult] | None = None,
    ) -> tuple[list[CatalogEntry], FetchStats]:
        """Descarga hasta ``limit`` entradas (o todas si ``None``) y las normaliza.

        ``fetch_fn`` permite inyectar un descargador falso en los tests; si se
        omite se usa :func:`mctracker.httpclient.fetch` (resuelto en tiempo de
        llamada, así que se puede sustituir también con ``monkeypatch``).
        """
        fetcher = fetch_fn or fetch
        stats = FetchStats(source=self.id)
        entries: list[CatalogEntry] = []
        seen: set[tuple[str, int]] = set()
        page_cap = min(self.max_pages, max_pages) if max_pages else self.max_pages
        total_pages = 1

        for page in range(1, page_cap + 1):
            if page > 1 and self.max_pages == 1:
                break
            try:
                data = fetcher(self.url(page, self.per_page), timeout=timeout).json()
            except HttpError as exc:
                stats.error = str(exc)
                break
            if not isinstance(data, dict):
                stats.error = "respuesta con formato inesperado"
                break
            stats.pages += 1
            try:
                rows = self.items(data)
                total_pages = int(self.pages(data))
            except Exception as exc:  # noqa: BLE001 - formato inesperado
                stats.error = f"respuesta inesperada: {exc}"
                break
            if not isinstance(rows, list):
                if page == 1:
                    stats.error = "la respuesta no trae una lista de servidores"
                break
            for row in rows:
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
                text = str(label).strip()[:80] if label else None
                entries.append(CatalogEntry(host_clean, port_clean, text or None))
                if limit is not None and len(entries) >= limit:
                    return entries, stats
            if stats.duplicates and rows:
                # Un catálogo que ya repite direcciones ha entrado en bucle
                # (los listados se ordenan por popularidad): no merece la pena
                # seguir paginando y gastar cuota.
                break
            if page >= total_pages:
                break
            if page == page_cap and total_pages > page_cap:
                stats.truncated = True
        if stats.error is None and stats.pages >= page_cap and total_pages > page_cap:
            stats.truncated = True
        return entries, stats


# Adaptadores para las fuentes (cada API usa nombres de campo distintos)
def _fields_jvs(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # minecraft-java-servers: host, port, name...
    return row.get("host") or row.get("address"), row.get("port", 25565), row.get("name")


def _fields_generic(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    # catálogos agregados y directorios: address ("host" o "host:puerto") + name
    return row.get("address") or row.get("host"), row.get("port", 25565), row.get("name")


def _fields_msl(row: dict[str, Any]) -> tuple[Any, Any, Any]:
    return row.get("ipAddress") or row.get("address"), row.get("port", 25565), row.get("name")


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
CATALOG_SOURCES: tuple[CatalogSource, ...] = (
    CatalogSource(
        id="ccl",
        name="CCL Server Catalog (agregado de 7 directorios, GitHub)",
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


def source_ids_argument(value: str | None) -> list[str]:
    """Interpreta el argumento ``--source`` (``all``, ``a,b`` o id suelto).

    ``None`` o vacío equivale a ``all`` (todos los catálogos, ya expandidos).
    """
    if value is None or not str(value).strip():
        value = "all"
    if str(value).strip().lower() in ("all", "todos", "world", "mundo", "*"):
        return [s.id for s in CATALOG_SOURCES]
    tokens = [t.strip().lower() for t in str(value).replace(";", ",").split(",") if t.strip()]
    if not tokens:
        return [s.id for s in CATALOG_SOURCES]
    expanded: list[str] = []
    for token in tokens:
        if token in ("all", "todos", "world", "mundo", "*"):
            for source in CATALOG_SOURCES:
                if source.id not in expanded:
                    expanded.append(source.id)
        else:
            source = resolve_source(token)
            if source.id not in expanded:
                expanded.append(source.id)
    return expanded


def list_sources() -> list[CatalogSource]:
    """Fuentes disponibles en el orden por defecto."""
    return list(CATALOG_SOURCES)


# --------------------------------------------------------------------------- #
# Generación de direcciones desde rangos de IP (modo "todo el mundo")
# --------------------------------------------------------------------------- #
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
