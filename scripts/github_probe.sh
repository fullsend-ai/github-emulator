#!/usr/bin/env bash
# The capabilities matrix's api.github.com reachability probe, sourced by
# .github/workflows/self-contained-smoke.yml and executed by
# tests/test_github_probe.py, which follows the tests/test_ci_stack_*.py
# pattern of cutting the functions out and running them under
# set -euo pipefail against deterministic stubs.
#
# Any HTTP answer (403 from anonymous rate limiting included) means
# api.github.com still resolves and TLS works. No answer at all shows as
# 000 (defensive: with the || capture every curl failure becomes
# curl-exit-N); curl-level failures show as curl-exit-* (6: DNS resolution,
# 60: TLS verification, 7: connection). The verbose trace of the failing
# request itself is kept in the caller's error file: a second request that
# a transient failure may let succeed would prove nothing.

# Print the probe result for $1 (an HTTP status code, 000, or curl-exit-N),
# keeping curl's verbose trace in $2. Never fails: a curl error becomes the
# result value, so bash -e cannot kill the step before the summary table.
github_probe_capture() {
    local url="$1" errfile="$2" code
    code="$(curl -s -v -o /dev/null -w '%{http_code}' "$url" 2>"$errfile")" \
        || code="curl-exit-$?"
    printf '%s' "$code"
}

# Emit the failure annotation and the trace tail from $2 when $1 is a
# failure value, and return 1; return 0 on any HTTP answer. The exit
# decision stays with the caller, which defers it past the local assertions
# so their errors are not hidden by the probe's.
github_probe_report() {
    local value="$1" errfile="$2"
    case "$value" in
        000|curl-exit-*)
            echo "::error::api.github.com probe failed: $value"
            tail -n 40 "$errfile" || true
            return 1
            ;;
    esac
    return 0
}
