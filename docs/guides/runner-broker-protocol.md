# Runner Broker Protocol

The broker is the part of the emulator that the upstream `actions/runner`
talks to: the session long poll, message deletion, and job reports. It lives
in `src/app/api/actions_distributed_task.py`. This page records where the
broker goes beyond the documented GitHub protocol, and what state it keeps
in memory. Runner setup is in [Actions runners](actions-runners.md).

The message contracts on this page are checked against the upstream runner
version that CI runs (`2.338.2`, the default in `scripts/ci-stack.sh`) by
`tests/actions/test_runner_protocol_upstream_contract.py`. The test reads
the contracts from `tests/fixtures/upstream_runner_contracts.json`. When
you change the pinned version, re-check that file against the new tag.

## Long poll

`GET .../_apis/distributedtask/pools/{pool}/sessions/{session}/messages`
(and its `.../pools/{pool}/messages?sessionId=` form) waits up to 30 s for
a message. Without one it answers `204`. The runner sends
`status=Online|Busy` and `lastMessageId`, the id of the last message it
received, on every poll.

- **Message envelope.** Every message is a `TaskAgentMessage`:
  `messageId` (an `Int64`), `messageType` and `body` (a JSON string). Each
  key is sent in both camelCase and PascalCase.
- **Job message.** `messageType` is `PipelineAgentJobRequest`. Its
  `messageId` is the job id.
- **A Busy poll gets cancellations only.** A runner polling as `Busy`
  never gets a job.
- **Only the newest poll hands out a job.** The runner abandons a poll
  whenever its status changes, and the server keeps running the abandoned
  one. An older poll answers `204`, and a job it had claimed goes back to
  the queue.
- **An Online poll from a busy runner is believed with care.**
  - A job the runner never received goes back to the queue. That is a job
    its `lastMessageId` does not name, unacknowledged for 5 s.
  - A job it received and still holds after a 2 minute grace period fails.
  - Either way the runner is freed.

## Cancellation message

When the job a runner holds is cancelled, the next poll answers with a
`JobCancellation` message, the shape of the runner's `JobCancelMessage`.
These cancel a held job:

- a newer job superseding it under `concurrency: cancel-in-progress`;
- a run cancelled through the API;
- deleting the job's repository, which deletes the job.

```json
{
  "messageId": 1099511627777,
  "messageType": "JobCancellation",
  "body": "{\"jobId\":\"<job guid>\",\"timeout\":\"00:05:00\"}"
}
```

- **Message id.** The id is `(1 << 40) + job_id`, a range apart from job
  message ids, so deleting one is not taken for deleting the other.
- **`timeout`.** How long the job's steps get to stop before the runner
  kills them.
- **Sent until deleted.** The broker sends the cancellation again on every
  live poll, `Busy` or `Online`, until the runner deletes it with
  `DELETE .../pools/{pool}/messages/{messageId}`.
- **Message deletion.** A `DELETE` with an id at or above `1 << 40`
  acknowledges the cancellation of job `messageId - (1 << 40)`. A lower id
  acknowledges the job message, if it names the job the runner holds.
- **The runner stays busy.** A runner whose held job was cancelled within
  the grace period is not freed by an `Online` poll before it acknowledges
  the cancellation.

## Job reports

The runner reports a job's end through the job request routes:
`PATCH` or `DELETE .../pools/{pool}/jobrequests/{id}`. It reads a job
request back with `GET` and `POST` on the same path.

- **A job the runner no longer holds.** The job went back to the queue,
  another runner took it, or it no longer exists. These routes answer
  `404` with a wrapped exception whose `typeKey` is
  `TaskAgentJobNotFoundException`. The runner stops renewing a job on that
  exception, and keeps retrying on a bare `404`. The older
  `POST .../jobs/{id}/complete` route answers a plain `404`.
- **A cancelled job stays cancelled.** A job keeps its first end, so a job
  cancelled while it ran keeps `conclusion=cancelled` when its runner
  reports the end.
- **The report frees the runner,** unless the runner has taken another job
  since.

## Runner deletion

- **A runner deleting itself succeeds.** That is the pool agent route,
  `DELETE .../pools/{pool}/agents/{id}` (used by `config.sh remove`), or a
  pipelines route, `DELETE /_services/pipelines/.../_apis/pipelines/runs/{id}`.
  The jobs the runner was still running fail, and the runner's job history
  is detached from it.
- **The REST deletes refuse a busy runner.**
  `DELETE /repos/{owner}/{repo}/actions/runners/{id}`,
  `DELETE /enterprises/{enterprise}/actions/runners/{id}` and the admin UI
  answer `422` while the runner is running a job.

## In-memory state and the single process

The broker keeps four maps in process memory:

| State | Holds |
|---|---|
| `_holding` | The job each runner was last handed. |
| `_poll_generation` | Each runner's newest poll. |
| `_acknowledged` | The job message each runner last deleted. |
| `_cancellation_acknowledged` | The job whose cancellation each runner last deleted. |

The per-runner locks that serialise polls, acknowledgements and reports are
in memory too. **The broker therefore needs a single process.** Do not run
the emulator with more than one worker (`uvicorn --workers`,
`WEB_CONCURRENCY`). Each worker would keep its own maps and locks, so
workers would hand out jobs and decide cancellations without seeing one
another. The shipped images and `Procfile.dev` start one uvicorn process.
See [ADR-0005](../decisions/ADR-0005-runner-broker-state-in-one-process.md)
for why the state is not persisted.

A restart empties the maps while the runners keep running their jobs. On the
next poll from a runner that the database records as busy, the broker
rebuilds the runner's hold:

- **From the database.** The candidate is the runner's newest job that is
  still in progress or was cancelled. A finished job keeps its runner and
  its cancelled conclusion, so this may be an older job than the one the
  runner holds.
- **From `lastMessageId`.** This is read whether or not there is a database
  candidate. The held job is the one the runner's last message names when
  that job no longer exists (its repository was deleted) and is newer than
  the candidate, or when there is no candidate. Job ids only grow, so a
  deleted job named by the runner outranks an older cancelled one.

The runner then still gets the cancellation of the job it holds. The
acknowledgements are not rebuilt: after a restart a runner may get a
cancellation once more, which it ignores if it no longer runs that job.
`tests/actions/test_runner_broker_restart.py` covers these cases.
