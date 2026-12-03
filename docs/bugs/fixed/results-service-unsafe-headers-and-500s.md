# Results service: unsafe download headers and bare 500s

Follow-ups from the review of the Actions results service (issue #52).

## Symptom

- An artifact name or MIME type carrying CR, LF or another control character
  was stored as sent. Its download put the name in `Content-Disposition` and
  the MIME type in `Content-Type`; uvicorn refuses CR/LF in header values, so
  the download failed.
- `ListArtifacts` with a non-numeric `id_filter` raised `ValueError` and
  answered a bare HTTP 500.
- Any unexpected exception in a Twirp method answered a bare 500 with no
  Twirp error body.

## Fix

In `src/app/api/actions_results.py`:

- `CreateArtifact` and `FinalizeArtifact` refuse a name with a control
  character, and a MIME type with a control character or not in media-type
  syntax (`type/subtype` plus `;` parameters), with Twirp `invalid_argument`.
- `_disposition` builds the `filename` fallback from printable ASCII only,
  and carries the exact name percent-encoded in `filename*`.
- `ListArtifacts` answers `invalid_argument` for an `id_filter` that is not
  an unsigned decimal number.
- The Twirp dispatcher logs an unexpected exception and answers a Twirp
  `internal` error (HTTP 500, `{"code": "internal", "msg": "internal error"}`).

## Regression coverage

`tests/actions/test_results_artifacts.py` covers CR/LF in the name and in the
MIME type, a malformed MIME type, a pending upload whose stored MIME type is
bad, a header-safe `Content-Disposition`, a malformed and a valid `id_filter`,
and an unexpected exception in a method.
