"""Interfaz de línea de comandos (Typer + Rich)."""

from __future__ import annotations

import asyncio
import json as jsonlib
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .checker import check_server
from .config import (
    DEFAULT_WORLD_CONCURRENCY,
    DEFAULT_WORLD_LIMIT,
    DEFAULT_WORLD_TIMEOUT,
    Settings,
    resolve_settings,
)
from .database import Database, DatabaseError
from .formatting import fmt_ago, fmt_duration, fmt_iso, fmt_seconds, fmt_ts
from .models import PlayerResult, PlayerSearchEntry, ScanResult, ServerRow
from .scanner import CycleSummary, run_batched_cycle, scan_forever
from .catalog import FetchStats, list_sources
from .discovery import (
    DiscoveryReport,
    download_catalog,
    write_download_file,
)
from .normalize import split_player_queries
from .notices import (
    GENERIC_HIDDEN_HINT,
    HIDDEN_SAMPLE_EXPLANATION,
    hidden_sample_note,
)
from .servers_file import ServersFileError, parse_server_line

console = Console()
err_console = Console(stderr=True)


@dataclass
class CliState:
    settings: Settings
    utc: bool = False


app = typer.Typer(
    name="mctracker",
    help="Rastreador de jugadores de servidores Minecraft Java Edition (Server List Ping -> SQLite).",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _state(ctx: typer.Context) -> CliState:
    state = ctx.obj
    if isinstance(state, CliState):
        return state
    return CliState(settings=resolve_settings())


def _version_callback(value: bool) -> bool:
    if value:
        console.print(f"mctracker {__version__}")
        raise typer.Exit()
    return value


@app.callback()
def main(
    ctx: typer.Context,
    db: Optional[Path] = typer.Option(
        None, "--db", "-d", help="Ruta de la base de datos SQLite.", envvar="MCTRACKER_DB"
    ),
    servers: Optional[Path] = typer.Option(
        None, "--servers", "-s", help="Archivo con la lista de servidores.", envvar="MCTRACKER_SERVERS"
    ),
    timeout: Optional[float] = typer.Option(
        None, "--timeout", help="Timeout de cada consulta en segundos.", envvar="MCTRACKER_TIMEOUT"
    ),
    concurrency: Optional[int] = typer.Option(
        None,
        "--concurrency",
        "-c",
        help="Máximo de consultas simultáneas.",
        envvar="MCTRACKER_CONCURRENCY",
    ),
    utc: bool = typer.Option(False, "--utc", help="Mostrar fechas en UTC en lugar de hora local."),
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Muestra la versión y sale.",
        is_eager=True,
        callback=_version_callback,
    ),
) -> None:
    """Opciones globales (también configurables con variables de entorno MCTRACKER_*)."""
    settings = resolve_settings(
        db=db,
        servers=servers,
        timeout=timeout,
        concurrency=concurrency,
    )
    ctx.obj = CliState(settings=settings, utc=utc)



# --------------------------------------------------------------------------- #
# Utilidades de presentación
# --------------------------------------------------------------------------- #
def _ts(state: CliState, value: int | None) -> str:
    return fmt_ts(value, utc=state.utc)


def _status_cell(result: ScanResult, state: CliState) -> Text:
    if result.online and result.status is not None:
        s = result.status
        text = Text("online", style="bold green")
        text.append(f"  {s.players_online}/{s.players_max}", style="white")
        if s.sample is not None and len(s.sample) > 0:
            text.append(f"  · {len(s.sample)} en la muestra", style="dim")
        elif not s.sample_visible:
            text.append("  · lista oculta", style="yellow")
        return text
    kind = result.error_kind or "error"
    label = {
        "timeout": "timeout",
        "refused": "offline (rechazado)",
        "reset": "offline (reset)",
        "closed": "sin respuesta SLP",
        "dns": "DNS falla",
        "protocol": "respuesta inválida",
    }.get(kind, "offline")
    return Text(label, style="bold red")


def _print_scan_table(results: list[ScanResult], state: CliState) -> None:
    table = Table(title="Resultado del escaneo", title_justify="left", header_style="bold cyan", box=None)
    table.add_column("Servidor", no_wrap=True)
    table.add_column("Estado")
    table.add_column("Versión", style="dim")
    table.add_column("MOTD", style="dim", max_width=40)
    for result in sorted(results, key=lambda r: (not r.online, r.target.address.lower())):
        target = result.target
        name = target.label or target.address
        address = target.address if target.label else ""
        server_cell = Text(name)
        if address:
            server_cell.append(f"\n{address}", style="dim")
        elif result.online and result.resolved_port and (result.resolved_host, result.resolved_port) != (target.host, target.port):
            server_cell.append(f"\n→ {result.resolved_host}:{result.resolved_port}", style="dim")
        version = result.status.version_name if result.online and result.status else ""
        motd = (result.status.motd or "") if result.online and result.status else (result.error or "")
        table.add_row(server_cell, _status_cell(result, state), version or "", motd or "")
    console.print(table)


def _print_cycle_summary(summary: CycleSummary, state: CliState) -> None:
    duration = fmt_seconds(summary.duration_seconds)
    console.print(
        f"[bold]{_ts(state, summary.finished_at)}[/bold] · escaneados {summary.total} · "
        f"[green]{summary.online} online[/green] · [red]{summary.offline} offline[/red] · "
        f"{summary.sample_hidden} con lista oculta · "
        f"{summary.new_sightings} avistamientos nuevos, {summary.updated_sightings} actualizados · {duration}"
    )
    if summary.sample_hidden:
        console.print(
            f"[dim]{summary.sample_hidden} servidor(es) ocultan la lista de jugadores: responden al ping "
            "y publican cuánta gente hay, pero no los nombres (Hypixel, CubeCraft… lo hacen a propósito; "
            "no es un fallo de mctracker). Para ver nombres hace falta un servidor que publique "
            "players.sample; «mctracker servers» marca cuáles están ocultas.[/dim]"
        )
    for line_no, raw, message in summary.parse_errors:
        err_console.print(f"[yellow]servers.txt:{line_no}[/yellow] {raw!r}: {message}")


def _handle_db_error(exc: Exception) -> None:
    if isinstance(exc, DatabaseError):
        err_console.print(f"[red]Error de base de datos:[/red] {exc}")
    else:
        err_console.print(f"[red]Error:[/red] {exc}")
    raise typer.Exit(code=1)


# --------------------------------------------------------------------------- #
# Comandos
# --------------------------------------------------------------------------- #
@app.command()
def init(
    ctx: typer.Context,
    force: bool = typer.Option(False, "--force", help="Sobrescribe servers.txt si ya existe."),
) -> None:
    """Crea la base de datos, la carpeta de datos y un servers.txt de ejemplo."""
    state = _state(ctx)
    s = state.settings

    async def run() -> None:
        async with Database(s.db_path, gap_limit=s.gap_limit) as db:
            await db.stats()

    try:
        asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)

    if not s.servers_path.exists() or force:
        s.servers_path.parent.mkdir(parents=True, exist_ok=True)
        s.servers_path.write_text(EXAMPLE_SERVERS, encoding="utf-8")
        console.print(f"[green]Creado[/green] {s.servers_path} con servidores de ejemplo.")
    else:
        console.print(f"[dim]Ya existe[/dim] {s.servers_path} (usa --force para sobrescribirlo).")
    console.print(f"[green]Base de datos lista[/green] en {s.db_path}")


EXAMPLE_SERVERS = """\
# Lista de servidores de Minecraft Java Edition a monitorizar.
# Formato:  host[:puerto]   |   etiqueta | host[:puerto]   |   host:puerto  # comentario
# Si no se indica puerto se usa 25565. Se admiten dominios con registro SRV.

mc.hypixel.net
play.cubecraft.net
pvp.legends.gg | Legends PvP
play.pika-network.net # ejemplo con comentario
# 192.168.1.50:25565
# mi-servidor.local | 10.0.0.20:25570
"""


@app.command()
def scan(
    ctx: typer.Context,
    oneshot: bool = typer.Option(
        False, "--once", help="Ejecuta un único ciclo y termina (equivalente a no usar --watch)."
    ),
    watch: bool = typer.Option(
        False, "--watch", "-w", help="Repite el escaneo cada --interval segundos (modo monitor)."
    ),
    interval: Optional[float] = typer.Option(
        None, "--interval", "-i", help="Segundos entre escaneos en modo --watch (por defecto 120)."
    ),
    cycles: Optional[int] = typer.Option(
        None, "--cycles", help="Número máximo de ciclos en modo --watch (por defecto: ilimitado)."
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="No muestra la tabla de cada servidor."),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON (solo con un ciclo)."),
) -> None:
    """Consulta los servidores de servers.txt una vez o de forma periódica."""
    state = _state(ctx)
    settings = state.settings
    if interval is not None:
        settings = settings.with_overrides(interval=interval)

    async def run() -> int:
        try:
            async with Database(settings.db_path, gap_limit=settings.gap_limit) as db:
                if not watch:
                    return await _run_single_cycle(db, settings, state, quiet=quiet, json_output=json_output)

                def on_start(cycle: int, total: int, every: float) -> None:
                    if not quiet:
                        console.rule(
                            f"Ciclo {cycle} · {total} servidores · cada {int(every)} s · {_ts(state, int(time.time()))}"
                        )

                def on_end(summary: CycleSummary) -> None:
                    if quiet:
                        _print_cycle_summary(summary, state)
                    else:
                        if summary.results:
                            _print_scan_table(summary.results, state)
                        _print_cycle_summary(summary, state)
                        console.print("[dim]Ctrl+C para detener.[/dim]")

                try:
                    await scan_forever(
                        db,
                        settings,
                        max_cycles=cycles,
                        once=False,
                        on_cycle_start=None if quiet else on_start,
                        on_cycle_end=on_end,
                    )
                except asyncio.CancelledError:  # pragma: no cover
                    pass
                except ServersFileError as exc:
                    err_console.print(f"[red]{exc}[/red]")
                    return 2
                return 0
        except ServersFileError as exc:
            err_console.print(f"[red]{exc}[/red]")
            return 2
        except DatabaseError as exc:
            err_console.print(f"[red]Error de base de datos:[/red] {exc}")
            return 1

    try:
        code = asyncio.run(run())
    except KeyboardInterrupt:
        console.print("\n[dim]Detenido por el usuario.[/dim]")
        code = 130
    raise typer.Exit(code=code)


async def _run_single_cycle(
    db: Database, settings: Settings, state: CliState, *, quiet: bool, json_output: bool
) -> int:
    from .servers_file import load_servers_file
    from .scanner import run_scan_cycle

    try:
        targets, errors = load_servers_file(Path(settings.servers_path))
    except ServersFileError as exc:
        err_console.print(f"[red]{exc}[/red]")
        return 2

    if not targets:
        err_console.print(
            f"[yellow]No hay servidores válidos en {settings.servers_path}.[/yellow] "
            "Añade líneas con host[:puerto]."
        )
        return 2
    for line_no, raw, message in errors:
        err_console.print(f"[yellow]{settings.servers_path}:{line_no}[/yellow] {raw!r}: {message}")

    summary = await run_scan_cycle(
        db,
        targets,
        timeout=settings.timeout,
        concurrency=settings.concurrency,
        use_srv=settings.use_srv,
        parse_errors=errors,
    )

    if json_output:
        payload = {
            "scanned_at": fmt_iso(summary.finished_at),
            "total": summary.total,
            "online": summary.online,
            "offline": summary.offline,
            "sample_hidden": summary.sample_hidden,
            "hidden_sample_note": HIDDEN_SAMPLE_EXPLANATION if summary.sample_hidden else None,
            "new_sightings": summary.new_sightings,
            "updated_sightings": summary.updated_sightings,
            "parse_errors": [
                {"line": line, "text": text, "error": err} for line, text, err in summary.parse_errors
            ],
            "results": [_scan_result_dict(r) for r in summary.results],
        }
        typer.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not quiet:
        _print_scan_table(summary.results, state)
    _print_cycle_summary(summary, state)
    return 0


def _scan_result_dict(result: ScanResult) -> dict:
    data: dict = {
        "address": result.target.address,
        "label": result.target.label,
        "online": result.online,
        "error": result.error,
        "error_kind": result.error_kind,
    }
    if result.online and result.status is not None:
        s = result.status
        data.update(
            {
                "players_online": s.players_online,
                "players_max": s.players_max,
                "sample_visible": s.sample_visible,
                "sample_hidden": not s.sample_visible,
                "hidden_sample_note": HIDDEN_SAMPLE_EXPLANATION if not s.sample_visible else None,
                "version": s.version_name,
                "motd": s.motd,
                "latency_ms": round(s.latency_ms, 1) if s.latency_ms is not None else None,
                "players": [{"name": p.name, "uuid": p.uuid} for p in (s.sample or ())],
            }
        )
    return data


@app.command()
def find(
    ctx: typer.Context,
    names: list[str] = typer.Argument(
        ..., metavar="JUGADOR...", help="Uno o varios nombres/UUIDs (separados por espacios o por comas)."
    ),
    partial: bool = typer.Option(
        False, "--partial", "-p", help="Busca coincidencias parciales del nombre."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
    history: bool = typer.Option(
        False, "--history", "-H", help="Muestra también cada visita individual (sesiones)."
    ),
) -> None:
    """Busca uno o varios jugadores y muestra los servidores donde están o han estado.

    Ejemplos:

      mctracker find Bobycraft
      mctracker find Bobycraft OtroJugador
      mctracker find Bobycraft,OtroJugador --partial --history
    """
    state = _state(ctx)
    settings = state.settings

    queries = split_player_queries(names)
    if not queries:
        err_console.print("[red]Indica al menos un nombre de jugador o UUID.[/red]")
        raise typer.Exit(code=2)

    async def run() -> tuple[list[PlayerSearchEntry], list[dict]]:
        if not Path(settings.db_path).exists():
            raise DatabaseError(
                f"no existe la base de datos {settings.db_path}. Ejecuta antes: mctracker scan"
            )
        async with Database(settings.db_path, gap_limit=settings.gap_limit) as db:
            entries = await db.find_players(queries, partial=partial)
            hidden = await db.hidden_sample_servers()
            return entries, hidden

    try:
        entries, hidden_servers = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)
        return  # pragma: no cover

    not_found = [e.query for e in entries if not e.found]

    if json_output:
        # Compatibilidad: con un único término se mantiene la lista plana de
        # jugadores (formato original). Con varios, se devuelve una entrada por
        # término (incluidos los no encontrados). El aviso de lista oculta va a
        # stderr para no romper el JSON.
        if len(entries) == 1:
            payload: list[dict] = [p.to_dict() for p in entries[0].players]
            found_any = entries[0].found
        else:
            payload = [e.to_dict() for e in entries]
            found_any = any(e.found for e in entries)
        typer.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2))
        if not_found:
            _print_hidden_sample_advice(hidden_servers, out=err_console)
        raise typer.Exit(code=0 if found_any else 1)

    any_found = False
    for entry in entries:
        for player in entry.players:
            any_found = True
            _print_player(player, state, show_sessions=history, query=entry.query)

    if not_found:
        _print_not_found(not_found, partial=partial, hidden_servers=hidden_servers)

    raise typer.Exit(code=0 if any_found else 1)


def _print_hidden_sample_advice(
    hidden_servers: list[dict], *, out: Console | None = None
) -> None:
    """Explica por qué en algunos servidores no aparecen nombres de jugadores.

    Con servidores que ocultan la lista (``sample_hidden``) enumera cuáles son
    (recortado si hay muchos) y por qué no se puede confirmar quién está dentro;
    si no hay ninguno en la base de datos, recuerda que los grandes (Hypixel,
    CubeCraft…) lo hacen a propósito.
    """
    target = out or console
    note = hidden_sample_note(hidden_servers)
    if note is not None:
        target.print(f"[yellow]Aviso:[/yellow] {note}")
    else:
        target.print(f"[dim]{GENERIC_HIDDEN_HINT}[/dim]")


def _print_not_found(queries: list[str], *, partial: bool, hidden_servers: list[dict]) -> None:
    names = ", ".join(f"[bold]{q}[/bold]" for q in queries)
    if len(queries) == 1:
        console.print(f"[yellow]No se ha encontrado a[/yellow] {names} en la base de datos.")
    else:
        console.print(f"[yellow]No se han encontrado en la base de datos:[/yellow] {names}")
    if not partial:
        console.print("[dim]Prueba con --partial para buscar nombres que contengan ese texto.[/dim]")
    _print_hidden_sample_advice(hidden_servers)


def _print_player(
    player: PlayerResult, state: CliState, *, show_sessions: bool, query: str | None = None
) -> None:
    header = Text()
    header.append(player.name, style="bold cyan")
    if player.uuid:
        header.append(f"  uuid: {player.uuid}", style="dim")
    online = player.online_sightings
    if online:
        header.append(f"  ● conectado ahora en {len(online)} servidor(es)", style="bold green")
    else:
        header.append("  ○ no conectado ahora", style="dim")
    title = "Jugador"
    if query is not None and query.casefold() != player.name.casefold():
        title = f"Jugador · búsqueda «{query}»"
    console.print(Panel(header, title=title, title_align="left", border_style="cyan"))

    if online:
        where = Text()
        where.append("Conectado ahora en: ", style="bold green")
        for index, sighting in enumerate(online):
            if index:
                where.append(" · ")
            where.append(sighting.label or sighting.address, style="bold")
            if sighting.label:
                where.append(f" ({sighting.address})", style="dim")
        console.print(where)

    console.print(
        f"Primera vez visto: [bold]{_ts(state, player.first_seen)}[/bold] ({fmt_ago(player.first_seen)})"
        f" · Última vez: [bold]{_ts(state, player.last_seen)}[/bold] ({fmt_ago(player.last_seen)})"
        f" · Duración total: [bold]{fmt_duration(player.total_seconds)}[/bold]"
        f" · Visitas: [bold]{player.visits}[/bold]"
        f" · Servidores: [bold]{len(player.sightings)}[/bold]"
    )

    table = Table(header_style="bold", box=None, title="Servidores donde ha sido visto", title_justify="left")
    table.add_column("Servidor", no_wrap=True)
    table.add_column("Primera vez", no_wrap=True)
    table.add_column("Última vez", no_wrap=True)
    table.add_column("Duración total", no_wrap=True)
    table.add_column("Visitas", justify="right")
    table.add_column("Estado", no_wrap=True)
    for sighting in sorted(player.sightings, key=lambda s: (not s.online_now, -s.last_seen)):
        label = Text()
        if sighting.label:
            label.append(sighting.label, style="bold")
            label.append(f"\n{sighting.address}", style="dim")
        else:
            label.append(sighting.address)
        last_cell = Text(_ts(state, sighting.last_seen))
        last_cell.append(f"\n{fmt_ago(sighting.last_seen)}", style="dim")
        status = Text("conectado ahora", style="bold green") if sighting.online_now else Text("—", style="dim")
        table.add_row(
            label,
            _ts(state, sighting.first_seen),
            last_cell,
            fmt_duration(sighting.total_seconds),
            str(sighting.visits),
            status,
        )
    console.print(table)

    if show_sessions:
        for sighting in sorted(player.sightings, key=lambda s: (not s.online_now, -s.last_seen)):
            title = sighting.label or sighting.address
            sess_table = Table(
                header_style="bold dim",
                box=None,
                title=f"Historial en {title}",
                title_justify="left",
            )
            sess_table.add_column("Desde", no_wrap=True)
            sess_table.add_column("Hasta", no_wrap=True)
            sess_table.add_column("Duración", no_wrap=True)
            for session in sighting.sessions:
                sess_table.add_row(
                    fmt_ts(session.first_seen, utc=state.utc, seconds=True),
                    fmt_ts(session.last_seen, utc=state.utc, seconds=True),
                    fmt_duration(session.last_seen - session.first_seen),
                )
            console.print(sess_table)


@app.command()
def servers(ctx: typer.Context, json_output: bool = typer.Option(False, "--json", help="Salida JSON.")) -> None:
    """Lista los servidores registrados y su último estado conocido."""
    state = _state(ctx)

    async def run() -> list[ServerRow]:
        if not Path(state.settings.db_path).exists():
            raise DatabaseError(
                f"no existe la base de datos {state.settings.db_path}. Ejecuta antes: mctracker scan"
            )
        async with Database(state.settings.db_path, gap_limit=state.settings.gap_limit) as db:
            return await db.list_servers()

    try:
        rows = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)
        return  # pragma: no cover

    if json_output:
        typer.echo(jsonlib.dumps([r.to_dict() for r in rows], ensure_ascii=False, indent=2))
        return

    if not rows:
        console.print("[yellow]Todavía no hay servidores registrados. Ejecuta:[/yellow] mctracker scan")
        return

    table = Table(header_style="bold cyan", box=None, title="Servidores", title_justify="left")
    table.add_column("Servidor", no_wrap=True)
    table.add_column("Estado", no_wrap=True)
    table.add_column("Jugadores", justify="right", no_wrap=True)
    table.add_column("Versión", style="dim", no_wrap=True)
    table.add_column("Último escaneo", no_wrap=True)
    table.add_column("Jugadores vistos", justify="right")
    for row in rows:
        label = Text()
        if row.label:
            label.append(row.label, style="bold")
            label.append(f"\n{row.address}", style="dim")
        else:
            label.append(row.address)
        if row.last_online:
            status = Text("online", style="bold green")
        else:
            status = Text("offline", style="bold red")
            if row.last_error:
                status.append(f"\n{row.last_error}", style="dim red")
        players = f"{row.players_online}/{row.players_max}" if row.players_online is not None else "—"
        if row.sample_hidden:
            players += " (oculta)"
        last_scan = Text(_ts(state, row.last_scan_at))
        last_scan.append(f"\n{fmt_ago(row.last_scan_at)}", style="dim")
        table.add_row(label, status, players, row.version or "—", last_scan, str(row.players_known))
    console.print(table)


@app.command()
def players(
    ctx: typer.Context,
    search: Optional[str] = typer.Option(None, "--search", "-q", help="Filtra por nombre (parcial)."),
    limit: int = typer.Option(50, "--limit", "-n", help="Número máximo de jugadores."),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Lista los jugadores conocidos por la base de datos."""
    state = _state(ctx)

    async def run() -> list[dict]:
        if not Path(state.settings.db_path).exists():
            raise DatabaseError(
                f"no existe la base de datos {state.settings.db_path}. Ejecuta antes: mctracker scan"
            )
        async with Database(state.settings.db_path, gap_limit=state.settings.gap_limit) as db:
            return await db.list_players(search=search, limit=limit)

    try:
        rows = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)
        return  # pragma: no cover

    if json_output:
        typer.echo(jsonlib.dumps(rows, ensure_ascii=False, indent=2))
        return

    if not rows:
        console.print("[yellow]No hay jugadores registrados todavía.[/yellow]")
        return

    table = Table(header_style="bold cyan", box=None, title="Jugadores conocidos", title_justify="left")
    table.add_column("Nombre", style="bold")
    table.add_column("UUID", style="dim")
    table.add_column("Servidores", justify="right")
    table.add_column("Visitas", justify="right")
    table.add_column("Visto por última vez", no_wrap=True)
    for row in rows:
        last = Text(_ts(state, row["last_seen"]))
        last.append(f"\n{fmt_ago(row['last_seen'])}", style="dim")
        table.add_row(row["name"], row["uuid"] or "—", str(row["servers"]), str(row["visits"]), last)
    console.print(table)


@app.command()
def server(
    ctx: typer.Context,
    address: str = typer.Argument(..., help="Dirección del servidor, p. ej. mc.hypixel.net:25565"),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Muestra los jugadores vistos en un servidor concreto."""
    state = _state(ctx)

    async def run() -> list[dict]:
        if not Path(state.settings.db_path).exists():
            raise DatabaseError(
                f"no existe la base de datos {state.settings.db_path}. Ejecuta antes: mctracker scan"
            )
        async with Database(state.settings.db_path, gap_limit=state.settings.gap_limit) as db:
            return await db.server_players(address)

    try:
        rows = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)
        return  # pragma: no cover

    if json_output:
        typer.echo(jsonlib.dumps(rows, ensure_ascii=False, indent=2))
        return

    if not rows:
        console.print(
            f"[yellow]No hay jugadores registrados para[/yellow] [bold]{address}[/bold]. "
            "Comprueba la dirección con [bold]mctracker servers[/bold]."
        )
        raise typer.Exit(code=1)

    table = Table(
        header_style="bold cyan", box=None, title=f"Jugadores vistos en {address}", title_justify="left"
    )
    table.add_column("Nombre", style="bold")
    table.add_column("UUID", style="dim")
    table.add_column("Primera vez", no_wrap=True)
    table.add_column("Última vez", no_wrap=True)
    table.add_column("Visitas", justify="right")
    table.add_column("Estado", no_wrap=True)
    for row in rows:
        last = Text(_ts(state, row["last_seen"]))
        last.append(f"\n{fmt_ago(row['last_seen'])}", style="dim")
        status = Text("conectado ahora", style="bold green") if row["online_now"] else Text("—", style="dim")
        table.add_row(
            row["name"], row["uuid"] or "—", _ts(state, row["first_seen"]), last, str(row["visits"]), status
        )
    console.print(table)


@app.command()
def stats(ctx: typer.Context, json_output: bool = typer.Option(False, "--json", help="Salida JSON.")) -> None:
    """Resumen general de la base de datos."""
    state = _state(ctx)

    async def run() -> dict:
        if not Path(state.settings.db_path).exists():
            raise DatabaseError(
                f"no existe la base de datos {state.settings.db_path}. Ejecuta antes: mctracker scan"
            )
        async with Database(state.settings.db_path, gap_limit=state.settings.gap_limit) as db:
            return await db.stats()

    try:
        data = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)
        return  # pragma: no cover

    if json_output:
        typer.echo(jsonlib.dumps(data, ensure_ascii=False, indent=2))
        return

    table = Table(header_style="bold cyan", box=None, show_header=False, title="Resumen", title_justify="left")
    table.add_column("Campo", style="bold")
    table.add_column("Valor")
    table.add_row("Servidores", f"{data['servers']} ({data['servers_online']} online en el último escaneo)")
    table.add_row("Jugadores únicos", f"{data['players']} ({data['players_with_uuid']} con UUID)")
    table.add_row("Avistamientos (sesiones)", str(data["sightings"]))
    table.add_row("Último escaneo", f"{_ts(state, data['last_scan_at'])} ({fmt_ago(data['last_scan_at'])})")
    table.add_row("Primer avistamiento", _ts(state, data["first_sighting_at"]))
    table.add_row("Último avistamiento", _ts(state, data["last_sighting_at"]))
    table.add_row("Base de datos", str(state.settings.db_path))
    console.print(table)


@app.command()
def check(
    ctx: typer.Context,
    target: str = typer.Argument(..., help="host[:puerto] a consultar."),
    save: bool = typer.Option(False, "--save", help="Guarda el resultado en la base de datos."),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Consulta un servidor suelto sin necesidad de servers.txt."""
    state = _state(ctx)
    s = state.settings
    try:
        parsed = parse_server_line(target)
    except ValueError as exc:
        err_console.print(f"[red]Dirección inválida:[/red] {exc}")
        raise typer.Exit(code=2)
    if parsed is None:
        err_console.print("[red]Dirección vacía.[/red]")
        raise typer.Exit(code=2)

    async def run() -> ScanResult:
        result = await check_server(parsed, timeout=s.timeout, use_srv=s.use_srv)
        if save:
            async with Database(s.db_path, gap_limit=s.gap_limit) as db:
                await db.record_scan(result)
        return result

    try:
        result = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        _handle_db_error(exc)
        return  # pragma: no cover

    if json_output:
        typer.echo(jsonlib.dumps(_scan_result_dict(result), ensure_ascii=False, indent=2))
        return

    if not result.online:
        console.print(f"[red]{parsed.address} está offline:[/red] {result.error}")
        raise typer.Exit(code=1)

    snapshot = result.status
    assert snapshot is not None
    body = Text()
    body.append("Estado:   ", style="bold")
    body.append("online\n", style="green")
    body.append("Jugadores: ", style="bold")
    body.append(f"{snapshot.players_online}/{snapshot.players_max}\n")
    body.append("Versión:   ", style="bold")
    body.append(f"{snapshot.version_name or '—'}\n")
    body.append("Latencia:  ", style="bold")
    body.append(f"{snapshot.latency_ms:.0f} ms\n" if snapshot.latency_ms is not None else "—\n")
    body.append("MOTD:      ", style="bold")
    body.append(f"{(snapshot.motd or '—').strip()}\n")
    if snapshot.sample is not None and len(snapshot.sample) > 0:
        body.append(f"Muestra ({len(snapshot.sample)}): ", style="bold")
        body.append(", ".join(p.name for p in snapshot.sample))
    elif snapshot.players_online == 0:
        body.append("Muestra:   ")
        body.append("sin jugadores conectados", style="dim")
    else:
        body.append("Muestra:   ")
        body.append("el servidor oculta la lista de jugadores", style="yellow")
    console.print(Panel(body, title=parsed.label or parsed.address, title_align="left", border_style="green"))
    if not snapshot.sample_visible:
        note = hidden_sample_note([{"address": parsed.address, "label": parsed.label}])
        if note is not None:
            console.print(f"[yellow]Aviso:[/yellow] {note}")
    if save:
        console.print(f"[green]Guardado[/green] en {s.db_path}")


# --------------------------------------------------------------------------- #
# Catálogos públicos: descubrir servidores en el mundo entero
# --------------------------------------------------------------------------- #
async def _find_entries(
    db: Database, queries: list[str], *, partial: bool
) -> tuple[list[PlayerSearchEntry], list[dict]]:
    """Busca los jugadores en la BD y devuelve también los servidores con lista oculta."""
    entries = await db.find_players(queries, partial=partial)
    hidden = await db.hidden_sample_servers()
    return entries, hidden


def _print_fetch_stats(stats: FetchStats, *, console_prefix: str = "") -> None:
    if stats.skipped:
        console.print(
            f"[yellow]{console_prefix}{stats.source}:[/yellow] [dim]omitida — {stats.note}[/dim]"
        )
        return
    if stats.error:
        console.print(
            f"[yellow]{console_prefix}{stats.source}:[/yellow] [red]{stats.error}[/red] "
            f"[dim]({stats.fetched} leídas)[/dim]"
        )
    else:
        extra = f" · {stats.note}" if stats.note else ""
        more = ", hay más páginas" if stats.truncated else ""
        console.print(
            f"[green]{console_prefix}{stats.source}:[/green] {stats.valid} servidores "
            f"[dim]({stats.fetched} leídas, {stats.duplicates} repetidas, {stats.pages} páginas{more}{extra})[/dim]"
        )


@app.command()
def discover(
    ctx: typer.Context,
    source: Optional[str] = typer.Option(
        None,
        "--source",
        "-S",
        help="Catálogo(s): all (todo), scanners (escáneres), hosting (Minehut…) o ids separados por comas.",
    ),
    limit: Optional[int] = typer.Option(
        None, "--limit", "-l", help="Máximo de servidores a descargar (p. ej. 100000)."
    ),
    out: Optional[Path] = typer.Option(
        None,
        "--out",
        "-o",
        help="Fichero de salida (por defecto, discovered.txt junto a servers.txt).",
    ),
    ip_range: Optional[str] = typer.Option(
        None, "--range", help="Rango CIDR IPv4 para generar ip:25565 (p. ej. 20.0.0.0/16)."
    ),
    full_ipv4: bool = typer.Option(
        False,
        "--full",
        help="Barre TODO el espacio IPv4 público (ip:25565, estilo slowstack). Usa siempre con --limit.",
    ),
    from_file: Optional[list[Path]] = typer.Option(
        None, "--from-file", help="Añade un fichero propio con formato servers.txt."
    ),
    http_timeout: float = typer.Option(15.0, "--http-timeout", help="Timeout por petición HTTP (s)."),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Descarga los catálogos públicos y guarda todos los servidores que encuentra.

    Ejemplos:

      mctracker discover                       # todo lo que haya en todos los catálogos
      mctracker discover --limit 100000        # como mucho 100 000 servidores
      mctracker discover --source ccl          # solo el catálogo agregado de GitHub
    """
    state = _state(ctx)
    settings = state.settings
    out_path = out if out is not None else settings.discovered_path

    if not json_output:
        ids = source if isinstance(source, str) and source.strip() else "all"
        console.print(f"[bold]Buscando servidores en los catálogos públicos[/bold] ({ids})…")

    def progress(name: str, stats: FetchStats | None) -> None:
        if json_output or stats is None:
            return
        _print_fetch_stats(stats, console_prefix="  ")

    if full_ipv4 and limit is None and not json_output:
        console.print(
            "[yellow]Aviso:[/yellow] --full sin --limit son ~3 700 millones de IPs. "
            "Se recomienda: mctracker discover --full --limit 100000"
        )
    try:
        report: DiscoveryReport = download_catalog(
            source,
            limit=limit,
            timeout=http_timeout,
            ip_range=ip_range,
            from_files=from_file or [],
            progress=progress,
            full_ipv4=full_ipv4,
        )
    except KeyError as exc:
        err_console.print(f"[red]Catálogo desconocido:[/red] {exc.args[0]!r}")
        err_console.print("[dim]Usa: mctracker sources[/dim]")
        raise typer.Exit(code=2)

    try:
        write_download_file(report.entries, out_path, sources=report.sources)
    except OSError as exc:
        err_console.print(f"[red]No se pudo escribir {out_path}:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        payload = {
            "sources": report.sources,
            "fetched": report.fetched,
            "valid": report.valid,
            "total": report.total,
            "duplicates_removed": report.duplicates,
            "seconds": round(report.seconds, 2),
            "out": str(out_path),
            "errors": [{"source": s.source, "error": s.error} for s in report.errors],
            "skipped": [{"source": s.source, "note": s.note} for s in report.stats if s.skipped],
        }
        typer.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2))
        return

    if report.total == 0:
        console.print("[yellow]No se encontró ningún servidor.[/yellow] Revisa los errores de arriba.")
        raise typer.Exit(code=1)

    console.print()
    console.print(
        f"[bold green]{report.total} servidores[/bold green] guardados en [bold]{out_path}[/bold] "
        f"[dim]({report.valid} leídos, {report.duplicates} repetidos eliminados, {report.seconds:.1f} s)[/dim]"
    )
    if report.errors:
        console.print(
            f"[yellow]Ojo:[/yellow] {len(report.errors)} catálogo(s) fallaron; se guardaron los demás."
        )
    console.print(
        f"[dim]Ahora escanéalos con:[/dim] mctracker scan --servers {out_path} --once "
        f"[dim]o directamente[/dim] mctracker world"
    )


@app.command("sources")
def sources_cmd(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Lista los catálogos públicos de servidores disponibles."""
    catalogues = list_sources()
    if json_output:
        typer.echo(
            jsonlib.dumps(
                [
                    {"id": s.id, "name": s.name, "homepage": s.homepage, "per_page": s.per_page}
                    for s in catalogues
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    table = Table(
        header_style="bold cyan", box=None, title="Catálogos y escáneres de servidores", title_justify="left"
    )
    table.add_column("Id", style="bold", no_wrap=True)
    table.add_column("Qué es")
    table.add_column("Web", style="dim")
    for source in catalogues:
        table.add_row(source.id, source.name, source.homepage or "—")
    console.print(table)
    console.print(
        "[dim]Grupos:[/dim] --source scanners [dim](escáneres globales) ·[/dim] "
        "--source hosting [dim](servidores gratuitos tipo Minehut) ·[/dim] --source all [dim](todo)[/dim]"
    )
    console.print(
        "[dim]Claves opcionales:[/dim] MCTRACKER_SLOWSTACK_KEY · MCTRACKER_BREAKBLOCKS_KEY · "
        "MCTRACKER_TLS_STRICT=1 [dim](no aceptar certificados caducados)[/dim]"
    )
    console.print(
        "[dim]Ejemplos:[/dim] mctracker discover --source scanners [dim]·[/dim] mctracker world Bobycraft"
    )


@app.command()
def world(
    ctx: typer.Context,
    names: Optional[list[str]] = typer.Argument(
        None,
        metavar="JUGADOR...",
        help="Busca estos jugadores (por nombre o UUID) en todos los servidores.",
    ),
    name: Optional[str] = typer.Option(
        None, "--name", "-n", help="Igual que pasar jugadores como argumento (uno o varios, con comas)."
    ),
    limit: int = typer.Option(
        DEFAULT_WORLD_LIMIT,
        "--limit",
        "-l",
        help="Máximo de servidores a recorrer (100 000 = todo lo que se conozca).",
    ),
    source: Optional[str] = typer.Option(
        None,
        "--source",
        "-S",
        help="Fuentes: all (todo), scanners (escáneres), hosting (Minehut…) o ids separados por comas.",
    ),
    refresh: bool = typer.Option(
        True,
        "--refresh/--no-refresh",
        help="Descarga los catálogos antes de escanear (--no-refresh reutiliza discovered.txt).",
    ),
    full_ipv4: bool = typer.Option(
        False,
        "--full",
        help="Añade al barrido TODO el espacio IPv4 público (hasta --limit direcciones, estilo slowstack).",
    ),
    concurrency: Optional[int] = typer.Option(
        None, "--concurrency", "-c", help="Consultas simultáneas (por defecto 100 en modo mundial)."
    ),
    query_timeout: Optional[float] = typer.Option(
        None, "--query-timeout", "-t", help="Timeout por servidor en segundos (por defecto 3)."
    ),
    watch: bool = typer.Option(
        False, "--watch", "-w", help="Repite la búsqueda cada --interval segundos (modo vigilancia mundial)."
    ),
    interval: Optional[float] = typer.Option(
        None, "--interval", "-i", help="Segundos entre ciclos con --watch (por defecto 120)."
    ),
    cycles: Optional[int] = typer.Option(
        None, "--cycles", help="Número máximo de ciclos con --watch (por defecto: ilimitado)."
    ),
    partial: bool = typer.Option(
        False, "--partial", "-p", help="Busca coincidencias parciales del nombre."
    ),
    json_output: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Busca jugadores en TODOS los servidores del mundo (catálogos públicos).

    Descarga la lista mundial de servidores (hasta --limit, por defecto
    100 000), los consulta todos y muestra en cuáles aparece cada jugador.

    Ejemplos:

      mctracker world Bobycraft              # ¿en qué servidores del mundo está?
      mctracker world Bobycraft --partial    # nombres que contengan «Bobycraft»
      mctracker world --name A,B --limit 500 # solo los primeros 500 servidores
      mctracker world Bobycraft --watch      # vigila el mundo entero cada 2 min
      mctracker world Bobycraft --full --limit 100000   # + barrido IPv4 (estilo slowstack)
      MCTRACKER_SLOWSTACK_KEY=xxx mctracker world Bobycraft   # incluye slowstack
    """
    state = _state(ctx)
    settings = state.settings

    queries = split_player_queries(
        list(names or []) + ([name] if name else [])
    )
    if not queries:
        err_console.print(
            "[red]Indica al menos un nombre de jugador o UUID.[/red] "
            "Ejemplo: mctracker world Bobycraft"
        )
        raise typer.Exit(code=2)
    if limit < 1:
        err_console.print("[red]--limit debe ser al menos 1.[/red]")
        raise typer.Exit(code=2)

    dense = settings.with_overrides(
        concurrency=concurrency if concurrency is not None else DEFAULT_WORLD_CONCURRENCY,
        timeout=query_timeout if query_timeout is not None else DEFAULT_WORLD_TIMEOUT,
        interval=interval if interval is not None else settings.interval,
    )
    discovered = settings.discovered_path
    out_path = discovered

    async def run() -> int:
        from rich.progress import Progress

        from .servers_file import parse_servers_text

        targets_file = out_path
        if refresh:
            if not json_output:
                console.print(
                    f"[bold]1/2 Descargando servidores del mundo[/bold] ({source or 'all'}, "
                    f"hasta {limit})…"
                )

            def progress_cb(name: str, stats: FetchStats | None) -> None:
                if json_output or stats is None:
                    return
                _print_fetch_stats(stats, console_prefix="  ")

            report = await asyncio.to_thread(
                download_catalog,
                source,
                limit=limit,
                ip_range=None,
                progress=progress_cb,
                full_ipv4=full_ipv4,
            )
            write_download_file(report.entries, targets_file, sources=report.sources)
            total_world = report.total
        else:
            if not targets_file.exists():
                err_console.print(
                    f"[red]No existe {targets_file}.[/red] Ejecuta antes: mctracker discover"
                )
                return 2
            total_world = 0

        raw_targets, parse_errors = parse_servers_text(targets_file.read_text(encoding="utf-8"))
        all_targets = raw_targets[:limit]
        if not all_targets:
            err_console.print(
                f"[yellow]La lista mundial está vacía ({targets_file}).[/yellow] "
                "Prueba: mctracker discover"
            )
            return 2

        if not json_output:
            console.print(
                f"[bold]2/2 Consultando {len(all_targets)} servidores[/bold] "
                f"[dim]({dense.concurrency} a la vez, {dense.timeout:.1f} s por servidor)[/dim]"
            )

        world_cycles = 0
        while True:
            async with Database(dense.db_path, gap_limit=dense.gap_limit) as db:
                with Progress(
                    "[progress.description]{task.description}",
                    "[progress.percentage]{task.percentage:>3.0f}%",
                    "{task.completed}/{task.total}",
                    "[dim]{task.fields[online]} online · {task.fields[players]} jugadores[/dim]",
                    console=console,
                    transient=True,
                    disable=json_output,
                ) as progress:
                    task_id = progress.add_task(
                        "Buscando en el mundo",
                        total=len(all_targets),
                        online=0,
                        players=0,
                    )
                    counter = {"online": 0, "players": 0}

                    async def on_progress(done: int, total: int, result: ScanResult) -> None:
                        if result.online:
                            counter["online"] += 1
                            if result.status is not None:
                                counter["players"] += len(result.status.sample or ())
                        progress.update(
                            task_id,
                            completed=done,
                            online=counter["online"],
                            players=counter["players"],
                        )

                    summary = await run_batched_cycle(
                        db,
                        all_targets,
                        timeout=dense.timeout,
                        concurrency=dense.concurrency,
                        use_srv=dense.use_srv,
                        parse_errors=parse_errors,
                        batch_size=200,
                        on_progress=on_progress,
                        keep_results=False,
                    )

                entries, hidden = await _find_entries(db, queries, partial=partial)

            world_cycles += 1
            if json_output:
                payload = {
                    "world": {
                        "servers_queried": summary.total,
                        "online": summary.online,
                        "offline": summary.offline,
                        "players_seen": counter["players"],
                        "seconds": round(summary.duration_seconds, 1),
                        "from_catalog": total_world,
                        "targets_file": str(targets_file),
                    },
                    "queries": [e.to_dict() for e in entries],
                    "hidden_sample_servers": hidden,
                    "hidden_sample_note": hidden_sample_note(hidden),
                }
                typer.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2))
                found_any = any(e.found for e in entries)
                return 0 if found_any else 1

            console.print()
            console.print(
                f"[bold]Mundo:[/bold] {summary.total} servidores consultados · "
                f"[green]{summary.online} online[/green] · "
                f"[red]{summary.offline} offline[/red] · "
                f"{summary.players_recorded} jugadores vistos · "
                f"{summary.duration_seconds:.0f} s"
            )
            any_found = False
            for entry in entries:
                for player in entry.players:
                    any_found = True
                    _print_player(player, state, show_sessions=False, query=entry.query)
            not_found = [e.query for e in entries if not e.found]
            if not_found:
                _print_not_found(not_found, partial=partial, hidden_servers=hidden)
            elif summary.sample_hidden:
                console.print(
                    f"[dim]{summary.sample_hidden} servidores consultados ocultan la lista de "
                    "jugadores (Hypixel, CubeCraft…): publican cuánta gente hay, pero no los "
                    "nombres, así que ahí no se puede confirmar quién está.[/dim]"
                )
            if not any_found:
                console.print(
                    "[yellow]Ninguno de esos jugadores se ha visto en los servidores consultados.[/yellow]"
                )

            if not watch:
                return 0 if any_found else 1
            try:
                await asyncio.sleep(max(1.0, dense.interval - summary.duration_seconds))
            except asyncio.CancelledError:
                return 130
            if cycles is not None and world_cycles >= cycles:
                return 0 if any_found else 1

    try:
        code = asyncio.run(run())
    except KeyboardInterrupt:
        console.print("\n[dim]Detenido por el usuario.[/dim]")
        code = 130
    except DatabaseError as exc:
        err_console.print(f"[red]Error de base de datos:[/red] {exc}")
        code = 1
    raise typer.Exit(code=code)


def apply_web_env(settings: Settings, *, with_scan: bool) -> None:
    """Exporta la configuración al entorno que lee la app web (``MCTRACKER_*``)."""
    os.environ["MCTRACKER_DB"] = str(settings.db_path)
    os.environ["MCTRACKER_SERVERS"] = str(settings.servers_path)
    os.environ["MCTRACKER_TIMEOUT"] = str(settings.timeout)
    os.environ["MCTRACKER_CONCURRENCY"] = str(settings.concurrency)
    os.environ["MCTRACKER_INTERVAL"] = str(settings.interval)
    os.environ["MCTRACKER_SRV"] = "1" if settings.use_srv else "0"
    os.environ["MCTRACKER_SCAN_ON_START"] = "1" if with_scan else "0"


@app.command()
def serve(
    ctx: typer.Context,
    host: str = typer.Option("127.0.0.1", "--host", help="Interfaz de escucha (0.0.0.0 para exponer)."),
    port: int = typer.Option(8000, "--port", help="Puerto HTTP."),
    reload: bool = typer.Option(False, "--reload", help="Recarga automática (desarrollo)."),
    with_scan: bool = typer.Option(
        False, "--scan", help="Escanea periódicamente en segundo plano mientras la web está levantada."
    ),
    interval: Optional[float] = typer.Option(
        None, "--interval", "-i", help="Segundos entre escaneos con --scan (por defecto 120)."
    ),
) -> None:
    """Arranca la API/Web local con FastAPI y Uvicorn."""
    state = _state(ctx)

    settings = state.settings
    if interval is not None:
        settings = settings.with_overrides(interval=interval)

    apply_web_env(settings, with_scan=with_scan)

    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        err_console.print("[red]Falta uvicorn:[/red] pip install -r requirements.txt")
        raise typer.Exit(code=1) from exc

    import sys

    frozen = bool(getattr(sys, "frozen", False))
    if frozen and reload:
        # En el ejecutable de un solo archivo no hay código fuente que recargar.
        console.print("[yellow]--reload se ignora en el ejecutable autocontenido.[/yellow]")
        reload = False

    console.print(
        f"[green]Web/API en[/green] http://{host}:{port}  [dim](Ctrl+C para parar)[/dim]"
        + ("  · escáner en segundo plano activo" if with_scan else "")
    )
    if frozen:
        from .web.app import app as web_app

        uvicorn.run(web_app, host=host, port=port, log_level="info")
    else:
        uvicorn.run("mctracker.web.app:app", host=host, port=port, reload=reload, log_level="info")


@app.command()
def menu(ctx: typer.Context) -> None:
    """Abre el menú interactivo (pensado para el ejecutable: sin escribir comandos)."""
    state = _state(ctx)
    from .menu import run_menu

    raise typer.Exit(code=run_menu(state.settings))
