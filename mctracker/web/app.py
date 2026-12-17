"""API REST y web local para consultar el historial de jugadores.

Arranque::

    mctracker serve --port 8000            # solo consulta
    mctracker serve --port 8000 --scan     # además escanea en segundo plano
    uvicorn mctracker.web.app:app --port 8000
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from .. import __version__
from ..config import Settings
from ..database import DEFAULT_STALE_AFTER, Database, DatabaseError
from ..formatting import fmt_iso, fmt_ts
from ..normalize import split_player_queries
from ..notices import GENERIC_HIDDEN_HINT, hidden_sample_note
from ..scanner import CycleSummary, scan_forever
from ..servers_file import ServersFileError

def _static_dir() -> Path:
    """Carpeta de la interfaz web (también funciona en el ejecutable de PyInstaller)."""
    import sys

    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        bundled = Path(bundle_dir) / "mctracker" / "web" / "static"
        if bundled.is_dir():
            return bundled
    return Path(__file__).parent / "static"


STATIC_DIR = _static_dir()
INDEX_FILE = STATIC_DIR / "index.html"


class AppState:
    """Estado compartido de la aplicación web."""

    def __init__(self) -> None:
        self.settings: Settings = Settings()
        self.db: Database | None = None
        self.scan_task: asyncio.Task[int] | None = None
        self.last_scan_summary: dict[str, Any] | None = None
        self.scan_lock = asyncio.Lock()

    @property
    def database(self) -> Database:
        if self.db is None:  # pragma: no cover - sólo si se usa la app sin lifespan
            raise HTTPException(status_code=503, detail="base de datos no inicializada")
        return self.db


state = AppState()


def _serialize_sighting(s: dict[str, Any]) -> dict[str, Any]:
    out = dict(s)
    out["first_seen_iso"] = fmt_iso(s["first_seen"])
    out["last_seen_iso"] = fmt_iso(s["last_seen"])
    out["sessions"] = [
        {
            **sess,
            "first_seen_iso": fmt_iso(sess["first_seen"]),
            "last_seen_iso": fmt_iso(sess["last_seen"]),
        }
        for sess in s.get("sessions", [])
    ]
    return out


def _serialize_player(p: dict[str, Any]) -> dict[str, Any]:
    return {
        **p,
        "first_seen_iso": fmt_iso(p["first_seen"]),
        "last_seen_iso": fmt_iso(p["last_seen"]),
        "sightings": [_serialize_sighting(s) for s in p.get("sightings", [])],
    }


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = Settings.from_env()
    state.settings = settings
    state.db = await Database(settings.db_path, gap_limit=settings.gap_limit).connect()
    start_scanner = _env_flag("MCTRACKER_SCAN_ON_START")
    if start_scanner:
        state.scan_task = asyncio.create_task(_run_scanner(settings))
    try:
        yield
    finally:
        if state.scan_task is not None:
            state.scan_task.cancel()
            try:
                await state.scan_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if state.db is not None:
            await state.db.close()
            state.db = None


def _env_flag(name: str) -> bool:
    import os

    return (os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


async def _run_scanner(settings: Settings) -> int:
    """Bucle de escaneo en segundo plano (modo ``serve --scan``)."""
    assert state.db is not None

    def on_end(summary: CycleSummary) -> None:
        state.last_scan_summary = {
            "finished_at": fmt_iso(summary.finished_at),
            "total": summary.total,
            "online": summary.online,
            "offline": summary.offline,
            "sample_hidden": summary.sample_hidden,
            "hidden_sample_note": hidden_sample_note(
                [
                    {"address": r.target.address, "label": r.target.label}
                    for r in summary.results
                    if r.online and r.status is not None and not r.status.sample_visible
                ]
            ),
            "new_sightings": summary.new_sightings,
            "updated_sightings": summary.updated_sightings,
        }

    while True:
        try:
            await scan_forever(state.db, settings, max_cycles=1, once=True, on_cycle_end=on_end)
        except ServersFileError:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - el escáner nunca debe tumbar la web
            pass
        try:
            await asyncio.sleep(settings.interval)
        except asyncio.CancelledError:
            raise


app = FastAPI(
    title="mctracker",
    description="Historial de jugadores vistos en servidores de Minecraft Java Edition.",
    version=__version__,
    lifespan=lifespan,
)


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    if not INDEX_FILE.exists():  # pragma: no cover
        raise HTTPException(status_code=404, detail="no se encontró la interfaz web")
    return FileResponse(INDEX_FILE, media_type="text/html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "version": __version__, "time": fmt_iso(int(time.time()))}


@app.get("/api/stats")
async def api_stats() -> dict[str, Any]:
    data = await state.database.stats()
    data["last_scan_at_iso"] = fmt_iso(data.get("last_scan_at"))
    data["first_sighting_at_iso"] = fmt_iso(data.get("first_sighting_at"))
    data["last_sighting_at_iso"] = fmt_iso(data.get("last_sighting_at"))
    data["scan_interval"] = state.settings.interval
    data["scanner_running"] = bool(state.scan_task and not state.scan_task.done())
    data["last_scan_summary"] = state.last_scan_summary
    return data


@app.get("/api/players")
async def api_players(
    search: Optional[str] = Query(None, description="Filtro parcial por nombre"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    rows = await state.database.list_players(search=search, limit=limit, offset=offset)
    for row in rows:
        row["first_seen_iso"] = fmt_iso(row["first_seen"])
        row["last_seen_iso"] = fmt_iso(row["last_seen"])
    return {"count": len(rows), "players": rows}


def _serialize_player_result(result: Any, *, history: bool) -> dict[str, Any]:
    """Convierte un ``PlayerResult`` en el JSON que consume la web/API."""
    data = _serialize_player(result.to_dict())
    if not history:
        for sighting in data["sightings"]:
            sighting.pop("sessions", None)
    return data


@app.get("/api/players/search")
async def api_players_search(
    names: str = Query(..., description="Nombres o UUIDs separados por comas, p. ej. Bobycraft,Jugador2"),
    partial: bool = Query(False, description="Buscar coincidencias parciales del nombre"),
    history: bool = Query(False, description="Incluir las sesiones individuales"),
) -> dict[str, Any]:
    """Busca varios jugadores de una vez y devuelve los resultados agrupados por término."""
    queries = split_player_queries(names)
    if not queries:
        raise HTTPException(status_code=400, detail="indica al menos un nombre o UUID en 'names'")

    entries = await state.database.find_players(queries, partial=partial)
    hidden = await state.database.hidden_sample_servers()

    results = []
    found_players = 0
    not_found: list[str] = []
    online_players: list[dict[str, Any]] = []
    for entry in entries:
        players = [_serialize_player_result(p, history=history) for p in entry.players]
        found_players += len(players)
        if not entry.found:
            not_found.append(entry.query)
        for player in players:
            if player["online_now"]:
                online_players.append(
                    {
                        "name": player["name"],
                        "query": entry.query,
                        "servers": [
                            {
                                "address": s["address"],
                                "label": s["label"],
                            }
                            for s in player["sightings"]
                            if s["online_now"]
                        ],
                    }
                )
        results.append(
            {
                "query": entry.query,
                "found": entry.found,
                "online_now": entry.online_now,
                "players": players,
            }
        )

    hidden_payload = [
        {
            "address": s["address"],
            "label": s["label"],
            "last_scan_at_iso": fmt_iso(s["last_scan_at"]),
            "players_online": s["players_online"],
        }
        for s in hidden
    ]
    return {
        "queries": queries,
        "partial": partial,
        "history": history,
        "found": found_players > 0,
        "count": found_players,
        "found_players": found_players,
        "not_found": not_found,
        "online_players": online_players,
        "hidden_servers": hidden_payload,
        "hidden_sample_note": hidden_sample_note(hidden_payload),
        "not_found_hint": GENERIC_HIDDEN_HINT if not_found and not hidden_payload else None,
        "results": results,
    }


@app.get("/api/players/{name}")
async def api_player(
    name: str,
    partial: bool = Query(False, description="Buscar coincidencias parciales del nombre"),
    history: bool = Query(False, description="Incluir las sesiones individuales"),
) -> dict[str, Any]:
    results = await state.database.find_player(name, partial=partial)
    if not results:
        raise HTTPException(status_code=404, detail=f"jugador '{name}' no encontrado")
    players = [_serialize_player_result(p, history=history) for p in results]
    return {
        "query": name,
        "partial": partial,
        "count": len(players),
        "players": players,
        "hidden_servers": [
            {
                "address": s["address"],
                "label": s["label"],
                "last_scan_at_iso": fmt_iso(s["last_scan_at"]),
                "players_online": s["players_online"],
            }
            for s in await state.database.hidden_sample_servers()
        ],
    }


@app.get("/api/servers")
async def api_servers() -> dict[str, Any]:
    rows = await state.database.list_servers()
    servers = []
    for row in rows:
        data = row.to_dict()
        data["first_seen_at_iso"] = fmt_iso(data["first_seen_at"])
        data["last_scan_at_iso"] = fmt_iso(data["last_scan_at"])
        data["last_sample_at_iso"] = fmt_iso(data["last_sample_at"])
        servers.append(data)
    return {"count": len(servers), "servers": servers}


@app.get("/api/servers/{address}/players")
async def api_server_players(address: str) -> dict[str, Any]:
    rows = await state.database.server_players(address)
    if not rows:
        raise HTTPException(status_code=404, detail=f"sin datos para el servidor '{address}'")
    for row in rows:
        row["first_seen_iso"] = fmt_iso(row["first_seen"])
        row["last_seen_iso"] = fmt_iso(row["last_seen"])
    return {"address": address, "count": len(rows), "players": rows}


@app.get("/api/format")
async def api_format(ts: int = Query(..., description="Timestamp Unix a formatear")) -> dict[str, str]:
    """Utilidad para que la web muestre horas locales sin duplicar lógica."""
    return {"unix": str(ts), "iso_utc": fmt_iso(ts) or "", "local": fmt_ts(ts)}


@app.post("/api/scan")
async def api_scan() -> JSONResponse:
    """Lanza un ciclo de escaneo bajo demanda (si no hay otro en marcha)."""
    if state.scan_lock.locked():
        return JSONResponse(status_code=409, content={"detail": "ya hay un escaneo en curso"})
    settings = state.settings
    from ..servers_file import load_servers_file
    from ..scanner import run_scan_cycle

    async with state.scan_lock:
        try:
            targets, errors = load_servers_file(settings.servers_path)
        except ServersFileError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not targets:
            raise HTTPException(status_code=400, detail=f"no hay servidores válidos en {settings.servers_path}")
        summary = await run_scan_cycle(
            state.database,
            targets,
            timeout=settings.timeout,
            concurrency=settings.concurrency,
            use_srv=settings.use_srv,
            parse_errors=errors,
        )
        payload = {
            "finished_at": fmt_iso(summary.finished_at),
            "total": summary.total,
            "online": summary.online,
            "offline": summary.offline,
            "sample_hidden": summary.sample_hidden,
            "new_sightings": summary.new_sightings,
            "updated_sightings": summary.updated_sightings,
            "parse_errors": [
                {"line": line, "text": text, "error": err} for line, text, err in summary.parse_errors
            ],
        }
        state.last_scan_summary = payload
        return JSONResponse(payload)


@app.exception_handler(DatabaseError)
async def database_error_handler(_: Any, exc: DatabaseError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": str(exc)})


__all__ = ["app", "DEFAULT_STALE_AFTER"]
