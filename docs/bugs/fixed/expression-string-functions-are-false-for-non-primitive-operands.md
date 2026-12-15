# Bug: expression string functions match an array or object as text

Status: fixed 2026-12-15. Issue #159, found in the review of #143.

## Summary

On GitHub Actions, `contains`, `startsWith` and `endsWith` compare two
primitives (string, number, boolean, null) and give `false` otherwise.
`contains` also searches an array haystack. An array or object is never
converted to a string and matched as text.

Both expression evaluators did convert it. The string branch of `contains`
turned a list or dict needle into text, and `startsWith`/`endsWith` did the
same to both operands. The text was JSON on the emulator runner
(`_expression_string`) and Python `str()` on the server (`_string`). So
`contains('[]', fromJSON('[]'))` was `true` on the runner and on the server,
and `false` on Actions. `startsWith(inputs.items, '[')` matched an array
haystack by its text in the same way.

Runner and server agreed with each other, so the internal parity tests could
not see the divergence.

## Fix

Both evaluators got the same change:
`src/runners/emulator/runner.py` (`_StepIfParser._call`) and
`src/app/services/workflow_expressions.py` (`_IfExpressionParser._call`).

- `contains`: the string branch returns `false` for a list or dict needle.
  An object haystack stays `false`. An array haystack is unchanged: it
  contains an item equal to the needle.
- `startsWith`/`endsWith`: return `false` when either operand is a list or
  dict. Primitives still compare case-insensitively as before.

## Actions-side evidence

What was checked, and how far it goes:

- `contains`: issue #159 pins `contains('[]', fromJSON('[]'))` as `false` on
  Actions. The issue states the result; the run transcript is not stored in
  this repository.
- `startsWith`/`endsWith`: not observed on a real Actions run. They rest on
  the string-casting table in the upstream expressions reference, which says
  arrays and objects are not converted to a string. `contains`,
  `startsWith` and `endsWith` are the functions documented to cast their
  arguments to a string. Issue #159 asked to verify these two against
  Actions before changing them; the documented casting rule is the only
  evidence for them. If a real run later shows a different result for an
  array or object operand, this entry and both evaluators need revisiting.

## Tests

`tests/actions/test_render_github_parity.py`
(`test_string_functions_are_false_for_an_array_or_object_operand`) renders
each expression on the server and finishes it on the emulator runner
(`_server_then_runner`), and requires both to give the same answer:

- `false` for `contains('[]', fromJSON('[]'))`,
  `contains('{}', fromJSON('{}'))`, an array needle, `startsWith` and
  `endsWith` with a list or dict needle or haystack;
- `true`, as before, for primitive cases such as `contains('Hello', 'ell')`,
  `contains('123', 1)`, `startsWith('[]', '[')` and `endsWith('true', true)`.

The array-haystack boundary (`contains(<array>, <array>)`) is not pinned by
a test.
