"""Bucle de escaneo periódico y ejecución de un ciclo completo."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from .checker import check_servers
from .config import Settings
from .database import Database
from .formatting import fmt_interval
from .models import RecordOutcome, ScanResult, ServerTarget
from .servers_file import ServersFileError, load_servers_file

CycleCallback = Callable[["CycleSummary"], Awaitable[None] | None]


@dataclass
class CycleSummary:
    """Resumen de un ciclo de escaneo."""

    started_at: int
    finished_at: int
    total: int
    online: int = 0
    offline: int = 0
    sample_hidden: int = 0
    new_sightings: int = 0
    updated_sightings: int = 0
    players_recorded: int = 0
    parse_errors: list[tuple[int, str, str]] = field(default_factory=list)
    results: list[ScanResult] = field(default_factory=list)

    @property
    def duration(self) -> int:
        return max(0, self.finished_at - self.started_at)

    duration_seconds: float = 0.0


async def run_scan_cycle(
    db: Database,
    targets: list[ServerTarget],
    *,
    timeout: float,
    concurrency: int,
    use_srv: bool = True,
    parse_errors: list[tuple[int, str, str]] | None = None,
    on_result: Callable[[ScanResult, int, int], Awaitable[None] | None] | None = None,
) -> CycleSummary:
    """Consulta todos los objetivos, guarda los resultados y devuelve un resumen."""
    summary = CycleSummary(
        started_at=int(time.time()),
        finished_at=0,
        total=len(targets),
        parse_errors=list(parse_errors or []),
    )
    started_monotonic = time.monotonic()

    async def handle(result: ScanResult, done: int, total: int) -> None:
        outcome: RecordOutcome = await db.record_scan(result)
        summary.new_sightings += outcome.new_sightings
        summary.updated_sightings += outcome.updated_sightings
        summary.players_recorded += outcome.players_recorded
        summary.results.append(result)
        if on_result is not None:
            maybe = on_result(result, done, total)
            if asyncio.iscoroutine(maybe):
                await maybe

    await check_servers(
        targets,
        timeout=timeout,
        concurrency=concurrency,
        use_srv=use_srv,
        on_result=handle,
    )

    for result in summary.results:
        if not result.online:
            summary.offline += 1
        else:
            summary.online += 1
            if result.status is not None and not result.status.sample_visible:
                summary.sample_hidden += 1

    summary.finished_at = int(time.time())
    summary.duration_seconds = time.monotonic() - started_monotonic
    return summary


async def scan_forever(
    db: Database,
    settings: Settings,
    *,
    max_cycles: int | None = None,
    once: bool = False,
    on_cycle_start: Callable[[int, int, float], None] | None = None,
    on_cycle_end: CycleCallback | None = None,
    stop_event: asyncio.Event | None = None,
) -> int:
    """Ejecuta ciclos de escaneo cada ``settings.interval`` segundos.

    El archivo ``servers.txt`` se relee en cada ciclo, de modo que se pueden
    añadir o quitar servidores sin reiniciar el proceso.

    :param max_cycles: número máximo de ciclos (``None`` = ilimitado).
    :param once: ejecuta un único ciclo y termina.
    :returns: número de ciclos completados.
    """
    cycles = 0
    stop = stop_event or asyncio.Event()

    while True:
        try:
            targets, errors = load_servers_file(Path(settings.servers_path))
        except ServersFileError as exc:
            raise ServersFileError(str(exc)) from exc

        if on_cycle_start is not None:
            on_cycle_start(cycles + 1, len(targets), settings.interval)

        cycle_started = time.monotonic()
        summary = await run_scan_cycle(
            db,
            targets,
            timeout=settings.timeout,
            concurrency=settings.concurrency,
            use_srv=settings.use_srv,
            parse_errors=errors,
        )
        cycles += 1
        if on_cycle_end is not None:
            maybe = on_cycle_end(summary)
            if asyncio.iscoroutine(maybe):
                await maybe

        if once or stop.is_set():
            break
        if max_cycles is not None and cycles >= max_cycles:
            break

        elapsed = time.monotonic() - cycle_started
        delay = max(0.0, settings.interval - elapsed)
        if delay <= 0:
            await asyncio.sleep(0)
            continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            raise
        if stop.is_set():
            break

    return cycles


def describe_interval(seconds: float) -> str:
    return fmt_interval(seconds)
