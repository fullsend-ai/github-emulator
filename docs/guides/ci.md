# Use it in CI

This guide starts the emulator and its Actions runners inside another
repository's CI job, on the job's own Linux VM. It needs no containers and no
secrets. You get:

- the emulator as a plain process, on SQLite, over http or optional https;
- one or more runners: the Python runner, or the upstream `actions/runner`;
- an optional TLS setup with a CA made for each run;
- a site admin token made for each stack, never the published default.

Two scripts do the work: [`scripts/ci-stack.sh`](../../scripts/ci-stack.sh)
starts and stops the stack, and
[`scripts/ci-workflow-smoke.sh`](../../scripts/ci-workflow-smoke.sh) checks
that it executes a real workflow run.
[`.github/workflows/self-contained-smoke.yml`](../../.github/workflows/self-contained-smoke.yml)
runs both on every pull request, on `ubuntu-24.04` and `ubuntu-26.04`, and builds
each runner image on both releases. From a workflow in another repository, run
these scripts from a checkout of this repository, as below, or call the
composite action
[`.github/actions/emulator`](../../.github/actions/emulator/action.yml), which
wraps `ci-stack.sh` for the common case.

## Prerequisites

- Linux x64. `scripts/ci-stack.sh stats` reads `/proc`, and the upstream
  runner is the Linux x64 build.
- Python 3.11 or later, and `uv` to export the locked dependencies.
- `curl`, `git`, `jq` and `openssl`.
- `sudo` only for `CI_STACK_SYSTEM_TRUST=1`, `CI_STACK_LOCALHOST_DNS=1` and a
  `CI_STACK_LISTEN_PORT` that differs from `CI_STACK_PORT` (which also needs
  `iptables`).

## Start the stack and run a workflow

Run these from a checkout of this repository.

1. Install the emulator's locked dependencies into a virtual environment:

   ```bash
   python3 -m venv /tmp/emu-venv
   uv export -q --frozen --no-dev --no-emit-project --format requirements-txt -o /tmp/emu-requirements.txt
   /tmp/emu-venv/bin/pip install -q --require-hashes -r /tmp/emu-requirements.txt
   ```

2. Start the emulator and one Python runner. The script returns once the API
   answers, and gives up after `CI_STACK_START_TIMEOUT` seconds (default 120):

   ```console
   $ export CI_STACK_PYTHON=/tmp/emu-venv/bin/python CI_STACK_DIR=/tmp/ci-stack
   $ scripts/ci-stack.sh start
   emulator ready after 3.1s
   emulator http://127.0.0.1:8000 (pid 995), 1 python runner(s)
   admin token in /tmp/ci-stack/admin-token
   ```

3. Run a workflow on it. The smoke script creates an org and a repository,
   pushes a two-job workflow over git, dispatches it and waits for the run:

   ```console
   $ scripts/ci-workflow-smoke.sh
   ...
   run 1: success
     job produce: success
     job consume: success
   PASS: dispatch input crossed a job output into the consume job's log
   ```

   It exits 0 only when the run concludes `success` and the `consume` job's
   log holds the dispatched input. Against another URL, set `EMU`, for example
   `EMU=https://ghemu.localhost:443`. With `CI_STACK_TLS=1`, also set
   `EMU_CA=$CI_STACK_DIR/tls/ca.pem`.

4. Optional: print each process's peak memory and CPU seconds:

   ```console
   $ scripts/ci-stack.sh stats
   emulator peak_rss_mib=181 cpu_s=3.6
   runner-1 peak_rss_mib=41 cpu_s=0.4
   all runner processes now rss_mib=2
   ```

5. Stop the stack. In a workflow, run this step with `if: always()`:

   ```bash
   scripts/ci-stack.sh stop
   ```

Logs are in `$CI_STACK_DIR/emulator.log` and `$CI_STACK_DIR/runner-<n>.log`.

## The admin token

`scripts/ci-stack.sh start` writes the site admin's token to
`$CI_STACK_DIR/admin-token` (mode 600) and prints that path. Your own clients
read it from there:

```bash
TOKEN="$(cat "$CI_STACK_DIR/admin-token")"
```

If you set `GITHUB_EMULATOR_DEFAULT_ADMIN_TOKEN` before `start`, the stack
uses your value instead. Otherwise it makes one token for each state
directory, so a restart on the same `CI_STACK_DIR` keeps the same token.
`scripts/ci-workflow-smoke.sh` reads the token the same way, so give it the
same `CI_STACK_DIR`.

## Settings

All settings are optional environment variables for `scripts/ci-stack.sh`.

| Variable | Default | What it sets |
|---|---|---|
| `CI_STACK_DIR` | `.ci-stack` in the checkout | State directory: SQLite file, git repositories, logs, pid files, `admin-token` and `admin-password`. |
| `CI_STACK_PORT` | `8000` | API port. |
| `CI_STACK_LISTEN_PORT` | `CI_STACK_PORT` | Port the emulator process binds. When it differs from `CI_STACK_PORT`, iptables rules forward `CI_STACK_PORT` to it; see [Serve port 443 from another port](#serve-port-443-from-another-port). |
| `CI_STACK_PYTHON` | `python3` | Python with the locked dependencies installed. |
| `CI_STACK_START_TIMEOUT` | `120` | Seconds `start` waits for the emulator to answer. It stops waiting sooner if the emulator process exits, unless another process took the port during startup: then it waits within this time for the port to be free and launches the emulator again, up to 3 launches in all. |
| `CI_STACK_RUNNERS` | `1` | Runner processes, that is, jobs that run at once. |
| `CI_STACK_RUNNER_KIND` | `python` | `python` or `upstream` (the real `actions/runner`, Linux x64). |
| `CI_STACK_RUNNER_LABELS` | `self-hosted,linux,ubuntu-latest,ubuntu-<VERSION_ID>` on an Ubuntu host, for example `ubuntu-26.04` on 26.04. On any other OS the last label is `ubuntu-24.04` | Labels the runners serve. The default reads `ID` and `VERSION_ID` from `/etc/os-release`. |
| `CI_STACK_RUNNER_ENV` | | Extra environment for every runner and its jobs: `NAME=VALUE` lines, one per line. |
| `CI_STACK_HOST` | `127.0.0.1` | Host name the emulator puts in its URLs. |
| `CI_STACK_BIND` | `127.0.0.1` (`0.0.0.0` with `CI_STACK_LOCALHOST_DNS=1`) | Address the API listens on. Use `0.0.0.0` with a non-loopback `CI_STACK_HOST`. |
| `CI_STACK_TLS` | | `1` to serve https with a CA and certificate made for this run under `$CI_STACK_DIR/tls`. Clients trust `tls/ca.pem`; `tls/bundle.pem` adds the public roots. |
| `CI_STACK_SYSTEM_TRUST` | | `1` to add that CA to the system store with `sudo` (Debian/Ubuntu). `actions/runner` reads only that store. |
| `CI_STACK_LOCALHOST_DNS` | | `1` to make a `CI_STACK_HOST` ending in `.localhost` resolve to this VM's own address for every client. Linux only, uses `sudo`. |
| `GITHUB_EMULATOR_*` | | Any emulator setting passes through, for example `GITHUB_EMULATOR_RATE_LIMIT=1000000`. |

`CI_STACK_DNS_EXTRA`, `CI_STACK_RAW_HOST` and `CI_STACK_RAW_ADDR` serve more
names on this VM. The header of
[`scripts/ci-stack.sh`](../../scripts/ci-stack.sh) describes them.

The upstream runner dials the scheme's default port for some URLs, so serve
it on port 80, or on 443 with TLS. A port below 1024 needs
`sudo sysctl -w net.ipv4.ip_unprivileged_port_start=80` first. This is the
upstream runner over https, as the smoke workflow starts it:

```bash
sudo sysctl -w net.ipv4.ip_unprivileged_port_start=80
export CI_STACK_DIR=/tmp/ci-stack
CI_STACK_RUNNER_KIND=upstream CI_STACK_PORT=443 CI_STACK_TLS=1 \
  CI_STACK_HOST=ghemu.localhost CI_STACK_SYSTEM_TRUST=1 \
  scripts/ci-stack.sh start
EMU=https://ghemu.localhost:443 EMU_CA="$CI_STACK_DIR/tls/ca.pem" \
  scripts/ci-workflow-smoke.sh
```

### Serve port 443 from another port

On some runners another process holds a port-443 socket, and the emulator
exits at startup with `[Errno 98] error while attempting to bind on address
('0.0.0.0', 443): address already in use`. Set `CI_STACK_LISTEN_PORT` to have
the emulator bind another port, while clients still use port 443:

```bash
CI_STACK_TLS=1 CI_STACK_HOST=ghemu.localhost CI_STACK_PORT=443 \
  CI_STACK_LISTEN_PORT=8443 CI_STACK_BIND=0.0.0.0 CI_STACK_LOCALHOST_DNS=1 \
  scripts/ci-stack.sh start
```

Only the listening socket moves. The base URL, the certificate, the DNS
answers, the runners and the readiness check all stay on `CI_STACK_PORT`.
`start` adds iptables `nat` rules that send TCP to this VM's address, port
`CI_STACK_PORT`, to the same address on `CI_STACK_LISTEN_PORT`. With
`CI_STACK_RAW_ADDR` it adds the same rules for that address. The rules go in
`OUTPUT`, for processes on the VM, and in `PREROUTING`, for containers on a
bridge that reach the VM's address. `start` also adds an `OUTPUT` rule that
sends `127.0.0.1`, port `CI_STACK_PORT`, to `127.0.0.1` on
`CI_STACK_LISTEN_PORT`: curl and git resolve any `*.localhost` name to
`127.0.0.1` themselves, without DNS, so `https://ghemu.localhost/...` from
them goes to `127.0.0.1:443`. Loopback traffic does not pass `PREROUTING`. If
an identical `127.0.0.1` rule already exists, for example one the caller
added, `start` does not add it again and `stop` leaves it in place. `start`
checks readiness on the VM's address and port `CI_STACK_PORT`, so a start
that succeeds proves the rules work.

The pre-start port check and the bind-failure messages and retries name
`CI_STACK_LISTEN_PORT`, the port the emulator binds, not `CI_STACK_PORT`.

It needs `iptables`, passwordless `sudo` and a `CI_STACK_BIND` that covers the
VM's address and `127.0.0.1`, such as `0.0.0.0`. `start` records the rules in
`$CI_STACK_DIR/nat-rules`, and `stop` deletes exactly those, also after a
failed start. With `CI_STACK_LISTEN_PORT` unset or equal to `CI_STACK_PORT`,
`start` adds no rules.

## Seed GitHub Apps

[`scripts/ci-seed-mint-apps.py`](../../scripts/ci-seed-mint-apps.py) creates
the GitHub Apps that a token-minting service (for example fullsend's
standalone mint) needs on a running stack. It uses
only the Python standard library.

```text
ci-seed-mint-apps.py BASE_URL ADMIN_TOKEN ORG PEM_DIR [ROLE ...]
ci-seed-mint-apps.py token BASE_URL ADMIN_TOKEN ORG ROLE [SECONDS]
```

The first form creates the org if it is missing. For each role, it creates
one App with the slug `<app set>-<role>`, installs it on the org for all
repositories, and writes its private key to `PEM_DIR/<role>.pem`. The app set
comes from `APP_SET` (default `fullsend`). Without roles, it seeds `fullsend`,
`triage`, `coder`, `review`, `retro`, `prioritize`, `scribe` and `e2e`. On
stdout it prints the mint's `ROLE_APP_IDS` JSON, which leaves out `e2e`. It
reuses an existing App or installation.

The second form prints an installation token for one seeded App, for example
`e2e`. `SECONDS` is its lifetime and defaults to one day (86400).

```bash
TOKEN="$(cat "$CI_STACK_DIR/admin-token")"
scripts/ci-seed-mint-apps.py http://127.0.0.1:8000 "$TOKEN" my-org /tmp/pems
scripts/ci-seed-mint-apps.py token http://127.0.0.1:8000 "$TOKEN" my-org e2e
```

## Troubleshooting

| Error text | Cause | Fix |
|---|---|---|
| `a stack is already running in /tmp/ci-stack (emulator pid 995); run 'scripts/ci-stack.sh stop' first` | A stack started from this `CI_STACK_DIR` is still running. | Run `scripts/ci-stack.sh stop`, or use another `CI_STACK_DIR` and `CI_STACK_PORT`. |
| `http://127.0.0.1:8000 already answers; another server holds port 8000` | Another server holds the port, for example a stack from another `CI_STACK_DIR`. | Stop that server, or set another `CI_STACK_PORT`. |
| `port 443 is already in use, so the emulator cannot listen on 0.0.0.0:443; listeners on port 443:` | Another process listens on the listen port (`CI_STACK_LISTEN_PORT`, default `CI_STACK_PORT`) before `start`. It may not answer HTTP, or it may listen on another address of this machine, for example `10.254.0.1:443`, which still blocks `0.0.0.0:443`. The `ss -ltnp` lines that follow name it when `ss` can see it (another user's process needs passwordless `sudo`). | Stop that process, or set another `CI_STACK_LISTEN_PORT` (or `CI_STACK_PORT` if the two are equal). |
| `port 443 was taken while the emulator started (launch 1 of 3); listeners on port 443:` | uvicorn binds the listen port only after the app's startup, and another process took the port in those seconds. `start` waits, within `CI_STACK_START_TIMEOUT`, for the listen port to be free and launches the emulator again, up to 3 launches in all. | Nothing if the next launch is ready. If this recurs, the `ss` lines name the process that took the port. |
| `the emulator did not start: port 443 stayed in use after 3 launch(es) in 20.4s, so it could not listen on 0.0.0.0:443; listeners on port 443:` | Every launch failed to bind, or the port was still in use when `CI_STACK_START_TIMEOUT` ran out. The listeners and the log lines follow. | As above: stop the process the `ss` lines name, or set another `CI_STACK_LISTEN_PORT`. |
| `CI_STACK_LISTEN_PORT must be a port number from 1 to 65535, got 'abc'` | `CI_STACK_LISTEN_PORT` is not a port number. | Set a number from 1 to 65535 without leading zeros, or unset it. |
| `CI_STACK_LISTEN_PORT=8443 differs from CI_STACK_PORT=443 and needs passwordless sudo for iptables` (or `needs iptables, which is not installed`) | A differing listen port adds iptables rules with `sudo`. | Install `iptables` and allow passwordless `sudo`, or unset `CI_STACK_LISTEN_PORT`. |
| `CI_STACK_HOST must be a lower-case host name or IPv4 address, got 'Bad_Host'` | `CI_STACK_HOST` has upper-case letters, underscores, a scheme or a port. | Set a bare lower-case name or IPv4 address, for example `ghemu.localhost`. |
| `the emulator did not start: it exited after 2.4s; last lines of /tmp/ci-stack/emulator.log:` | The emulator process exited before it answered. The log lines follow. | Read the log lines. A missing module means `CI_STACK_PYTHON` lacks the locked dependencies (step 1). |
| `the emulator did not start: no answer after 120.3s (CI_STACK_START_TIMEOUT=120); last lines of /tmp/ci-stack/emulator.log:` | The emulator was still starting when `CI_STACK_START_TIMEOUT` ran out. The log lines follow. | Each `Startup:` line in the log gives the time of one startup phase (app import, database init, admin user seed, SSH server). If the log stops before `GitHub Emulator started`, the machine may be busy; raise `CI_STACK_START_TIMEOUT`. |
| `FAIL: run concluded ...` from `scripts/ci-workflow-smoke.sh` | The workflow run did not succeed. If it did not complete within 120s, the conclusion is `null`, and above this line the script prints `run <id> did not complete within 120s` followed by each job's status, its steps and the last 20 lines of its log (or why there is no log). | Read `$CI_STACK_DIR/runner-<n>.log` and the job lines the script printed above it. A job still `queued` usually means no runner took it. |
| `FAIL: no workflow_dispatch run appeared in ... within 120s` from `scripts/ci-workflow-smoke.sh` | The dispatch did not create a run. | Check the HTTP status the script printed after `== dispatch`, and the emulator log. |
