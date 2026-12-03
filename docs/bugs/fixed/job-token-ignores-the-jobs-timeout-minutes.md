# Bug: the upstream-runner job token ignores the job's timeout-minutes

Status: fixed 2026-12-03 (issue #70).

## Summary

- `job_token_lifetime` issues the job token for the job's timeout plus 5
  minutes, capped at 24 hours. It reads `timeout_minutes` from the job, but
  `WorkflowJob` had no such column. The parsed `timeout-minutes` was never
  stored, so every token lived 365 minutes. That is longer than a
  `timeout-minutes: 30` job may run. It also expires before a job with more
  than 360 minutes ends, and that job's completion report then gets 401.
- `_with_gh_enterprise_token` filled each enterprise variable on its own. A
  step that set only `GITHUB_ENTERPRISE_TOKEN` still got
  `GH_ENTERPRISE_TOKEN` mirrored from `GH_TOKEN`. `gh` reads
  `GH_ENTERPRISE_TOKEN` first, so it used the mirrored token, not the one
  the workflow chose.

## Fix

- New nullable column `workflow_jobs.timeout_minutes` (migration 0022).
  NULL means the default (360).
- Job creation stores the parsed `timeout-minutes` when it is a positive
  number. An expression is not evaluated and gets the default. Instances of
  a dynamic matrix copy it in `workflow_scheduler`.
- The token is mirrored into the enterprise variables only when the step's
  environment sets neither of them.

## Evidence

- `tests/actions/test_runner_job_outputs.py`: jobs created with
  `timeout-minutes: 30` and with none. The test checks the stored value,
  `job_token_lifetime`, and the issued token's `exp - iat`.
- `tests/actions/test_dynamic_matrix.py`: every matrix instance keeps the
  timeout.
- `tests/actions/test_runner_gh_host.py`: a step with
  `GITHUB_ENTERPRISE_TOKEN` and `GH_TOKEN` gets no `GH_ENTERPRISE_TOKEN`.
- `tests/test_database_migrations.py`: 0022 adds the column to a database at
  0021 and keeps existing jobs, which get NULL.
