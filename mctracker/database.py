"""Persistencia en SQLite: servidores, jugadores y avistamientos.

Esquema
-------
``servers``   un registro por servidor (dirección única) con su último estado conocido.
``players``   un registro por jugador identificado por UUID o, si el servidor no lo
              envía, por nombre (``name_key`` en minúsculas).
``sightings`` una fila por *estancia* de un jugador en un servidor: ``first_seen`` /
              ``last_seen``. Mientras el jugador sigue apareciendo en escaneos
              consecutivos se actualiza ``last_seen`` en la misma fila; si se va y
              vuelve más tarde, se abre una fila nueva (nueva visita).

Las fechas se guardan como enteros Unix (segundos, UTC) para que ordenar y
comparar sea trivial; el formato legible se aplica en la capa de presentación.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

from .models import (
    PlayerResult,
    PlayerSearchEntry,
    RecordOutcome,
    SamplePlayer,
    ScanResult,
    ServerRow,
    SessionRow,
    SightingRow,
)
from .normalize import is_uuid, normalize_uuid

SCHEMA_VERSION = 1
DEFAULT_STALE_AFTER = 1800  # segundos sin escaneo tras los cuales "online ahora" deja de mostrarse
#: Separación máxima entre dos muestreos para considerar que una visita continúa.
#: Si el hueco es mayor (servidor caído, proceso parado...), se abre una visita nueva.
DEFAULT_GAP_LIMIT = 3600
#: Máximo de coincidencias por término en búsquedas parciales (``--partial``).
MAX_PARTIAL_MATCHES_PER_QUERY = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS servers (
    id              INTEGER PRIMARY KEY,
    address         TEXT    NOT NULL UNIQUE,
    host            TEXT    NOT NULL,
    port            INTEGER NOT NULL,
    label           TEXT,
    first_seen_at   INTEGER NOT NULL,
    last_scan_at    INTEGER,
    last_online     INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    players_online  INTEGER,
    players_max     INTEGER,
    version         TEXT,
    motd            TEXT,
    latency_ms      REAL,
    last_sample_at  INTEGER,
    sample_hidden   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS players (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    name_key    TEXT    NOT NULL UNIQUE,
    uuid        TEXT,
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_players_uuid ON players(uuid) WHERE uuid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_players_name_key ON players(name_key);

CREATE TABLE IF NOT EXISTS sightings (
    id          INTEGER PRIMARY KEY,
    player_id   INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    server_id   INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sightings_player ON sightings(player_id, last_seen);
CREATE INDEX IF NOT EXISTS idx_sightings_server ON sightings(server_id, last_seen);
"""


class DatabaseError(Exception):
    """Error de acceso a datos con mensaje para el usuario."""


class Database:
    """Envoltorio asíncrono sobre SQLite (aiosqlite)."""

    def __init__(self, path: Path | str, *, gap_limit: int = DEFAULT_GAP_LIMIT) -> None:
        self.path = Path(path)
        self.gap_limit = max(60, int(gap_limit))
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ #
    # Ciclo de vida
    # ------------------------------------------------------------------ #
    async def connect(self) -> "Database":
        if self._conn is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = await aiosqlite.connect(self.path, timeout=10.0, isolation_level=None)
        except Exception as exc:  # noqa: BLE001
            raise DatabaseError(f"no se pudo abrir la base de datos {self.path}: {exc}") from exc
        conn.row_factory = aiosqlite.Row
        self._conn = conn
        await conn.execute("PRAGMA journal_mode = WAL")
        await conn.execute("PRAGMA busy_timeout = 10000")
        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.execute("PRAGMA synchronous = NORMAL")
        await conn.executescript(SCHEMA)
        await conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return self

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def __aenter__(self) -> "Database":
        return await self.connect()

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise DatabaseError("la base de datos no está abierta (llama antes a connect())")
        return self._conn

    @asynccontextmanager
    async def _write_tx(self) -> AsyncIterator[aiosqlite.Connection]:
        """Transacción de escritura exclusiva (BEGIN IMMEDIATE) serializada en proceso."""
        async with self._lock:
            conn = self.conn
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                await conn.execute("ROLLBACK")
                raise
            else:
                await conn.execute("COMMIT")

    # ------------------------------------------------------------------ #
    # Registro de escaneos
    # ------------------------------------------------------------------ #
    async def record_scan(self, result: ScanResult) -> RecordOutcome:
        """Persiste el resultado de consultar un servidor."""
        async with self._write_tx() as conn:
            return await self._record_scan_in_tx(conn, result)

    async def record_scans(self, results: list[ScanResult]) -> list[RecordOutcome]:
        """Persiste varios resultados en **una sola** transacción.

        Pensado para escaneos masivos (decenas de miles de servidores): un
        ``COMMIT`` por lote es mucho más rápido que uno por servidor.
        """
        if not results:
            return []
        outcomes: list[RecordOutcome] = []
        async with self._write_tx() as conn:
            for result in results:
                outcomes.append(await self._record_scan_in_tx(conn, result))
        return outcomes

    async def _record_scan_in_tx(self, conn: aiosqlite.Connection, result: ScanResult) -> RecordOutcome:
        """Igual que :meth:`record_scan` pero dentro de una transacción abierta."""
        server_id = await self._upsert_server(conn, result)
        outcome = RecordOutcome(server_id=server_id)

        if not result.online or result.status is None:
            # last_sample_at = NULL: este escaneo rompe la continuidad, así que
            # la próxima vez que se vea a alguien será una visita nueva.
            await conn.execute(
                """
                UPDATE servers
                   SET last_scan_at = ?, last_online = 0, last_error = ?,
                       last_sample_at = NULL
                 WHERE id = ?
                """,
                (result.scanned_at, result.error or "servidor no disponible", server_id),
            )
            return outcome

        snapshot = result.status
        sample_visible = snapshot.sample_visible
        await conn.execute(
            """
            UPDATE servers
               SET last_scan_at = ?, last_online = 1, last_error = NULL,
                   players_online = ?, players_max = ?, version = ?, motd = ?,
                   latency_ms = ?, sample_hidden = ?
             WHERE id = ?
            """,
            (
                result.scanned_at,
                snapshot.players_online,
                snapshot.players_max,
                snapshot.version_name,
                snapshot.motd,
                snapshot.latency_ms,
                0 if sample_visible else 1,
                server_id,
            ),
        )

        if not sample_visible:
            # El servidor oculta la lista: no podemos saber quién está
            # dentro, así que no tocamos los avistamientos y rompemos la
            # continuidad (last_sample_at = NULL).
            await conn.execute(
                "UPDATE servers SET last_sample_at = NULL WHERE id = ?", (server_id,)
            )
            return outcome

        previous_sample_at = await self._previous_sample_at(conn, server_id)
        outcome.sample_recorded = True

        for entry in snapshot.sample or ():
            player_id = await self._resolve_player(conn, entry, result.scanned_at)
            updated = await self._touch_or_create_sighting(
                conn,
                player_id=player_id,
                server_id=server_id,
                seen_at=result.scanned_at,
                previous_sample_at=previous_sample_at,
                gap_limit=self.gap_limit,
            )
            if updated:
                outcome.updated_sightings += 1
            else:
                outcome.new_sightings += 1
            outcome.players_recorded += 1

        await conn.execute(
            "UPDATE servers SET last_sample_at = ? WHERE id = ?",
            (result.scanned_at, server_id),
        )
        return outcome

    async def _upsert_server(self, conn: aiosqlite.Connection, result: ScanResult) -> int:
        target = result.target
        address = target.address
        row = await self._fetchone(conn, "SELECT id FROM servers WHERE address = ?", (address,))
        now = result.scanned_at
        if row is not None:
            # Si el usuario añadió/actualizó una etiqueta en servers.txt, se refleja.
            if target.label:
                await conn.execute("UPDATE servers SET label = ? WHERE id = ?", (target.label, row["id"]))
            return int(row["id"])
        cursor = await conn.execute(
            """
            INSERT INTO servers (address, host, port, label, first_seen_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (address, target.host, target.port, target.label, now),
        )
        server_id = int(cursor.lastrowid)
        await cursor.close()
        return server_id

    async def _previous_sample_at(self, conn: aiosqlite.Connection, server_id: int) -> int | None:
        row = await self._fetchone(conn, "SELECT last_sample_at FROM servers WHERE id = ?", (server_id,))
        return int(row["last_sample_at"]) if row and row["last_sample_at"] is not None else None

    async def _resolve_player(
        self, conn: aiosqlite.Connection, entry: SamplePlayer, seen_at: int
    ) -> int:
        """Devuelve el id del jugador, creándolo o actualizando su nombre/UUID."""
        name = entry.name
        name_key = name.casefold()
        uuid = normalize_uuid(entry.uuid) if entry.uuid else None

        row: aiosqlite.Row | None = None
        if uuid is not None:
            row = await self._fetchone(
                conn, "SELECT id, name, name_key, uuid FROM players WHERE uuid = ?", (uuid,)
            )
            if row is not None:
                await conn.execute("UPDATE players SET last_seen = ? WHERE id = ?", (seen_at, row["id"]))
                if row["name_key"] != name_key:
                    await self._rename_player(conn, int(row["id"]), name, name_key)
                return int(row["id"])

        row = await self._fetchone(
            conn, "SELECT id, name, name_key, uuid FROM players WHERE name_key = ?", (name_key,)
        )
        if row is not None:
            if uuid is not None and row["uuid"] is None:
                await conn.execute(
                    "UPDATE players SET uuid = ?, last_seen = ? WHERE id = ?", (uuid, seen_at, row["id"])
                )
            else:
                await conn.execute("UPDATE players SET last_seen = ? WHERE id = ?", (seen_at, row["id"]))
            return int(row["id"])

        cursor = await conn.execute(
            """
            INSERT INTO players (name, name_key, uuid, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name, name_key, uuid, seen_at, seen_at),
        )
        player_id = int(cursor.lastrowid)
        await cursor.close()
        return player_id

    async def _rename_player(
        self, conn: aiosqlite.Connection, player_id: int, new_name: str, new_key: str
    ) -> None:
        """Actualiza el nombre de un jugador si el nuevo nombre no está ocupado."""
        clash = await self._fetchone(
            conn, "SELECT id FROM players WHERE name_key = ? AND id <> ?", (new_key, player_id)
        )
        if clash is not None:
            return  # otra fila ya usa ese nombre: no rompemos la unicidad
        await conn.execute(
            "UPDATE players SET name = ?, name_key = ? WHERE id = ?", (new_name, new_key, player_id)
        )

    async def _touch_or_create_sighting(
        self,
        conn: aiosqlite.Connection,
        *,
        player_id: int,
        server_id: int,
        seen_at: int,
        previous_sample_at: int | None,
        gap_limit: int,
    ) -> bool:
        """Actualiza ``last_seen`` si el jugador ya estaba en el muestreo anterior.

        La visita continúa solo si la última vez que se le vio en este servidor
        coincide con el muestreo inmediatamente anterior *y* no ha pasado más de
        ``gap_limit`` segundos entre ambos escaneos (si el servidor estuvo caído
        o sin escanear durante horas, no tiene sentido alargar la misma visita).

        Devuelve ``True`` si se actualizó una fila existente, ``False`` si se creó
        una nueva.
        """
        if previous_sample_at is not None and seen_at - previous_sample_at <= gap_limit:
            row = await self._fetchone(
                conn,
                """
                SELECT id FROM sightings
                 WHERE player_id = ? AND server_id = ? AND last_seen = ?
                 ORDER BY last_seen DESC LIMIT 1
                """,
                (player_id, server_id, previous_sample_at),
            )
            if row is not None:
                await conn.execute(
                    "UPDATE sightings SET last_seen = ? WHERE id = ?", (seen_at, row["id"])
                )
                return True
        cursor = await conn.execute(
            """
            INSERT INTO sightings (player_id, server_id, first_seen, last_seen)
            VALUES (?, ?, ?, ?)
            """,
            (player_id, server_id, seen_at, seen_at),
        )
        await cursor.close()
        return False

    # ------------------------------------------------------------------ #
    # Consultas
    # ------------------------------------------------------------------ #
    async def _fetchone(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> aiosqlite.Row | None:
        cursor = await conn.execute(sql, params)
        try:
            return await cursor.fetchone()
        finally:
            await cursor.close()

    async def _fetchall(
        self, conn: aiosqlite.Connection, sql: str, params: tuple[Any, ...] = ()
    ) -> list[aiosqlite.Row]:
        cursor = await conn.execute(sql, params)
        try:
            return list(await cursor.fetchall())
        finally:
            await cursor.close()

    async def find_player(
        self,
        name: str,
        *,
        partial: bool = False,
        stale_after: int = DEFAULT_STALE_AFTER,
    ) -> list[PlayerResult]:
        """Busca jugadores por nombre o UUID y devuelve sus avistamientos.

        :param partial: si es True, busca coincidencias parciales del nombre
            (o del UUID). Si es False, exige el nombre exacto (sin distinguir
            mayúsculas) o el UUID completo.
        """
        query = name.strip()
        if not query:
            return []

        stale_cutoff = int(time.time()) - stale_after
        players = await self._match_players(query, partial=partial)
        return [await self._player_result(row, stale_cutoff) for row in players]

    async def find_players(
        self,
        queries: list[str] | tuple[str, ...],
        *,
        partial: bool = False,
        stale_after: int = DEFAULT_STALE_AFTER,
        max_matches: int = MAX_PARTIAL_MATCHES_PER_QUERY,
    ) -> list[PlayerSearchEntry]:
        """Busca varios jugadores (nombres o UUIDs) de una vez.

        Devuelve una entrada por término **en el mismo orden** que ``queries``,
        de modo que quien llama pueda mostrar también los términos no encontrados.
        Si un término coincide con varios jugadores (con ``partial=True``),
        aparecen todos dentro de su entrada. Un mismo jugador solo se devuelve
        una vez aunque dos términos apunten a él.
        """
        seen_terms: set[str] = set()
        seen_player_ids: set[int] = set()
        stale_cutoff = int(time.time()) - stale_after
        entries: list[PlayerSearchEntry] = []

        for raw in queries:
            query = raw.strip()
            if not query:
                continue
            key = query.casefold()
            if key in seen_terms:
                continue  # término repetido: no duplicamos resultados
            seen_terms.add(key)

            entry = PlayerSearchEntry(query=query)
            rows = await self._match_players(query, partial=partial, limit=max_matches)
            for row in rows:
                player_id = int(row["id"])
                if player_id in seen_player_ids:
                    continue
                seen_player_ids.add(player_id)
                entry.players.append(await self._player_result(row, stale_cutoff))
            entries.append(entry)
        return entries

    async def _match_players(
        self, query: str, *, partial: bool, limit: int = 50
    ) -> list[aiosqlite.Row]:
        """Filas de ``players`` que coinciden con un término (UUID o nombre)."""
        conn = self.conn
        uuid_query = normalize_uuid(query) if is_uuid(query) else None
        if uuid_query is not None:
            return await self._fetchall(
                conn, "SELECT * FROM players WHERE uuid = ? ORDER BY last_seen DESC", (uuid_query,)
            )
        if partial:
            return await self._fetchall(
                conn,
                """
                SELECT * FROM players
                 WHERE name_key LIKE ? ESCAPE '\\'
                 ORDER BY last_seen DESC
                 LIMIT ?
                """,
                (_like_pattern(query.casefold()), limit),
            )
        return await self._fetchall(
            conn,
            "SELECT * FROM players WHERE name_key = ? ORDER BY last_seen DESC",
            (query.casefold(),),
        )

    async def _player_result(self, row: aiosqlite.Row, stale_cutoff: int) -> PlayerResult:
        sightings = await self._sightings_for_player(int(row["id"]), stale_cutoff)
        return PlayerResult(
            name=row["name"],
            uuid=row["uuid"],
            first_seen=int(row["first_seen"]),
            last_seen=int(row["last_seen"]),
            sightings=sightings,
        )

    async def _sightings_for_player(self, player_id: int, stale_cutoff: int) -> list[SightingRow]:
        rows = await self._fetchall(
            self.conn,
            """
            SELECT s.first_seen AS s_first, s.last_seen AS s_last,
                   srv.id AS server_id, srv.address, srv.host, srv.port, srv.label,
                   srv.last_sample_at, srv.last_online, srv.last_scan_at
              FROM sightings s
              JOIN servers srv ON srv.id = s.server_id
             WHERE s.player_id = ?
             ORDER BY s.last_seen DESC, s.first_seen DESC
            """,
            (player_id,),
        )
        grouped: dict[int, SightingRow] = {}
        for row in rows:
            server_id = int(row["server_id"])
            first_seen = int(row["s_first"])
            last_seen = int(row["s_last"])
            online_now = _is_online_now(
                last_seen=last_seen,
                last_sample_at=_opt_int(row["last_sample_at"]),
                last_scan_at=_opt_int(row["last_scan_at"]),
                last_online=bool(row["last_online"]),
                stale_cutoff=stale_cutoff,
            )
            entry = grouped.get(server_id)
            if entry is None:
                entry = SightingRow(
                    server_id=server_id,
                    address=row["address"],
                    host=row["host"],
                    port=int(row["port"]),
                    label=row["label"],
                    first_seen=first_seen,
                    last_seen=last_seen,
                    visits=0,
                    online_now=online_now,
                )
                grouped[server_id] = entry
            entry.visits += 1
            entry.first_seen = min(entry.first_seen, first_seen)
            entry.last_seen = max(entry.last_seen, last_seen)
            entry.online_now = entry.online_now or online_now
            entry.sessions.append(SessionRow(first_seen=first_seen, last_seen=last_seen))
        for entry in grouped.values():
            entry.sessions.sort(key=lambda s: s.first_seen)
        return list(grouped.values())

    async def list_players(
        self, *, search: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        """Lista jugadores conocidos con el número de servidores y avistamientos."""
        params: list[Any] = []
        where = ""
        if search:
            where = "WHERE p.name_key LIKE ? ESCAPE '\\'"
            params.append(_like_pattern(search.casefold()))
        params.extend([max(1, limit), max(0, offset)])
        rows = await self._fetchall(
            self.conn,
            f"""
            SELECT p.id, p.name, p.uuid, p.first_seen, p.last_seen,
                   COUNT(s.id) AS visits,
                   COUNT(DISTINCT s.server_id) AS servers
              FROM players p
              LEFT JOIN sightings s ON s.player_id = p.id
              {where}
             GROUP BY p.id
             ORDER BY p.last_seen DESC
             LIMIT ? OFFSET ?
            """,
            tuple(params),
        )
        return [
            {
                "name": row["name"],
                "uuid": row["uuid"],
                "first_seen": int(row["first_seen"]),
                "last_seen": int(row["last_seen"]),
                "visits": int(row["visits"]),
                "servers": int(row["servers"]),
            }
            for row in rows
        ]

    async def hidden_sample_servers(self) -> list[dict[str, Any]]:
        """Servidores cuyo último escaneo no publicó la lista de jugadores.

        En ellos no se puede confirmar quién está conectado. Se usa para avisar
        en las búsquedas de jugadores no encontrados.
        """
        rows = await self._fetchall(
            self.conn,
            """
            SELECT address, label, last_scan_at, players_online
              FROM servers
             WHERE last_online = 1 AND sample_hidden = 1
             ORDER BY address
            """,
        )
        return [
            {
                "address": row["address"],
                "label": row["label"],
                "last_scan_at": _opt_int(row["last_scan_at"]),
                "players_online": _opt_int(row["players_online"]),
            }
            for row in rows
        ]

    async def list_servers(self) -> list[ServerRow]:
        rows = await self._fetchall(
            self.conn,
            """
            SELECT srv.*,
                   (SELECT COUNT(*) FROM sightings s WHERE s.server_id = srv.id) AS sightings_count,
                   (SELECT COUNT(DISTINCT s.player_id) FROM sightings s WHERE s.server_id = srv.id) AS players_count
              FROM servers srv
             ORDER BY srv.last_online DESC, srv.address ASC
            """,
        )
        result: list[ServerRow] = []
        for row in rows:
            result.append(
                ServerRow(
                    id=int(row["id"]),
                    address=row["address"],
                    host=row["host"],
                    port=int(row["port"]),
                    label=row["label"],
                    first_seen_at=int(row["first_seen_at"]),
                    last_scan_at=_opt_int(row["last_scan_at"]),
                    last_online=bool(row["last_online"]),
                    last_error=row["last_error"],
                    players_online=_opt_int(row["players_online"]),
                    players_max=_opt_int(row["players_max"]),
                    version=row["version"],
                    motd=row["motd"],
                    latency_ms=float(row["latency_ms"]) if row["latency_ms"] is not None else None,
                    last_sample_at=_opt_int(row["last_sample_at"]),
                    sample_hidden=bool(row["sample_hidden"]),
                    sightings=int(row["sightings_count"]),
                    players_known=int(row["players_count"]),
                )
            )
        return result

    async def server_players(self, address: str, *, stale_after: int = DEFAULT_STALE_AFTER) -> list[dict[str, Any]]:
        """Jugadores vistos alguna vez en un servidor, con su última visita."""
        row = await self._fetchone(
            self.conn, "SELECT * FROM servers WHERE lower(address) = lower(?)", (address.strip(),)
        )
        if row is None:
            return []
        server_id = int(row["id"])
        last_sample_at = row["last_sample_at"]
        rows = await self._fetchall(
            self.conn,
            """
            SELECT p.name, p.uuid, p.first_seen AS p_first, p.last_seen AS p_last,
                   MIN(s.first_seen) AS first_seen, MAX(s.last_seen) AS last_seen,
                   COUNT(s.id) AS visits
              FROM sightings s
              JOIN players p ON p.id = s.player_id
             WHERE s.server_id = ?
             GROUP BY p.id
             ORDER BY last_seen DESC
            """,
            (server_id,),
        )
        stale_cutoff = int(time.time()) - stale_after
        players: list[dict[str, Any]] = []
        for prow in rows:
            players.append(
                {
                    "name": prow["name"],
                    "uuid": prow["uuid"],
                    "first_seen": int(prow["first_seen"]),
                    "last_seen": int(prow["last_seen"]),
                    "visits": int(prow["visits"]),
                    "online_now": _is_online_now(
                        last_seen=int(prow["last_seen"]),
                        last_sample_at=_opt_int(last_sample_at),
                        last_scan_at=_opt_int(row["last_scan_at"]),
                        last_online=bool(row["last_online"]),
                        stale_cutoff=stale_cutoff,
                    ),
                }
            )
        return players

    async def stats(self) -> dict[str, Any]:
        """Contadores globales para resúmenes y la web."""
        servers = await self._fetchall(
            self.conn,
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN last_online = 1 THEN 1 ELSE 0 END), 0) AS online,
                   MAX(last_scan_at) AS last_scan_at
              FROM servers
            """,
        )
        players = await self._fetchall(
            self.conn,
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN uuid IS NOT NULL THEN 1 ELSE 0 END), 0) AS with_uuid
              FROM players
            """,
        )
        sightings = await self._fetchall(
            self.conn, "SELECT COUNT(*) AS total, MIN(first_seen) AS first, MAX(last_seen) AS last FROM sightings"
        )
        return {
            "servers": int(servers[0]["total"]),
            "servers_online": int(servers[0]["online"]),
            "last_scan_at": _opt_int(servers[0]["last_scan_at"]),
            "players": int(players[0]["total"]),
            "players_with_uuid": int(players[0]["with_uuid"]),
            "sightings": int(sightings[0]["total"]),
            "first_sighting_at": _opt_int(sightings[0]["first"]),
            "last_sighting_at": _opt_int(sightings[0]["last"]),
        }


def _is_online_now(
    *,
    last_seen: int,
    last_sample_at: int | None,
    last_scan_at: int | None,
    last_online: bool,
    stale_cutoff: int,
) -> bool:
    """¿El jugador estaba en el último muestreo válido y ese muestreo es reciente?

    Se compara la última visita con ``last_sample_at`` (no con ``last_scan_at``)
    para que un escaneo posterior *fallido* o con la lista oculta no haga
    desaparecer el estado "conectado ahora"… salvo que el fallo haya limpiado
    ``last_sample_at`` (entonces ya no hay muestreo válido y devuelve False).
    """
    return (
        last_online
        and last_sample_at is not None
        and last_seen == last_sample_at
        and last_scan_at is not None
        and last_scan_at >= stale_cutoff
    )


def _like_pattern(term: str) -> str:
    """Convierte un término en patrón LIKE con comodines escapados."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _opt_int(value: Any) -> int | None:
    return int(value) if value is not None else None
