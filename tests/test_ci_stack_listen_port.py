"""scripts/ci-stack.sh with CI_STACK_LISTEN_PORT: uvicorn binds another port
and iptables nat rules send CI_STACK_PORT to it (#150).

These run the real script with stubs: CI_STACK_PYTHON stands in for
`python -m uvicorn ...`, and iptables, sudo and ip on PATH stand in for the
real ones. The iptables stub only records its arguments, so the stub
emulator plays the nat rule's part: it records the port it was told to bind
and serves on STUB_SERVE_PORT, the public port, when that is set.
"""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ci-stack.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not all(shutil.which(tool) for tool in ("bash", "curl", "openssl")),
    reason="ci-stack.sh needs bash, curl and openssl",
)

STUB_PYTHON = """#!/usr/bin/env bash
if [ "$1" = -c ]; then exec "$STUB_PY" "$@"; fi
if [ "$1" = -m ] && [ "$2" = uvicorn ]; then
  port=
  while [ $# -gt 0 ]; do
    if [ "$1" = --port ]; then port="$2"; fi
    shift
  done
  echo "$port" >"$STUB_BOUND"
  case "$STUB_MODE" in
    serve) exec "$STUB_PY" -m http.server --bind 127.0.0.1 --directory "$STUB_SITE" "${STUB_SERVE_PORT:-$port}" ;;
    exit) echo "stub emulator exiting" >&2; exit 1 ;;
  esac
fi
exec sleep 600
"""
IPTABLES = '#!/bin/sh\necho "$*" >>"$IPTABLES_CALLS"\n'
SUDO = '#!/bin/sh\n[ "$1" = -n ] && shift\n"$@"\n'
# The machine's address, as `ip -4 route get` prints it: loopback, so the
# readiness check reaches the stub emulator.
IP = '#!/bin/sh\necho "1.1.1.1 via 10.0.0.1 dev eth0 src 127.0.0.1 uid 1000"\n'


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write_stubs(bin_dir: Path, stubs: dict[str, str]) -> None:
    bin_dir.mkdir()
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)


@pytest.fixture
def stack(tmp_path):
    """Run ci-stack.sh with stubs; always `stop` afterwards."""
    python = tmp_path / "python"
    python.write_text(STUB_PYTHON)
    python.chmod(0o755)
    site = tmp_path / "site"
    (site / "api").mkdir(parents=True)
    (site / "api" / "v3").write_text("{}")
    bin_dir = tmp_path / "bin"
    _write_stubs(bin_dir, {"iptables": IPTABLES, "sudo": SUDO, "ip": IP})
    calls = tmp_path / "iptables-calls"
    state = tmp_path / "stack"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CI_STACK_", "GITHUB_EMULATOR_"))}
    env.update(
        PATH=f"{bin_dir}:{env.get('PATH', '')}",
        CI_STACK_DIR=str(state),
        CI_STACK_PORT=str(_free_port()),
        CI_STACK_PYTHON=str(python),
        CI_STACK_START_TIMEOUT="15",
        IPTABLES_CALLS=str(calls),
        STUB_BOUND=str(tmp_path / "bound-port"),
        STUB_PY=sys.executable,
        STUB_SITE=str(site),
        STUB_MODE="serve",
    )

    class Stack:
        port = env["CI_STACK_PORT"]
        rules = state / "nat-rules"

        @staticmethod
        def run(command: str, **extra: str):
            env.update(extra)
            return subprocess.run(
                ["bash", str(SCRIPT), command], env=env, capture_output=True, text=True, timeout=120
            )

        @staticmethod
        def bound() -> str:
            return Path(env["STUB_BOUND"]).read_text().strip()

        @staticmethod
        def calls() -> list[str]:
            return calls.read_text().splitlines() if calls.exists() else []

    yield Stack
    subprocess.run(["bash", str(SCRIPT), "stop"], env=env, capture_output=True, timeout=60)


def _rules(public: str, listen: str, addr: str = "127.0.0.1") -> list[str]:
    return [
        f"{chain} -d {addr}/32 -p tcp --dport {public} -j DNAT --to-destination {addr}:{listen}"
        for chain in ("OUTPUT", "PREROUTING")
    ]


@pytest.mark.parametrize("same", [False, True], ids=["unset", "equal"])
def test_without_a_differing_listen_port_uvicorn_binds_the_port_and_no_rules_are_added(stack, same):
    extra = {"CI_STACK_LISTEN_PORT": stack.port} if same else {}
    result = stack.run("start", **extra)

    assert result.returncode == 0, result.stderr
    assert stack.bound() == stack.port
    assert "forwarded" not in result.stdout
    assert not stack.rules.exists()

    assert stack.run("stop").returncode == 0
    assert stack.calls() == []


def test_a_differing_listen_port_adds_rules_and_stop_deletes_exactly_those(stack):
    listen = str(_free_port())
    # Only the public port answers: the readiness check must go through it.
    result = stack.run("start", CI_STACK_LISTEN_PORT=listen, STUB_SERVE_PORT=stack.port)

    assert result.returncode == 0, result.stderr
    assert stack.bound() == listen
    rules = _rules(stack.port, listen)
    assert stack.calls() == [f"-w -t nat -I {rule}" for rule in rules]
    assert stack.rules.read_text().splitlines() == rules
    assert f"port {stack.port} forwarded to {listen}" in result.stdout
    assert f"emulator http://127.0.0.1:{stack.port} " in result.stdout

    assert stack.run("stop").returncode == 0
    assert stack.calls()[2:] == [f"-w -t nat -D {rule}" for rule in rules]
    assert not stack.rules.exists()

    # A second stop has nothing left to delete.
    assert stack.run("stop").returncode == 0
    assert len(stack.calls()) == 4


def test_a_failed_start_deletes_the_rules_it_added(stack):
    listen = str(_free_port())
    result = stack.run("start", CI_STACK_LISTEN_PORT=listen, STUB_MODE="exit")

    assert result.returncode == 1
    assert "start failed; stopping what it launched" in result.stderr
    rules = _rules(stack.port, listen)
    assert stack.calls() == [f"-w -t nat -I {rule}" for rule in rules] + [f"-w -t nat -D {rule}" for rule in rules]
    assert not stack.rules.exists()


def test_the_port_check_before_start_checks_the_listen_port(stack, tmp_path):
    listen = _free_port()
    # Another HTTP server already answers on the listen port.
    server = subprocess.Popen(
        [sys.executable, "-m", "http.server", "--bind", "127.0.0.1", "--directory", str(tmp_path), str(listen)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", listen), timeout=1).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "the other server did not start"
                time.sleep(0.1)
        result = stack.run("start", CI_STACK_LISTEN_PORT=str(listen))
    finally:
        server.terminate()
        server.wait()

    assert result.returncode == 1
    assert f"another server holds port {listen}" in result.stderr
    assert stack.calls() == []


def test_the_bind_check_names_the_listen_port_not_the_public_port(stack):
    """#147's pre-start port_free test-bind targets CI_STACK_LISTEN_PORT."""
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        listen = str(holder.getsockname()[1])
        # A listener that does not speak HTTP: only the test-bind sees it.
        result = stack.run("start", CI_STACK_LISTEN_PORT=listen)

    assert result.returncode == 1
    assert f"port {listen} is already in use, so the emulator cannot listen on 127.0.0.1:{listen}" in result.stderr
    assert f"listeners on port {listen}:" in result.stderr
    assert f"port {stack.port} is already in use" not in result.stderr
    assert stack.calls() == []


@pytest.mark.parametrize("value", ["abc", "0", "65536", "-1", "08443", "84 43"])
def test_a_listen_port_that_is_not_a_port_number_is_refused(stack, value):
    result = stack.run("start", CI_STACK_LISTEN_PORT=value)

    assert result.returncode == 2
    assert f"CI_STACK_LISTEN_PORT must be a port number from 1 to 65535, got '{value}'" in result.stderr
    assert stack.calls() == []


def _start_with_only(tmp_path: Path, stubs: dict[str, str]):
    """`start` with a differing listen port and only these stubs on PATH."""
    bin_dir = tmp_path / "only"
    _write_stubs(bin_dir, stubs)
    (bin_dir / "dirname").symlink_to(shutil.which("dirname"))
    return subprocess.run(
        [shutil.which("bash"), str(SCRIPT), "start"],
        env={"PATH": str(bin_dir), "CI_STACK_DIR": str(tmp_path / "stack"),
             "CI_STACK_PORT": "443", "CI_STACK_LISTEN_PORT": "8443",
             "IPTABLES_CALLS": str(tmp_path / "calls")},
        capture_output=True, text=True, timeout=60,
    )


def test_a_differing_listen_port_without_iptables_is_refused(tmp_path):
    result = _start_with_only(tmp_path, {"sudo": SUDO})

    assert result.returncode == 2
    assert "CI_STACK_LISTEN_PORT=8443 differs from CI_STACK_PORT=443 and needs iptables" in result.stderr
    assert not (tmp_path / "stack").exists()


@pytest.mark.parametrize("sudo", [None, "#!/bin/sh\necho 'sudo: a password is required' >&2\nexit 1\n"],
                         ids=["missing", "needs-password"])
def test_a_differing_listen_port_without_passwordless_sudo_is_refused(tmp_path, sudo):
    stubs = {"iptables": IPTABLES}
    if sudo:
        stubs["sudo"] = sudo
    result = _start_with_only(tmp_path, stubs)

    assert result.returncode == 2
    assert "CI_STACK_LISTEN_PORT=8443 differs from CI_STACK_PORT=443 and needs passwordless sudo" in result.stderr
    assert not (tmp_path / "stack").exists()
    assert not (tmp_path / "calls").exists()


# An iptables that keeps the nat table in $IPTABLES_RULES, one rule per line,
# so -C sees what -I added and -D deletes the first match.
IPTABLES_TABLE = """#!/bin/sh
echo "$*" >>"$IPTABLES_CALLS"
op="$4"
shift 4
rule="$*"
touch "$IPTABLES_RULES"
case "$op" in
  -C) grep -qxF -- "$rule" "$IPTABLES_RULES" || { echo "iptables: Bad rule (does a matching rule exist in that chain?)." >&2; exit 1; } ;;
  -I) echo "$rule" >>"$IPTABLES_RULES" ;;
  -D)
    grep -qxF -- "$rule" "$IPTABLES_RULES" || { echo "iptables: Bad rule (does a matching rule exist in that chain?)." >&2; exit 1; }
    awk -v r="$rule" '!done && $0 == r { done = 1; next } { print }' "$IPTABLES_RULES" >"$IPTABLES_RULES.new"
    mv "$IPTABLES_RULES.new" "$IPTABLES_RULES"
    ;;
esac
"""


def _loopback_rule(public: str, listen: str) -> str:
    return f"OUTPUT -d 127.0.0.1/32 -p tcp --dport {public} -j DNAT --to-destination 127.0.0.1:{listen}"


def _run_add_nat(tmp_path: Path, settings: str, commands: str, table: str = ""):
    """add_nat and remove_nat, cut from the script, on a stub nat table
    that starts with `table`, with this machine's address 10.1.0.4."""
    text = SCRIPT.read_text()
    functions = "".join(
        re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S).group(0)
        for name in ("vm_address", "add_nat", "remove_nat")
    )
    bin_dir = tmp_path / f"bin{len(list(tmp_path.glob('bin*')))}"
    _write_stubs(bin_dir, {"iptables": IPTABLES_TABLE, "sudo": SUDO,
                           "ip": IP.replace("127.0.0.1", "10.1.0.4")})
    (tmp_path / "table").write_text(table)
    script = f"set -euo pipefail\n{settings} NAT_RULES={tmp_path}/nat-rules\n{functions}{commands}"
    return subprocess.run(
        [shutil.which("bash"), "-c", script], capture_output=True, text=True,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "IPTABLES_CALLS": str(tmp_path / "calls"),
             "IPTABLES_RULES": str(tmp_path / "table")},
    )


def test_rules_cover_the_raw_address_too(tmp_path):
    """add_nat and remove_nat with CI_STACK_RAW_ADDR set."""
    result = _run_add_nat(tmp_path, "PORT=443 LISTEN_PORT=8443 RAW_ADDR=185.199.108.200",
                          "add_nat\nremove_nat\nremove_nat\n")

    assert result.returncode == 0, result.stderr
    loopback = _loopback_rule("443", "8443")
    rules = _rules("443", "8443", "10.1.0.4") + _rules("443", "8443", "185.199.108.200")
    assert (tmp_path / "calls").read_text().splitlines() == (
        [f"-w -t nat -I {r}" for r in rules]
        + [f"-w -t nat -C {loopback}", f"-w -t nat -I {loopback}"]
        + [f"-w -t nat -D {r}" for r in rules + [loopback]]
    )
    assert "port 443 forwarded to 8443 on 10.1.0.4 185.199.108.200 127.0.0.1" in result.stdout
    assert not (tmp_path / "nat-rules").exists()
    assert (tmp_path / "table").read_text() == ""


def test_a_differing_listen_port_forwards_loopback_and_stop_deletes_that_rule(tmp_path):
    """curl and git send ghemu.localhost to 127.0.0.1 themselves (#152)."""
    settings = "HOST=ghemu.localhost PORT=443 LISTEN_PORT=9443 RAW_ADDR="
    result = _run_add_nat(tmp_path, settings, "add_nat\n")

    assert result.returncode == 0, result.stderr
    loopback = _loopback_rule("443", "9443")
    rules = _rules("443", "9443", "10.1.0.4") + [loopback]
    assert (tmp_path / "nat-rules").read_text().splitlines() == rules
    assert (tmp_path / "table").read_text().splitlines() == rules
    assert "port 443 forwarded to 9443 on 10.1.0.4 127.0.0.1" in result.stdout

    # stop: remove_nat replays the 127.0.0.1 record too.
    result = _run_add_nat(tmp_path, settings, "remove_nat\n", table=(tmp_path / "table").read_text())

    assert result.returncode == 0, result.stderr
    assert "ignoring unexpected record" not in result.stderr
    assert (tmp_path / "calls").read_text().splitlines()[-1] == f"-w -t nat -D {loopback}"
    assert (tmp_path / "table").read_text() == ""
    assert not (tmp_path / "nat-rules").exists()


def test_an_existing_loopback_rule_is_not_added_again_or_deleted(tmp_path):
    loopback = _loopback_rule("443", "9443")
    result = _run_add_nat(tmp_path, "PORT=443 LISTEN_PORT=9443 RAW_ADDR=", "add_nat\nremove_nat\n",
                          table=f"{loopback}\n")

    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert f"-w -t nat -C {loopback}" in calls
    assert f"-w -t nat -I {loopback}" not in calls
    assert f"-w -t nat -D {loopback}" not in calls
    assert "port 443 forwarded to 9443 on 10.1.0.4 127.0.0.1" in result.stdout
    assert (tmp_path / "table").read_text().splitlines() == [loopback]
    assert not (tmp_path / "nat-rules").exists()


def _run_remove_nat(tmp_path, records: str, iptables: str):
    """remove_nat, cut from the script, over a nat-rules file holding `records`."""
    text = SCRIPT.read_text()
    function = re.search(r"^remove_nat\(\) \{\n.*?^\}\n", text, re.M | re.S).group(0)
    bin_dir = tmp_path / f"bin{len(list(tmp_path.glob('bin*')))}"
    _write_stubs(bin_dir, {"iptables": iptables, "sudo": SUDO})
    (tmp_path / "nat-rules").write_text(records)
    script = f"set -euo pipefail\nNAT_RULES={tmp_path}/nat-rules\n{function}remove_nat\n"
    return subprocess.run(
        [shutil.which("bash"), "-c", script], capture_output=True, text=True,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "IPTABLES_CALLS": str(tmp_path / "calls")},
    )


def test_a_failed_deletion_keeps_its_record_and_a_later_stop_retries_it(tmp_path):
    rules = _rules("443", "8443")
    fail_first = (
        '#!/bin/sh\necho "$*" >>"$IPTABLES_CALLS"\n'
        'case "$*" in *OUTPUT*) echo "Another app is currently holding the xtables lock" >&2; exit 4;; esac\n'
    )
    result = _run_remove_nat(tmp_path, "".join(f"{r}\n" for r in rules), fail_first)

    assert result.returncode == 0, result.stderr
    assert "could not delete iptables nat rule" in result.stderr
    kept = [r for r in rules if r.startswith("OUTPUT")]
    assert (tmp_path / "nat-rules").read_text().splitlines() == kept

    result = _run_remove_nat(tmp_path, "".join(f"{r}\n" for r in kept), IPTABLES)

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "nat-rules").exists()
    assert (tmp_path / "calls").read_text().splitlines()[-1] == f"-w -t nat -D {kept[0]}"


def test_a_rule_that_is_already_gone_is_not_kept(tmp_path):
    gone = '#!/bin/sh\necho "iptables: Bad rule (does a matching rule exist in that chain?)." >&2\nexit 1\n'
    result = _run_remove_nat(tmp_path, "".join(f"{r}\n" for r in _rules("443", "8443")), gone)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert not (tmp_path / "nat-rules").exists()


def test_a_record_not_in_the_shape_add_nat_writes_is_not_replayed(tmp_path):
    result = _run_remove_nat(tmp_path, "OUTPUT 1\n-F\n", IPTABLES)

    assert result.returncode == 0, result.stderr
    assert "ignoring unexpected record" in result.stderr
    assert not (tmp_path / "calls").exists()
    assert not (tmp_path / "nat-rules").exists()
