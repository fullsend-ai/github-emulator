"""The suite meets SQLite writer contention as the server does (#167).

The test engine ran with a 100 ms busy timeout in rollback-journal mode,
where the server runs WAL with SQLITE_BUSY_TIMEOUT_MS (30 s). A request's
write that waited more than 100 ms for another writer, typically a
background webhook delivery recording itself while a slow CI runner
delayed its commit, failed with "database is locked" and answered 503.
"""

import asyncio
import sqlite3
import threading

from sqlalchemy import text

from app.config import settings
from tests.conftest import auth_headers

API = "/api/v3"
HOLD_SECONDS = 0.5


async def test_the_test_database_uses_the_servers_connection_policy(db_session):
    assert (await db_session.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
    busy = (await db_session.execute(text("PRAGMA busy_timeout"))).scalar()
    assert busy == settings.SQLITE_BUSY_TIMEOUT_MS


async def test_a_write_waits_for_a_writer_that_holds_the_lock_briefly(
    client, test_user, test_token, tmp_path
):
    await client.post(f"{API}/user/repos", json={"name": "held"}, headers=auth_headers(test_token))
    create = await client.post(
        f"{API}/repos/testuser/held/hooks",
        json={"config": {"url": "https://example.com/hook"}},
        headers=auth_headers(test_token),
    )
    hook_id = create.json()["id"]

    locked, release = threading.Event(), threading.Event()

    def hold():
        con = sqlite3.connect(tmp_path / "test.db", timeout=5, isolation_level=None)
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute("UPDATE users SET login = login WHERE id = 1")
            locked.set()
            release.wait(HOLD_SECONDS)
            con.execute("COMMIT")
        finally:
            con.close()

    holder = asyncio.create_task(asyncio.to_thread(hold))
    await asyncio.to_thread(locked.wait, 5)
    # A plain commit, outside commit_with_sqlite_retry: it has to wait.
    resp = await client.patch(
        f"{API}/repos/testuser/held/hooks/{hook_id}",
        json={"active": False},
        headers=auth_headers(test_token),
    )
    release.set()
    await holder

    assert resp.status_code == 200, resp.text
    assert resp.json()["active"] is False
