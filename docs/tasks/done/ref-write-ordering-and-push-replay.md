# Task: Order ref writes and replay push processing (github-emulator#75)

## Goal

Follow-up to #33 (repository write lock, `commit_if_ref_unmoved`,
ref-record replay). The review on #33 named three cases outside it.

## Done

- **Ordering with the git transport and `updateRefs`.** The git transport's
  post-push task (`_post_receive_pack_tasks` in `src/app/git/smart_http.py`)
  now holds the repository's write lock while it records the branches,
  raises the push and moves the pull request heads. It uses
  `repository_write_lock`, a new `async with` lock in
  `src/app/services/repository_lock.py` for work outside a request.
  GraphQL `updateRefs` takes the request's lock before it plans. An API
  write's push processing and a newer push's can no longer interleave, so
  the older head is never recorded over the newer one.
- **Replay of push processing after a database lock.** `after_api_commit`
  replays `process_push_event` after a SQLite lock, up to
  `SQLITE_WRITE_RETRY_ATTEMPTS` times. Inside `replayable_push()`
  (`workflow_service`) each step done is remembered: webhooks scheduled,
  runs committed, pull request heads moved. A replay skips what an earlier
  attempt sent or committed, and still raises `synchronize` for a head an
  earlier attempt committed. If the lock persists, the activity is dropped
  and a warning is logged.
- **Moving the ref back after other failures.** `record_moved_branch` and
  `replay_ref_record` now roll back and move the ref back (only while it is
  still at the new value) after any failure before the record commits, not
  only after a lock that persists. An `after_commit` listener separates
  these from failures after a successful commit, which leave the ref as
  recorded. `move_ref_back` no longer raises when the repository is gone
  from disk.

## Not done

- The REST routes still take the lock with `hold_repository_lock`,
  released by `RequestContextMiddleware` once the response is sent. Each
  writes one repository per request, so moving them to `async with` would
  re-indent the route bodies and change no behaviour. GraphQL
  `createCommitOnBranch` did the same until github-emulator#158. It now
  releases its lock when its field is done, as `updateRefs` does, so a
  request that mixes the two fields across repositories cannot deadlock
  with its mirror image.
- The replay is in process, not a durable queue: a restart during the
  replay loses the activity.
- The git transport's post-push task and `updateRefs` still drop push
  processing after a database lock. Only `after_api_commit` replays it.

## Evidence

- `tests/test_ref_write_ordering.py`:
  - a newer git push waits for an API write's push processing, and the
    branch and pull request head end at the newer commit;
  - `updateRefs` waits for an API write to the repository;
  - a transient lock on the `synchronize` commit is replayed with one push
    run, one `pull_request_target` run and one webhook of each;
  - after failures other than a lock, the ref goes back or the created ref
    is removed;
  - a failure after the commit leaves the ref;
  - two requests, each mixing `createCommitOnBranch` and `updateRefs` on
    two repositories in opposite orders, both complete (#158). Against the
    request-lifetime lock this test times out.
- `uv run pytest tests/test_api_commit_lock_replay.py tests/test_update_refs_graphql.py tests/test_post_push_step_failure.py tests/test_ref_write_ordering.py`
