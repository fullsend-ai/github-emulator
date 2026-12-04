# ADR-0005: Keep the runner broker's state in one process

## Status

Accepted

## Context

The runner broker (`src/app/api/actions_distributed_task.py`) keeps four
maps in process memory: `_holding`, `_poll_generation`, `_acknowledged` and
`_cancellation_acknowledged`. It also keeps the per-runner locks that
serialise a runner's polls, acknowledgements and reports. The
[runner broker protocol](../guides/runner-broker-protocol.md) describes
each one. This state is lost on a restart and is not shared between worker
processes.

Two failures followed from the restart:

- A runner handed a job before the restart, which had not yet polled as
  `Busy`, was marked idle by an `Online` poll once its job was cancelled.
- A job deleted with its repository left nothing to send a cancellation
  for.

In both cases the cancellation never reached the runner.

Two alternatives were raised in #72:

- **Persist the state.** That means new columns or a table, and a
  migration. It also means a database write for every poll and every
  acknowledgement. Under SQLite every write waits on the one write lock that
  pushes, dispatch and job reports also take. The locks could still not be
  shared through the database without a different locking design.
- **Refuse multi-worker use at startup.** uvicorn does not tell the
  application how many workers it started, so the check could only read
  `WEB_CONCURRENCY`. That misses `uvicorn --workers` and other process
  managers, and a partial guard reads as a guarantee it does not give.

## Decision

- **One process.** The broker runs in a single process. The shipped images
  (supervisord) and `Procfile.dev` start one uvicorn process. The runner
  broker protocol guide states that running more than one worker is
  unsupported.
- **Rebuild after a restart.** The state stays in memory. A busy runner's
  hold is rebuilt on its first poll after a restart, from
  `runners.held_job_id`, which the job claim writes. That is one extra
  column in a write the claim already makes, not a write per poll. Job ids
  and the database's finished jobs cannot say which job a runner was handed
  last. Its cancellation is therefore still sent, even for a job deleted
  with its repository.
- **Acknowledgements are not rebuilt.** A runner may get a cancellation
  once more after a restart, and ignores it if it no longer runs that job.

## Consequences

- **Horizontal scaling is out.** The emulator cannot be scaled to more than
  one worker process. It is a single-instance test emulator, so this costs
  nothing today.
- **Regression tests.** `tests/actions/test_runner_broker_restart.py`
  resets the broker state between a hand-out and a cancellation, and checks
  that the cancellation is still delivered.
- **Revisit when scaling.** If more than one worker is ever needed, revisit
  this decision: persist the hold and the acknowledgements, and replace the
  in-memory locks.
