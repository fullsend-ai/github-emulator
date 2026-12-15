"""scripts/ci-workflow-smoke.sh: what a run that never finished prints (#88).

print_unfinished_jobs, the empty-run_id guard and the `api` helper they use
are cut out of the script and run under `set -euo pipefail`. A curl stub on
PATH stands in for the emulator: it writes $STUB_BODY to the -o file and
prints $STUB_CODE for -w, the way the script's job-log fetch reads them.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ci-workflow-smoke.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not all(shutil.which(tool) for tool in ("bash", "jq", "awk", "tail")),
    reason="ci-workflow-smoke.sh needs bash, jq, awk and tail",
)

CURL = """#!/bin/sh
out=
write=
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) write="$2"; shift ;;
  esac
  shift
done
[ -n "$out" ] && printf '%s' "$STUB_BODY" >"$out"
[ -n "$write" ] && printf '%s' "$STUB_CODE"
exit 0
"""


def _cut(pattern: str) -> str:
    return re.search(pattern, SCRIPT.read_text(), re.M | re.S).group(0)


def _run(tmp_path: Path, commands: str, jobs: dict | None = None, code: str = "200", body: str = ""):
    functions = _cut(r"^api\(\) \{\n.*?^\}\n") + _cut(r"^print_unfinished_jobs\(\) \{\n.*?^\}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(CURL)
    (bin_dir / "curl").chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    script = (
        "set -euo pipefail\n"
        f"API=http://emulator/api/v3 TOKEN=t ORG=o REPO=r WORK={work}\n"
        f"run_id=7 status=queued\njobs='{json.dumps(jobs if jobs is not None else {'jobs': []})}'\n"
        f"{functions}{commands}"
    )
    return subprocess.run(
        [shutil.which("bash"), "-c", script], capture_output=True, text=True, timeout=60,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "STUB_CODE": code, "STUB_BODY": body},
    )


def _job(**extra):
    return {"id": 11, "name": "build", "status": "in_progress", **extra}


STEPS = [
    {"number": 1, "name": "Set up job", "status": "completed", "conclusion": "success"},
    {"number": 2, "name": "Run tests", "status": "in_progress", "conclusion": None},
]


def test_a_job_with_steps_and_a_log_prints_its_status_steps_and_log_tail(tmp_path):
    body = "".join(f"line {n}\n" for n in range(1, 31))
    result = _run(tmp_path, "print_unfinished_jobs\n", {"jobs": [_job(steps=STEPS)]}, body=body)

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert lines[:5] == [
        "run 7 did not complete within 120s (last status: queued)",
        "  job build (id 11): status in_progress",
        "    step 1 Set up job: completed, conclusion success",
        "    step 2 Run tests: in_progress, conclusion null",
        "    last 20 lines of the job log:",
    ]
    # Only the last 20 of the 30 lines, indented.
    assert lines[5:] == [f"      line {n}" for n in range(11, 31)]
    assert "no steps" not in result.stderr


def test_a_job_whose_steps_are_null_prints_no_steps(tmp_path):
    result = _run(tmp_path, "print_unfinished_jobs\n", {"jobs": [_job(steps=None)]}, body="x\n")

    assert result.returncode == 0, result.stderr
    assert "  job build (id 11): status in_progress" in result.stderr
    assert "    no steps" in result.stderr
    assert "    step " not in result.stderr


def test_a_missing_job_log_prints_the_http_status(tmp_path):
    result = _run(tmp_path, "print_unfinished_jobs\n", {"jobs": [_job(steps=STEPS)]}, code="404")

    assert result.returncode == 0, result.stderr
    assert "    no job log available (HTTP 404)" in result.stderr
    assert "last 20 lines" not in result.stderr


def test_an_empty_job_log_is_reported_as_empty(tmp_path):
    result = _run(tmp_path, "print_unfinished_jobs\n", {"jobs": [_job(steps=STEPS)]}, code="200", body="")

    assert result.returncode == 0, result.stderr
    assert "    the job log is empty" in result.stderr
    assert "no job log available" not in result.stderr
    assert "last 20 lines" not in result.stderr


def test_a_run_with_no_jobs_says_so(tmp_path):
    result = _run(tmp_path, "print_unfinished_jobs\n", {"jobs": []})

    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == [
        "run 7 did not complete within 120s (last status: queued)",
        "  the run has no jobs",
    ]


def test_an_empty_run_id_fails_with_the_no_run_message(tmp_path):
    guard = _cut(r'^if \[ -z "\$run_id" \]; then\n.*?^fi\n')
    script = f"set -euo pipefail\nORG=o REPO=r run_id=\n{guard}echo reached-after-guard\n"
    result = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, timeout=60)

    assert result.returncode == 1
    assert result.stderr == "FAIL: no workflow_dispatch run appeared in o/r within 120s\n"
    assert "reached-after-guard" not in result.stdout


def test_a_set_run_id_passes_the_guard(tmp_path):
    guard = _cut(r'^if \[ -z "\$run_id" \]; then\n.*?^fi\n')
    script = f"set -euo pipefail\nORG=o REPO=r run_id=7\n{guard}echo reached-after-guard\n"
    result = subprocess.run([shutil.which("bash"), "-c", script], capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "reached-after-guard\n"
