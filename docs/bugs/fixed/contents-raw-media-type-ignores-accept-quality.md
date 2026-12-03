# Bug: contents pick the raw media type without weighing `q`

Status: fixed 2026-12-03.

## Summary

`GET /repos/{owner}/{repo}/contents/{path}` and `GET .../readme` answered a
file with its bytes as soon as `Accept` listed a raw media type
(`application/vnd.github.raw`, `.v3.raw` or `.raw+json`) with `q` above 0.
The other media ranges' `q` were never compared with it, so
`application/vnd.github+json;q=1, application/vnd.github.raw;q=0.1` got raw
bytes where GitHub answers with the JSON contents object.

A follow-up from the review of
`contents-ignore-the-raw-media-type-and-the-1-mib-limit.md` (issue #69).

## Fix

- `_raw_media_type` in `src/app/api/contents.py` takes the media range with
  the highest `q` among the JSON ranges (`application/json`,
  `application/vnd.github+json`, `application/vnd.github.v3+json`,
  `application/*`, `*/*`) and the raw types. On a tie the more specific range
  wins: an exact type over `application/*` over `*/*`, and a raw type over a
  JSON one, so `application/vnd.github+json, application/vnd.github.raw`
  still answers raw as before. Wildcards are answered with JSON. A range with
  `q=0` is never selected.
- The same review asked for the raw host's upstream fetch to sit with the
  other outbound HTTP: it moved from `src/app/api/raw_content.py` to
  `src/app/services/raw_upstream_service.py`, which raises
  `RawUpstreamError`; the route answers that with 502, as before.

## Tests

- `tests/test_contents_media_types.py`:
  `test_json_with_the_higher_q_is_selected_over_raw` (JSON with the higher
  `q`, in either header order, and wildcards) and
  `test_raw_with_the_higher_q_or_the_more_specific_type_is_selected`.
- `tests/test_raw_content.py`: the upstream tests patch the service module;
  `test_raw_host_upstream_connection_failure_is_502` is new.
