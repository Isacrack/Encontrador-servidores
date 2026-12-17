"""Menú interactivo de mctracker (pensado para el ejecutable de Windows/macOS).

Permite usar la herramienta **sin escribir comandos**: una lista numerada donde
se elige qué hacer (inicializar, escanear una vez o en modo vigilancia, buscar
jugadores, ver servidores/jugadores/resumen, abrir la web local, consultar un
servidor suelto) y luego volver al menú.

Se abre con ``mctracker menu`` o directamente al lanzar el ejecutable sin
argumentos (``Mctracker-0.8.0-Windows.exe`` con doble clic).
"""

from __future__ import annotations

import webbrowser

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import __version__
from .config import Settings

APP_NAME = "mctracker"

MENU_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("1", "Inicializar", "Crea la base de datos y un servers.txt de ejemplo."),
    ("2", "Escanear una vez", "Consulta ahora los servidores de servers.txt."),
    ("3", "Vigilar (cada 2 min)", "Escanea cada 2 minutos hasta que pulses Ctrl+C."),
    ("4", "Buscar jugador", "Busca uno o varios jugadores (por nombre o UUID)."),
    ("5", "Ver servidores", "Lista los servidores vigilados y su último estado."),
    ("6", "Ver jugadores", "Lista los jugadores conocidos."),
    ("7", "Resumen", "Estadísticas generales de la base de datos."),
    ("8", "Abrir la web local", "Levanta la web/API en http://127.0.0.1:8000 y abre el navegador."),
    ("9", "Consultar un servidor", "Pregunta por un servidor suelto (host[:puerto])."),
    ("10", "Buscar en todo el mundo", "Descarga TODOS los servidores públicos (hasta 100 000) y busca un jugador."),
    ("0", "Salir", "Cierra el menú."),
)


def _console() -> Console:
    # legacy_windows=False permite las cajas Unicode del panel también en consolas de Windows
    # (el ejecutable fuerza UTF-8 en la consola al arrancar).
    return Console(highlight=False, soft_wrap=False, legacy_windows=False)


def render_menu(settings: Settings) -> Panel:
    """Construye el panel con las opciones y la configuración actual."""
    table = Table(show_header=True, header_style="bold cyan", box=None, padding=(0, 1))
    table.add_column("Nº", style="bold", width=2, justify="right")
    table.add_column("Opción", style="bold", no_wrap=True)
    table.add_column("Qué hace", style="dim")
    for key, title, desc in MENU_ITEMS:
        table.add_row(key, title, desc)

    body = Table.grid(padding=(0, 1))
    body.add_row(table)
    body.add_row("")
    body.add_row(
        f"[dim]Base de datos:[/dim] {settings.db_path} · [dim]servidores:[/dim] {settings.servers_path}"
    )
    return Panel(
        body,
        title=f"{APP_NAME} {__version__} · menú",
        subtitle="Escribe el número de una opción y pulsa Enter",
        border_style="cyan",
        title_align="left",
        subtitle_align="left",
    )


def _ask(console: Console, prompt: str, *, default: str = "") -> str:
    """Pregunta al usuario; devuelve ``default`` si pulsa Enter o si no hay consola."""
    suffix = f" [{default}]" if default else ""
    try:
        answer = console.input(f"[bold cyan]{prompt}[/bold cyan]{suffix}: ")
    except (EOFError, KeyboardInterrupt):
        return ""
    return answer.strip() or default


def _run_cli(console: Console, args: list[str]) -> int:
    """Ejecuta un subcomando de la CLI dentro del mismo proceso.

    Se invoca la app de Typer con ``standalone_mode=False`` para que no llame a
    ``sys.exit`` y se pueda volver al menú; se capturan las excepciones de
    Click/Typer para traducirlas a un código de salida.
    """
    from .cli import app as cli_app

    try:
        result = cli_app(args=args, prog_name=APP_NAME, standalone_mode=False)
    except KeyboardInterrupt:
        raise  # Ctrl+C durante un escaneo: se gestiona en el bucle del menú
    except typer.Exit as exc:  # pragma: no cover - typer.Exit hereda de click.exceptions.Exit
        return int(getattr(exc, "exit_code", 0) or 0)
    except BaseException as exc:  # noqa: BLE001 - click exceptions no heredan de Exception estándar
        exit_code = getattr(exc, "exit_code", None)
        if exit_code is None:
            exit_code = getattr(exc, "code", 1)
        try:
            exit_code = int(exit_code)
        except (TypeError, ValueError):
            exit_code = 1
        if exit_code == 2:
            console.print("[yellow]Faltan datos o el comando no es válido.[/yellow]")
        return exit_code
    if result is None:
        return 0
    try:
        return int(result)
    except (TypeError, ValueError):
        return 0


def _open_browser(url: str, console: Console) -> None:
    console.print(f"[green]Web/API en[/green] {url}  [dim](pulsa Ctrl+C o elige 0 en el menú para parar)[/dim]")
    try:
        webbrowser.open(url, new=2)
    except Exception:  # noqa: BLE001 - si no hay navegador, se muestra la URL igualmente
        console.print(f"[dim]Abre {url} en tu navegador.[/dim]")


def _serve_web(console: Console, settings: Settings) -> int:
    """Levanta la web local (con escáner en segundo plano) y abre el navegador."""
    from .cli import apply_web_env

    try:
        import uvicorn
    except ImportError:  # pragma: no cover
        console.print("[red]Falta uvicorn:[/red] instala las dependencias del proyecto.")
        return 1

    apply_web_env(settings, with_scan=True)
    host, port = "127.0.0.1", 8000
    url = f"http://{host}:{port}"

    import asyncio
    import threading

    async def _open() -> None:
        await asyncio.sleep(1.0)
        _open_browser(url, console)

    def _start_browser() -> None:
        asyncio.run(_open())

    from .web.app import app as web_app

    browser_thread = threading.Thread(target=_start_browser, daemon=True)
    browser_thread.start()
    console.print(f"[green]Web/API en[/green] {url}  [dim](Ctrl+C para volver al menú)[/dim]")
    try:
        uvicorn.run(web_app, host=host, port=port, log_level="warning")
    except KeyboardInterrupt:
        pass
    return 0


def _do_init(console: Console, db: str, servers: str) -> int:
    return _run_cli(console, ["--db", db, "--servers", servers, "init"])


def _do_scan(console: Console, db: str, servers: str, *, watch: bool) -> int:
    args = ["--db", db, "--servers", servers, "scan"]
    args.append("--watch" if watch else "--once")
    if watch:
        try:
            return _run_cli(console, args)
        except KeyboardInterrupt:
            return 130
    return _run_cli(console, args)


def _do_find(console: Console, db: str, servers: str) -> int:
    names = _ask(console, "Nombre(s) del jugador (separa con comas o espacios)")
    if not names:
        console.print("[yellow]No has escrito ningún nombre.[/yellow]")
        return 0
    return _run_cli(console, ["--db", db, "--servers", servers, "find", names, "--history"])


def _do_servers(console: Console, db: str, servers: str) -> int:
    return _run_cli(console, ["--db", db, "--servers", servers, "servers"])


def _do_players(console: Console, db: str, servers: str) -> int:
    return _run_cli(console, ["--db", db, "--servers", servers, "players"])


def _do_stats(console: Console, db: str, servers: str) -> int:
    return _run_cli(console, ["--db", db, "--servers", servers, "stats"])


def _do_check(console: Console, db: str, servers: str) -> int:
    target = _ask(console, "Dirección del servidor (host[:puerto])")
    if not target:
        console.print("[yellow]No has escrito ninguna dirección.[/yellow]")
        return 0
    return _run_cli(console, ["--db", db, "--servers", servers, "check", target])


def _do_world(console: Console, db: str, servers: str) -> int:
    """Descarga el catálogo mundial (hasta 100 000) y busca jugadores en él."""
    names = _ask(console, "Nombre(s) del jugador a buscar en TODO el mundo")
    if not names:
        console.print("[yellow]No has escrito ningún nombre.[/yellow]")
        return 0
    console.print(
        "[dim]Se descargan los catálogos públicos (escáneres, Minehut, directorios) y se "
        "consultan hasta 100 000 servidores (puede tardar bastante). Ctrl+C para cancelar.[/dim]"
    )
    return _run_cli(
        console,
        ["--db", db, "--servers", servers, "world", names, "--limit", "100000"],
    )


def run_menu(settings: Settings, *, console: Console | None = None) -> int:
    """Bucle principal del menú. Devuelve el código de salida (0 al salir con 0)."""
    console = console or _console()
    db = str(settings.db_path)
    servers = str(settings.servers_path)

    handlers = {
        "1": lambda: _do_init(console, db, servers),
        "2": lambda: _do_scan(console, db, servers, watch=False),
        "3": lambda: _do_scan(console, db, servers, watch=True),
        "4": lambda: _do_find(console, db, servers),
        "5": lambda: _do_servers(console, db, servers),
        "6": lambda: _do_players(console, db, servers),
        "7": lambda: _do_stats(console, db, servers),
        "8": lambda: _serve_web(console, settings),
        "9": lambda: _do_check(console, db, servers),
        "10": lambda: _do_world(console, db, servers),
    }

    while True:
        console.print(render_menu(settings))
        choice = _ask(console, "Opción", default="0")
        if choice in ("0", "q", "salir", "exit", ""):
            console.print(f"[dim]Hasta luego. ({APP_NAME} {__version__})[/dim]")
            return 0
        handler = handlers.get(choice)
        if handler is None:
            console.print(f"[yellow]Opción no válida: {choice!r}. Elige un número del 0 al 10.[/yellow]")
            continue
        try:
            code = handler()
        except KeyboardInterrupt:
            console.print("\n[dim]Cancelado.[/dim]")
            continue
        if code not in (0, None):
            console.print(f"[dim](la operación terminó con código {code})[/dim]")
        console.print()
