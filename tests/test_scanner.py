import asyncio
from pathlib import Path

import pytest

from mctracker.config import Settings
from mctracker.database import Database
from mctracker.models import ServerTarget
from mctracker.scanner import run_scan_cycle, scan_forever
from tests.slp_fakes import FakeSLPServer, status_payload


async def test_run_scan_cycle_registra_todo(db: Database):
    async with FakeSLPServer() as ok, FakeSLPServer(status_payload(online=9, include_sample=False)) as hidden:
        targets = [
            ServerTarget("127.0.0.1", ok.port, label="OK"),
            ServerTarget("127.0.0.1", hidden.port),
            ServerTarget("127.0.0.1", 1),
        ]
        summary = await run_scan_cycle(db, targets, timeout=0.8, concurrency=3, use_srv=False)

    assert summary.total == 3
    assert summary.online == 2 and summary.offline == 1
    assert summary.sample_hidden == 1
    assert summary.new_sightings == 2  # Bobycraft + Steve del servidor OK
    assert summary.players_recorded == 2
    assert summary.finished_at >= summary.started_at

    servers = await db.list_servers()
    assert len(servers) == 3
    assert any(s.last_online is False for s in servers)


async def test_check_servers_respeta_concurrencia():
    from mctracker.checker import check_servers

    active = 0
    peak = 0
    original = FakeSLPServer._handle

    async def slow_handle(self, reader, writer):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.05)
            await original(self, reader, writer)
        finally:
            active -= 1

    fakes = [await FakeSLPServer().start() for _ in range(6)]
    try:
        orig = FakeSLPServer._handle
        FakeSLPServer._handle = slow_handle  # type: ignore[method-assign]
        targets = [ServerTarget("127.0.0.1", f.port) for f in fakes]
        results = await check_servers(targets, timeout=2, concurrency=2, use_srv=False)
        FakeSLPServer._handle = orig  # type: ignore[method-assign]
    finally:
        for f in fakes:
            await f.stop()

    assert len(results) == 6 and all(r.online for r in results)
    assert peak <= 2


async def test_scan_forever_varios_ciclos_y_relee_servers_txt(tmp_path: Path):
    db_path = tmp_path / "scan.db"
    servers_file = tmp_path / "servers.txt"
    async with FakeSLPServer() as fake:
        servers_file.write_text(f"127.0.0.1:{fake.port} | A\n", encoding="utf-8")
        settings = Settings(
            db_path=db_path, servers_path=servers_file, timeout=1.0, concurrency=2, interval=1.0, use_srv=False
        )
        cycles_seen: list[int] = []
        summaries = []

        async with Database(db_path, gap_limit=settings.gap_limit) as db:
            def on_start(cycle: int, total: int, every: float) -> None:
                cycles_seen.append(cycle)

            def on_end(summary) -> None:
                summaries.append(summary)

            task = asyncio.create_task(
                scan_forever(db, settings, max_cycles=2, on_cycle_start=on_start, on_cycle_end=on_end)
            )
            # Tras el primer ciclo añadimos otro servidor: debe recogerse en el segundo
            await asyncio.sleep(0.4)
            fake2 = await FakeSLPServer().start()
            try:
                servers_file.write_text(
                    f"127.0.0.1:{fake.port} | A\n127.0.0.1:{fake2.port} | B\n", encoding="utf-8"
                )
                cycles = await asyncio.wait_for(task, timeout=15)
            finally:
                await fake2.stop()

        assert cycles == 2
        assert cycles_seen == [1, 2]
        assert len(summaries) == 2
        assert summaries[0].total == 1
        assert summaries[1].total == 2


async def test_run_scan_cycle_guarda_errores_de_parseo(db: Database):
    async with FakeSLPServer() as fake:
        targets = [ServerTarget("127.0.0.1", fake.port)]
        summary = await run_scan_cycle(
            db, targets, timeout=1.0, concurrency=1, use_srv=False, parse_errors=[(3, "roto", "dirección inválida")]
        )
    assert summary.parse_errors == [(3, "roto", "dirección inválida")]


@pytest.fixture
async def db(tmp_path: Path):
    database = await Database(tmp_path / "shared.db").connect()
    try:
        yield database
    finally:
        await database.close()
