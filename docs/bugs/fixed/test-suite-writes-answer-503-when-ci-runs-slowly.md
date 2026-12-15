# Bug: test-suite writes answer 503 "Database is busy" when CI runs slowly

Status: fixed 2026-12-15 (#167).

## Summary

The `test` job kept failing on unchanged trees with
`{"message": "Database is busy, retry the request", "errors": [{"code":
"sqlite_locked"}]}`, mostly in webhook tests (`test_delete_webhook`,
`test_update_webhook`, `test_webhook_delivery.py`) and in
`test_runner_lost_handout.py`.

The server was not running into an uncovered conflict. The suite did not run
the server's SQLite policy. The `db_engine` fixture built its own engine
with `timeout: 0.1` and no connection pragmas, so every test database ran:

- with a 100 ms busy timeout. The server waits `SQLITE_BUSY_TIMEOUT_MS`
  (30 s);
- in rollback-journal mode (`journal_mode=delete`). The server runs WAL. In
  rollback-journal mode a commit also blocks readers.

So a request that met another writer for more than 100 ms failed with
"database is locked". That writer was usually a background
`webhook_service._deliver` recording its delivery, or another request.
Paths that commit plainly (webhook PATCH/DELETE, reviews, comments) answer
that with 503 through `generic_error_handler`. On a loaded CI runner the
event loop is often late by that much, and a writer cannot commit while the
loop is stalled.

## Diagnosis

- The test database reported `journal_mode=delete` and `busy_timeout=100`.
- A lock spy on the test engine logged each "database is locked" with its
  statement, the task that raised it, and how long it waited. To emulate a
  slow runner, a fixture stalled the event loop for up to 150 ms at random.
  Run that way, `test_webhooks_api.py`, `test_webhook_delivery.py` and
  `test_runner_lost_handout.py` logged 414 lock errors in 8 runs. Every
  error waited the full 100 ms or longer (102-217 ms). None returned
  instantly. With 400 ms stalls,
  `test_new_hooks_are_pinged_and_can_be_pinged_and_tested` failed: the
  request's `SELECT users ...` waited 164 ms behind the `webhook-ping`
  delivery's COMMIT, which itself waited 452 ms.
- A deferred-transaction upgrade conflict (an instant `SQLITE_BUSY` under
  WAL) does not happen with this driver: pysqlite opens a transaction only at
  its first write. A connection that read, then wrote after another
  connection committed, succeeded at once in a WAL probe.

## Fix

`src/app/database.py` exposes the connection policy as
`sqlite_connect_args()` and `apply_sqlite_connection_policy(engine)`. The
policy is WAL plus the busy timeout on every connection. The server engine
and the test `db_engine` fixture both use it. The two tests that hold the
writer lock on purpose to assert the 503 keep a short timeout with
`@pytest.mark.sqlite_busy_timeout_ms(100)`.

## Evidence

- `tests/test_sqlite_writer_contention.py`: the test database uses WAL and
  `SQLITE_BUSY_TIMEOUT_MS`. A webhook PATCH made while another connection
  holds the writer lock for 0.5 s answers 200. On the previous code it
  answered 503 and the database was in `delete` mode.
- Same stress harness (4 parallel processes, 2 rounds, random loop stalls):
  before, 414 lock errors; after, 0 lock errors and 0 503s in 8 of 8 runs.
