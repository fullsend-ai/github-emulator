# Document the runner broker's protocol additions and in-memory state

## Goal

Record the broker behaviour the runner lifecycle work (#29) added, check its
messages against a pinned upstream runner, and make the in-memory broker
state's limits explicit (#72).

## Implementation

- `docs/guides/runner-broker-protocol.md` covers the following:
  - the `JobCancellation` message and its `(1 << 40) + job_id` id range;
  - re-sending a cancellation until the runner deletes it;
  - the `TaskAgentJobNotFoundException` `404`;
  - a cancelled job keeping `conclusion=cancelled`;
  - self-delete versus REST delete of a busy runner;
  - the in-memory state, and the single-process requirement.
- `tests/fixtures/upstream_runner_contracts.json` records, from the
  `actions/runner` sources at `v2.338.2` (the CI stack's pinned version):
  - the `TaskAgentMessage`, `JobCancelMessage` and `WrappedException`
    contracts;
  - the `TaskAgentJobNotFoundException` mapping.
- `tests/actions/test_runner_protocol_upstream_contract.py` covers the
  following:
  - it parses the broker's job message, cancellation and `404` body into
    those contracts, as Newtonsoft reads them;
  - it fails when the CI stack's pinned runner version moves away from the
    fixture's.
- [ADR-0005](../../decisions/ADR-0005-runner-broker-state-in-one-process.md)
  keeps the state in memory, in one process, rather than persisting it or
  refusing multi-worker use at startup.
- The two restart cases were bugs:
  [cancellation-lost-after-a-broker-restart](../../bugs/fixed/cancellation-lost-after-a-broker-restart.md).
  A busy runner's hold is now rebuilt on its first poll after a restart.

## Verification

- `uv run pytest tests/actions/test_runner_broker_restart.py`:
  - the original 4 of 5 failed before the fix;
  - all pass after it (8 test functions, 10 cases with the
    Online/Busy parametrization, grown with the masking and held-job-id
    regression tests added with migration 0023).
- `uv run pytest tests/actions/test_runner_protocol_upstream_contract.py`:
  5 passed.
- Runner broker suites: `tests/actions/test_runner_*.py` and
  `tests/actions/test_job_claim_race.py`.
