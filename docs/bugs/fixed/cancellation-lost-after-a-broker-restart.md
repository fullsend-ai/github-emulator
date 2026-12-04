# Bug: a cancellation is lost after a broker restart

Status: fixed 2026-12-03.

## Summary

The runner broker keeps the job each runner holds in process memory
(`_holding`). An emulator restart forgets it while the runners keep running
their jobs. Two cancellations were then never sent:

- **A handed-out job cancelled after the restart.** The runner had not yet
  polled as `Busy`. A cancelled job is no longer in progress, so the
  runner's next `Online` poll found nothing in progress and marked it idle.
  The cancellation check sends only to a busy runner.
- **A job deleted with its repository after the restart.** Nothing in the
  database linked the runner to the deleted job, so there was nothing to
  send a cancellation for.

Found in the review of #29 (#72).

## Fix

On a busy runner's poll, with no job held in memory, the broker rebuilds the
hold (`_restore_hold`), before the poll settles the runner or looks for a
cancellation:

- the runner's newest job still in progress or cancelled;
- replaced by the job the runner's `lastMessageId` names, if that job no
  longer exists and is newer than the one above (or there is none): a
  finished job keeps its runner and cancelled conclusion, so the first
  may be older than the job the runner holds.

The hold then keeps the runner busy until it acknowledges the cancellation,
as it does without a restart. The decision to keep the broker state in
memory, in one process, is
[ADR-0005](../../decisions/ADR-0005-runner-broker-state-in-one-process.md).

Tests: `tests/actions/test_runner_broker_restart.py`.

- After a restart, an `Online` poll keeps the cancellation of a handed-out
  job, and frees the runner once it is acknowledged.
- After a restart, the cancellation of a job deleted with its repository is
  sent, to an `Online` or a `Busy` poll.
- After a restart, a runner still running its job stays busy and holds it.
- After a restart, an idle runner whose last message names a deleted job
  holds nothing.
- After a restart, a deleted job the runner's last message names takes the
  place of an older cancelled job the database finds, to an `Online` or a
  `Busy` poll; a deleted job older than the database's candidate does not.
