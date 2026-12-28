"""scripts/ci-stack.sh installs dnsmasq, updating apt's lists only if it must,
and forwards other names to every usable original resolver, in order."""

import os
import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci-stack.sh"

# apt-get stand-in: records each call, fails an install while the lists are
# not "updated" (FAIL_INSTALLS=first) or always (FAIL_INSTALLS=all).
APT_GET = """#!/bin/sh
echo "$*" >>"$CALLS"
case "$*" in
  *update*) : >"$CALLS.updated" ;;
  *install*)
    if [ "$FAIL_INSTALLS" = all ] || { [ "$FAIL_INSTALLS" = first ] && [ ! -e "$CALLS.updated" ]; }; then
      echo "E: Unable to locate package dnsmasq-base" >&2
      exit 100
    fi ;;
esac
"""


def _install_dnsmasq(tmp_path: Path, *, installed=False, fail_installs="none"):
    """Run install_dnsmasq(), cut from the script, with stubs as the only PATH."""
    text = SCRIPT.read_text()
    function = re.search(r"^install_dnsmasq\(\) \{\n.*?^\}\n", text, re.M | re.S)
    assert function
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {"apt-get": APT_GET, "sudo": '#!/bin/sh\nexec "$@"\n'}
    if installed:
        stubs["dnsmasq"] = "#!/bin/sh\n"
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["/bin/bash", "-c", f"set -euo pipefail\n{function.group(0)}install_dnsmasq\necho continued"],
        capture_output=True, text=True,
        env={"PATH": str(bin_dir), "CALLS": str(calls), "FAIL_INSTALLS": fail_installs},
    )
    lines = calls.read_text().splitlines() if calls.exists() else []
    return result, ["update" if "update" in line else "install" for line in lines]


def test_already_installed_calls_no_apt(tmp_path):
    result, calls = _install_dnsmasq(tmp_path, installed=True)
    assert result.returncode == 0
    assert calls == []


def test_install_that_works_first_time_does_not_update(tmp_path):
    result, calls = _install_dnsmasq(tmp_path)
    assert result.returncode == 0
    assert calls == ["install"]
    assert result.stdout.strip() == "continued"


def test_failed_install_updates_and_retries(tmp_path):
    result, calls = _install_dnsmasq(tmp_path, fail_installs="first")
    assert result.returncode == 0, result.stderr
    assert calls == ["install", "update", "install"]
    assert result.stdout.strip() == "continued"
    # The first, failed attempt stays quiet.
    assert "Unable to locate package" not in result.stderr


def test_install_failing_twice_stops_with_apts_error(tmp_path):
    result, calls = _install_dnsmasq(tmp_path, fail_installs="all")
    assert result.returncode != 0
    assert calls == ["install", "update", "install"]
    assert "continued" not in result.stdout
    assert "E: Unable to locate package dnsmasq-base" in result.stderr


# sudo stand-in: records dnsmasq's argv, one argument per line, drains what
# is piped to tee, and does nothing else, so /etc stays untouched.
SUDO_RECORDING = """#!/bin/sh
case "$1" in
  dnsmasq) shift; printf '%s\\n' "$@" >"$DNSMASQ_ARGV" ;;
  tee) cat >/dev/null ;;
esac
"""

PROXY_RUNNER_RESOLV_CONF = (
    "# GitHub-hosted runner with the egress proxy (actions/runner-images#15583)\n"
    "nameserver 127.0.0.100\n"
    "nameserver 127.0.0.53\n"
    "nameserver 168.63.129.16\n"
    "options edns0 trust-ad\n"
    "search example.internal\n"
)


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SCRIPT.read_text(), re.M | re.S)
    assert match
    return match.group(0)


def _dns_upstreams(tmp_path: Path, resolv_conf: str) -> list[str]:
    path = tmp_path / "resolv.conf"
    path.write_text(resolv_conf)
    result = subprocess.run(
        ["/bin/bash", "-c", f"set -euo pipefail\n{_function('dns_upstreams')}dns_upstreams \"$1\"",
         "bash", str(path)],
        capture_output=True, text=True, check=True,
    )
    return result.stdout.splitlines()


def test_upstreams_skip_the_egress_proxy_and_keep_the_fallbacks_in_order(tmp_path):
    assert _dns_upstreams(tmp_path, PROXY_RUNNER_RESOLV_CONF) == ["127.0.0.53", "168.63.129.16"]


def test_upstreams_on_a_plain_runner_are_systemd_resolved(tmp_path):
    assert _dns_upstreams(tmp_path, "nameserver 127.0.0.53\noptions edns0 trust-ad\n") == ["127.0.0.53"]


def test_upstreams_skip_dnsmasq_itself_repeats_and_comments(tmp_path):
    resolv_conf = (
        "# nameserver 10.0.0.9\n"
        "nameserver 127.0.0.2\n"
        "nameserver 10.0.0.1\n"
        "nameserver 10.0.0.1\n"
        "nameserver ::1\n"
    )
    assert _dns_upstreams(tmp_path, resolv_conf) == ["10.0.0.1", "::1"]


def test_upstreams_can_be_empty(tmp_path):
    assert _dns_upstreams(tmp_path, "nameserver 127.0.0.100\nnameserver 127.0.0.2\n") == []


def _localhost_dns(tmp_path: Path, resolv_conf: str):
    """localhost_dns(), cut from the script, with a saved resolv.conf and
    stubs that keep it away from /etc, apt and the network."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "resolv.conf.orig").write_text(resolv_conf)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {"sudo": SUDO_RECORDING, "dnsmasq": "#!/bin/sh\n", "uname": "#!/bin/sh\necho Linux\n"}
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    functions = "".join(_function(name) for name in ("install_dnsmasq", "dns_upstreams", "localhost_dns"))
    settings = (
        f"LOCALHOST_DNS=1 HOST=ghemu.localhost DIR={state} RAW_HOST=0 RAW_ADDR= "
        "RAW_NAME=raw.githubusercontent.com\nvm_address() { echo 10.1.0.68; }\n"
    )
    argv = tmp_path / "dnsmasq-argv"
    result = subprocess.run(
        ["/bin/bash", "-c", f"set -euo pipefail\n{settings}{functions}localhost_dns\n"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "DNSMASQ_ARGV": str(argv)},
    )
    return result, argv.read_text().splitlines() if argv.exists() else None


def test_dnsmasq_forwards_to_every_usable_resolver_in_order(tmp_path):
    """Not to the egress proxy's 127.0.0.100, and keeping its fallbacks (#178)."""
    result, argv = _localhost_dns(tmp_path, PROXY_RUNNER_RESOLV_CONF)

    assert result.returncode == 0, result.stderr
    assert "--strict-order" in argv
    assert [a for a in argv if a.startswith("--server=")] == [
        "--server=127.0.0.53", "--server=168.63.129.16"]
    assert "--address=/ghemu.localhost/10.1.0.68" in argv
    assert "other names via 127.0.0.53 168.63.129.16, in that order" in result.stdout


def test_dnsmasq_on_a_plain_runner_forwards_to_systemd_resolved(tmp_path):
    result, argv = _localhost_dns(tmp_path, "nameserver 127.0.0.53\noptions edns0 trust-ad\n")

    assert result.returncode == 0, result.stderr
    assert [a for a in argv if a.startswith("--server=")] == ["--server=127.0.0.53"]
    assert "other names via 127.0.0.53, in that order" in result.stdout


def test_no_usable_resolver_stops_before_starting_dnsmasq(tmp_path):
    result, argv = _localhost_dns(tmp_path, "nameserver 127.0.0.100\n")

    assert result.returncode == 1
    assert argv is None
    assert "no usable nameserver" in result.stderr
