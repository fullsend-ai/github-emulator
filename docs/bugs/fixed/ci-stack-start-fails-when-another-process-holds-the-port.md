# Bug: `ci-stack.sh start` fails when another process holds the emulator's port

Status: fixed 2026-12-09 (issue #146).

## Summary

- In fullsend's `behaviour-github-emulator` job, the emulator sometimes
  exited about 6 s after it started, with
  `Application startup complete.` followed by
  `[Errno 98] error while attempting to bind on address ('0.0.0.0', 443): address already in use`.
- uvicorn runs the app's startup (imports, migrations, seeding) before it
  binds the port. Any process that takes the port during those seconds makes
  the emulator exit.
- The only pre-start check in `scripts/ci-stack.sh` was an HTTP request to
  `127.0.0.1:<port>`. It misses a listener that does not answer HTTP, and a
  listener on another address of the machine (for example `10.254.0.1:443`),
  which on Linux still blocks a bind to `0.0.0.0:443`.
- Which process held port 443 on the failed runners is not known: the run
  logs could not be read when this was fixed.

## Fix

- Before it launches, `start` test-binds `CI_STACK_BIND:CI_STACK_PORT` with
  `SO_REUSEADDR`, as uvicorn does. If the port is in use, it prints
  `port N is already in use, so the emulator cannot listen on ADDR:N` and
  the listeners on the port from `ss -ltnp` (with `sudo -n` when it works,
  so another user's process is named too), then exits 1.
- If the emulator exits with uvicorn's bind error, `start` prints the
  listeners, waits within `CI_STACK_START_TIMEOUT` for the port to be free,
  and launches the emulator again, up to 3 launches in all. Each launch
  appends to `emulator.log`.
- If the port is still taken after the last launch, `start` prints
  `the emulator did not start: port N stayed in use after K launch(es)`,
  the listeners and the log lines.
- The script header and the troubleshooting table in `docs/guides/ci.md`
  describe the new messages.

## Evidence

- `tests/test_ci_stack_start.py`, with the stub emulator:
  - a listener on the port that accepts connections but never answers HTTP
    fails `start` before launch with `port N is already in use`;
  - a listener on `127.0.0.2` fails `start` with `CI_STACK_BIND=0.0.0.0`,
    which the HTTP check alone let through;
  - a stub that fails to bind once, then serves, starts on the second launch;
  - a stub that always fails to bind fails after 3 launches, well before
    the deadline.
- By hand, with the real emulator on port 18555 and `CI_STACK_BIND=0.0.0.0`:
  a process that held `127.0.0.2:18555` for 6 s during startup led to
  `launching the emulator again (launch 2 of 3)` and `emulator ready`; one
  that held it before `start` was named by `ss` and `start` exited 1.
