# Bug: one runner can claim two jobs at once

Status: fixed 2026-12-03 (issue #76, a follow-up from the review of #29).

## Summary

On GitHub, a runner runs one job at a time.

`_claim_queued_job` (`src/app/api/actions_dispatch.py`) makes the job's
assignment a conditional update, so two runners cannot claim one job (see
`two-runners-claim-the-same-job.md`). It then marked the runner busy without
any condition. Two concurrent polls from the same runner could each claim a
different queued job, leaving both jobs `in_progress` on that runner. Two
such polls come from a retried poll, or from polls that reach different
server workers. The distributed-task broker's runner lock is process-local,
and the emulator runner's poll (`_poll_for_jobs`) has no lock at all.

## Fix

`_claim_queued_job` reserves the runner in the same transaction as the job
claim, with a second conditional update:

```sql
UPDATE runners SET busy=1, status='busy'
WHERE id=:runner AND NOT EXISTS (
  SELECT 1 FROM workflow_jobs
  WHERE runner_id=:runner AND status='in_progress' AND id != :job)
```

SQLite runs the transaction under its write lock, so the second poll's
reservation sees the job the first poll claimed. If the reservation fails,
the claim is given back (the job goes back to `queued` with no runner)
before the transaction commits, and the function returns `None`. Both
callers then stop looking for a job: the distributed-task poll answers 204,
and the emulator runner's poll waits for its next pass rather than answering
at once, because that runner polls again as soon as it gets an empty answer.

The condition is "holds no other job in progress", not the `busy` flag. The
emulator runner stops a cancelled job without reporting its end, and run
cancellation does not free the runner, so its `busy` flag stays set while it
is idle. The emulator runner's poll never checked that flag. Reserving on it
would have stranded such a runner for good. The distributed-task poll still
checks the flag first, as before.

## Job completion (the issue's second item)

The issue also reported that two `JobCompleted` events for one job, both
waiting on the runner's lock, could let the second replace the first's
result and outputs. This had already been fixed for #99
(`runner-drops-a-job-handed-out-while-its-worker-exits.md`): the completion
update in `_complete_job` matches only a job that is not completed or has no
conclusion, so a later report leaves the first end in place and still frees
the runner, and a cancelled job keeps its conclusion. This change adds the
concurrent regression test the issue asked for.

## Tests

- `tests/actions/test_job_claim_race.py`: two polls from one runner with two
  queued jobs, for each claim path. The polls are held after their reads
  until the first has claimed. One job is claimed and the other stays queued
  and unassigned. A second test covers an emulator runner whose `busy` flag
  is still set after a cancelled job: its next poll still gets the job.
- `tests/actions/test_runner_job_outputs.py`: two `JobCompleted` events wait
  on the same runner lock. The first result and outputs stay.
- Two existing tests had one emulator runner claim several jobs in a row
  without ending any of them. They now give each job its own runner
  (`test_consolidation_bug_fixes.py`) or complete each job before polling
  again (`test_pull_request_event.py`).
