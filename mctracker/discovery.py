"""Descubrimiento de servidores: de los catálogos (y rangos) a la base de datos.

Dos operaciones:

* :func:`download_catalog` — descarga las fuentes pedidas y devuelve las
  direcciones normalizadas (sin repetidos entre fuentes).
* :func:`write_download_file` — guarda el «libro de direcciones» en un fichero
  de texto compatible con ``servers.txt`` (``host[:puerto]`` por línea), para
  que ``scan`` pueda recorrer miles de servidores.

El fichero generado es el mismo formato que se escribe a mano, así que se
puede editar, recortar o usar con ``mctracker scan --servers <fichero>``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .catalog import (
    CATALOG_SOURCES,
    CatalogEntry,
    CatalogSource,
    FetchStats,
    dedupe_entries,
    iter_full_ipv4,
    iter_ip_range,
    resolve_source,
    source_ids_argument,
)
from .servers_file import ServersFileError, load_servers_file

#: Cabecera que se escribe al principio del fichero generado.
HEADER = (
    "# Lista de servidores descubiertos por mctracker (formato host[:puerto]).\n"
    "# Generada el {date}. Fuentes: {sources}.\n"
    "# Se puede editar a mano o usar con: mctracker scan --servers <este fichero>\n"
)


@dataclass
class DiscoveryReport:
    """Resultado de descubrir servidores en los catálogos."""

    entries: list[CatalogEntry] = field(default_factory=list)
    stats: list[FetchStats] = field(default_factory=list)
    duplicates: int = 0
    seconds: float = 0.0
    sources: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.entries)

    @property
    def errors(self) -> list[FetchStats]:
        return [s for s in self.stats if s.error]

    @property
    def fetched(self) -> int:
        return sum(s.fetched for s in self.stats)

    @property
    def valid(self) -> int:
        return sum(s.valid for s in self.stats)


def download_catalog(
    sources: str | Iterable[str] | None = None,
    *,
    limit: int | None = None,
    timeout: float = 15.0,
    ip_range: str | None = None,
    range_port: int = 25565,
    from_files: list[Path] | None = None,
    progress: Callable[[str, FetchStats | None], None] | None = None,
    full_ipv4: bool = False,
) -> DiscoveryReport:
    """Descarga las fuentes indicadas y devuelve las direcciones normalizadas.

    :param sources: ``None``/``"all"`` para todos los catálogos, ``"scanners"``
        para los escáneres globales (cornbread, minescan, slowstack, breakblocks,
        mcscans) o ids/alias separados por comas.
    :param limit: máximo de direcciones finales (``None`` = todas).
    :param ip_range: rango CIDR adicional del que generar ``ip:25565``.
    :param full_ipv4: barrido de TODO el espacio IPv4 público (estilo slowstack;
        con ``limit`` se queda en las primeras ``limit`` direcciones).
    :param from_files: ficheros con formato ``servers.txt`` que añadir.
    :param progress: callback ``(fuente, estadísticas)`` para mostrar avance.
    """
    started = time.monotonic()
    report = DiscoveryReport()

    if sources is None:
        source_text = "all"
    elif isinstance(sources, str):
        source_text = sources
    else:
        source_text = ",".join(str(s) for s in sources)
    ids = source_ids_argument(source_text or "all")
    report.sources = list(ids)

    collected: list[CatalogEntry] = []
    seen_global: set[tuple[str, int]] = set()
    duplicates_global = 0
    for source_id in ids:
        source: CatalogSource = resolve_source(source_id)
        remaining = None if limit is None else max(1, limit - len(collected))
        entries, stats = source.collect(limit=remaining, timeout=timeout)
        for entry in entries:
            key = (entry.host.lower().strip("[]"), entry.port)
            if key in seen_global:
                duplicates_global += 1
                continue
            seen_global.add(key)
            collected.append(entry)
        report.stats.append(stats)
        if progress is not None:
            progress(source_id, stats)
        if limit is not None and len(collected) >= limit:
            break

    for path in from_files or []:
        stats = FetchStats(source=f"file:{path}")
        try:
            targets, errors = load_servers_file(Path(path))
        except ServersFileError as exc:
            stats.error = str(exc)
            report.stats.append(stats)
            if progress is not None:
                progress(stats.source, stats)
            continue
        stats.fetched = len(targets) + len(errors)
        for target in targets:
            collected.append(CatalogEntry(target.host, target.port, target.label))
        stats.valid = len(targets)
        report.stats.append(stats)
        if progress is not None:
            progress(stats.source, stats)

    if ip_range:
        stats = FetchStats(source=f"range:{ip_range}")
        try:
            remaining = None if limit is None else max(0, limit - len(collected))
            for entry in iter_ip_range(ip_range, port=range_port, limit=remaining):
                collected.append(entry)
                stats.fetched += 1
                stats.valid += 1
        except ValueError as exc:
            stats.error = str(exc)
        report.stats.append(stats)
        if progress is not None:
            progress(stats.source, stats)

    if full_ipv4:
        stats = FetchStats(source="barrido IPv4 completo (puerto 25565)")
        try:
            remaining = None if limit is None else max(0, limit - len(collected))
            for entry in iter_full_ipv4(port=range_port, limit=remaining):
                collected.append(entry)
                stats.fetched += 1
                stats.valid += 1
        except ValueError as exc:
            stats.error = str(exc)
        report.stats.append(stats)
        if progress is not None:
            progress(stats.source, stats)

    entries, duplicates = dedupe_entries(collected)
    if limit is not None:
        entries = entries[:limit]
    report.entries = entries
    report.duplicates = duplicates + duplicates_global + sum(st.duplicates for st in report.stats)
    report.seconds = time.monotonic() - started
    return report


def write_download_file(entries: list[CatalogEntry], path: Path, *, sources: list[str] | None = None) -> Path:
    """Escribe las direcciones en formato ``servers.txt`` (una por línea)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [HEADER.format(date=stamp, sources=", ".join(sources or ["catálogos públicos"]))]
    for entry in entries:
        lines.append(entry.address + "\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path


#: Reexportado para las pruebas y la CLI.
DEFAULT_SOURCE_IDS = tuple(s.id for s in CATALOG_SOURCES)
