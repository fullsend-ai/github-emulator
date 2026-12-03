"""The shipped Compose and Vagrant runners verify the emulator's certificate.

Both reach the emulator at ``https://ghemu.local``, the name Caddy's
certificate carries, and trust Caddy's root CA, which the emulator exports
without its private key (issue #42).
"""

import configparser
import re
import shlex
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parents[1]
COMPOSE = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
EMULATOR = COMPOSE["services"]["github-emulator"]
RUNNER = COMPOSE["services"]["actions-runner"]
VAGRANTFILE = (REPO_ROOT / "Vagrantfile").read_text(encoding="utf-8")
EXPORT_SCRIPT = REPO_ROOT / "scripts" / "export-caddy-root-ca.sh"
VERIFY_OFF = ("0", "false", "no")


def _environment(service):
    return dict(item.split("=", 1) for item in service.get("environment") or [])


def _env_default(value):
    """The value Compose substitutes when the variable is unset."""
    match = re.fullmatch(r"\$\{\w+:-([^}]*)\}", value)
    return match.group(1) if match else value


def _mounts(service):
    """Volume name -> container path."""
    return {item.split(":")[0]: item.split(":")[1] for item in service.get("volumes") or []}


def test_compose_runner_verifies_ghemu_local():
    env = _environment(RUNNER)
    assert env["GITHUB_EMULATOR_URL"] == "https://ghemu.local"
    assert _env_default(env["RUNNER_TLS_VERIFY"]).lower() not in VERIFY_OFF
    assert env["SSL_CERT_FILE"] == "/etc/ssl/certs/ca-certificates.crt"
    assert "ghemu.local" in EMULATOR["networks"]["default"]["aliases"]


def test_compose_runner_trusts_the_exported_root_ca():
    export = _environment(EMULATOR)["CADDY_ROOT_CA_EXPORT"]
    shared = [
        name for name, path in _mounts(EMULATOR).items()
        if export.startswith(path + "/") and name in _mounts(RUNNER)
    ]
    assert shared, "the runner does not mount the volume the root CA is exported to"
    runner_path = _mounts(RUNNER)[shared[0]] + export.removeprefix(_mounts(EMULATOR)[shared[0]])
    entrypoint = "\n".join(RUNNER["entrypoint"])
    assert f"cp {runner_path} /usr/local/share/ca-certificates/" in entrypoint
    assert "update-ca-certificates" in entrypoint
    # Caddy's data directory holds the CA's private key; only the emulator
    # mounts it.
    caddy_data = [name for name, path in _mounts(EMULATOR).items() if path.endswith("/caddy")]
    assert caddy_data and caddy_data[0] not in _mounts(RUNNER)


def test_supervisord_runs_the_export_script():
    conf = configparser.ConfigParser(interpolation=None)
    conf.read(REPO_ROOT / "supervisord.conf")
    command = shlex.split(conf["program:caddy-root-ca"]["command"])
    # The image copies the repository to /app.
    assert Path(command[-1]) == Path("/app") / EXPORT_SCRIPT.relative_to(REPO_ROOT)


def test_export_script_copies_only_the_root_certificate(tmp_path):
    authority = tmp_path / "home" / ".local" / "share" / "caddy" / "pki" / "authorities" / "local"
    authority.mkdir(parents=True)
    (authority / "root.crt").write_text("CERT\n")
    (authority / "root.key").write_text("KEY\n")
    dest = tmp_path / "export" / "root.crt"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "CADDY_ROOT_CA_EXPORT": str(dest)}
    subprocess.run(["sh", str(EXPORT_SCRIPT)], env=env, check=True, timeout=30)
    assert dest.read_text() == "CERT\n"
    assert dest.stat().st_mode & 0o777 == 0o644
    assert sorted(p.name for p in dest.parent.iterdir()) == ["root.crt"]


def test_export_script_does_nothing_without_a_destination(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    subprocess.run(["sh", str(EXPORT_SCRIPT)], cwd=home, env=env, check=True, timeout=30)
    assert list(home.iterdir()) == []


def _vagrant_default(name):
    match = re.search(rf'"{name}" => ENV\.fetch\("{name}", "([^"]*)"\)', VAGRANTFILE)
    assert match, f"Vagrantfile sets no default for {name}"
    return match.group(1)


def test_vagrant_runner_verifies_ghemu_local():
    assert _vagrant_default("GITHUB_EMULATOR_URL") == "https://ghemu.local"
    assert _vagrant_default("RUNNER_TLS_VERIFY").lower() not in VERIFY_OFF
    runner_vm = VAGRANTFILE[VAGRANTFILE.index('config.vm.define "runner"'):]
    assert re.search(r"echo \"[\d.]+ ghemu\.local\" >> /etc/hosts", runner_vm)
    assert "Environment=SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt" in runner_vm


def test_vagrant_runner_ca_step_reads_what_make_writes():
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    written = re.search(r"^VM_RUNNER_CA := (\S+)$", makefile, re.MULTILINE).group(1)
    assert "vagrant provision runner --provision-with ghemu-ca" in makefile
    assert re.search(r'runner\.vm\.provision "ghemu-ca", type: "shell"', VAGRANTFILE)
    assert f'File.expand_path("{written}", File.dirname(__FILE__))' in VAGRANTFILE
