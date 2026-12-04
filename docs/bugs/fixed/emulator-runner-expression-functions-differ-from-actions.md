# Bug: emulator runner expression functions differ from Actions

Status: fixed 2026-12-03. Issue #74, part of #39, found in the review of #35.

## Summary

Since #35 the server leaves an expression that reads a runner-only value
(`github.workspace`, `github.token`, `job.status` ...) for the runner, and
the emulator runner (`src/runners/emulator/runner.py`) evaluates the whole
expression with `_StepIfParser`. A few things there still differed from
Actions and from the server's evaluator
(`src/app/services/workflow_expressions.py`):

- `contains`, `startsWith` and `endsWith` compared strings case-sensitively,
  and `contains` matched an array item with Python `in`.
  `${{ github.workspace && contains('ABC', 'a') }}` rendered `false`; GitHub
  renders `true`.
- Object filters (`a.*.b`, `a[*].b`) were not parsed, so a filter over a
  value only the runner resolves (a step output, say) failed.
- The server's `_json_literal` hid braces behind U+FDD0 and U+FDD1 while it
  encoded, so a value that already held one of those characters, or the
  text of their JSON escapes, came back as a brace.
- An expression in a step's `uses:` was rendered on the server. GitHub
  rejects such a workflow.

## Fix

- Runner: `startsWith`, `endsWith` and `contains` compare strings
  case-insensitively; `contains` over an array uses Actions' loose equality
  (`_loose_equal`), as the server does; an object contains nothing.
- Runner: the tokenizer and `_parse_accessors` take `.*` and `[*]`, with the
  server's semantics (a later accessor applies to each element and keeps
  those that have the property). A bare filter or index path such as
  `${{ steps.x.outputs.* }}` goes through the parser.
- Server: `_json_literal` escapes braces inside the encoded JSON strings
  directly; no character of the value stands in for one.
- Server: `build_job_graph` refuses a job whose step `uses:` holds `${{`,
  as it refuses container jobs. The reference is neither rendered nor
  named in the refusal.

## Tests

`tests/actions/test_render_github_parity.py`: each case is rendered on the
server beside a runner-only operand, finished on the emulator runner, and
compared with the value Actions gives:

- `test_string_functions_ignore_case_on_the_emulator_runner`
- `test_array_membership_uses_loose_equality_on_the_emulator_runner`
- `test_filter_accessors_on_a_value_the_runner_resolves`
- `test_noncharacters_round_trip_through_a_deferred_expression`
- `test_an_expression_in_a_step_uses_refuses_the_job_without_rendering_it`
- `test_a_step_uses_without_an_expression_is_kept`
