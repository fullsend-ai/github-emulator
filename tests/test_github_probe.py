"""scripts/github_probe.sh's failure branches, executed rather than trusted.

The probe's failure paths run in CI only when real api.github.com breaks
(issue #157), and the pass path never exercises them, so the
tests/test_ci_stack_*.py pattern applies: cut the functions out of the
script and run them under set -euo pipefail against deterministic stubs.
A closed local port stands in for the unreachable upstream; a written
trace file stands in for curl's verbose output.
"""

import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "github_probe.sh"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "self-contained-smoke.yml"

# Nothing listens here, so the connection is refused at once: curl exit 7,
# no network involved.
CLOSED_PORT = "http://127.0.0.1:1/zen"


def _functions():
    """The two probe functions, cut from the script.

    Sourcing the whole script would be fine too, but the cut keeps the
    test honest about what the workflow actually runs.
    """
    text = SCRIPT.read_text()
    capture = re.search(r"^github_probe_capture\(\) \{\n.*?^\}\n", text, re.M | re.S)
    report = re.search(r"^github_probe_report\(\) \{\n.*?^\}\n", text, re.M | re.S)
    assert capture and report, "github_probe.sh lost its functions"
    return capture.group(0), report.group(0)


def _run(code: str, *args: str) -> subprocess.CompletedProcess:
    """Run `code` with the cut functions, under set -euo pipefail."""
    capture, report = _functions()
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{capture}{report}{code}", "github-probe", *args],
        capture_output=True, text=True,
    )


def test_capture_of_a_connection_refusal_is_curl_exit_with_a_trace(tmp_path):
    errfile = tmp_path / "trace"
    result = _run('github_probe_capture "$1" "$2"', CLOSED_PORT, str(errfile))
    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"curl-exit-\d+", result.stdout)
    trace = errfile.read_text()
    # The trace of the failing request itself, not a second request.
    assert "Failed to connect" in trace or "Connection refused" in trace


def test_report_of_a_curl_failure_annotates_and_tails_the_trace(tmp_path):
    errfile = tmp_path / "trace"
    errfile.write_text("* Trying 127.0.0.1:1...\n* Failed to connect\nTRACE-LINE\n")
    result = _run('github_probe_report "$1" "$2"', "curl-exit-7", str(errfile))
    assert result.returncode == 1
    assert "::error::api.github.com probe failed: curl-exit-7" in result.stdout
    assert "TRACE-LINE" in result.stdout


def test_report_of_no_answer_annotates_and_tails_the_trace(tmp_path):
    # 000 is defensive with the || capture, but it must not discard the
    # already-captured trace either.
    errfile = tmp_path / "trace"
    errfile.write_text("* TRACE-LINE\n")
    result = _run('github_probe_report "$1" "$2"', "000", str(errfile))
    assert result.returncode == 1
    assert "::error::api.github.com probe failed: 000" in result.stdout
    assert "TRACE-LINE" in result.stdout


@pytest.mark.parametrize("code", ["200", "403"])
def test_report_of_any_http_answer_is_silent(tmp_path, code):
    errfile = tmp_path / "trace"
    errfile.write_text("* TRACE-LINE\n")
    result = _run('github_probe_report "$1" "$2"', code, str(errfile))
    assert result.returncode == 0
    assert result.stdout == ""


def test_the_smoke_workflow_uses_the_probe():
    # The tested code must be the shipped code.
    workflow = WORKFLOW.read_text()
    assert "github_probe_capture https://api.github.com/zen" in workflow
    assert 'github_probe_report "$github" "$probe_err"' in workflow
