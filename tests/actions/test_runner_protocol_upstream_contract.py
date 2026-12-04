"""Broker messages parse as the pinned upstream runner's data contracts.

The broker sends the runner a JobCancellation message, ids it in a range of
its own, and answers a report of a job the runner no longer holds with a
wrapped TaskAgentJobNotFoundException (docs/guides/runner-broker-protocol.md).
These tests parse what the broker sends against the contracts the upstream
runner deserializes into, recorded from its sources at the version CI runs
(tests/fixtures/upstream_runner_contracts.json), the way Newtonsoft reads
them: member names match case-insensitively and unknown keys are ignored.
"""

import base64
import json
import re
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import update

from app.api import actions_distributed_task as dt
from app.models.actions import WorkflowJob
from tests.actions.test_runner_broker_races import _ack, _cancel, _runner, _take_job
from tests.actions.test_runner_lost_handout import _poll, _workflow

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = json.loads((ROOT / "tests/fixtures/upstream_runner_contracts.json").read_text())
CONTRACTS = UPSTREAM["contracts"]

_INT_RANGES = {"Int32": 2**31, "Int64": 2**63}
# Guid's D, N, B and P formats.
_GUID = re.compile(
    r"^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|\{[0-9a-fA-F-]{36}\}|\([0-9a-fA-F-]{36}\))$"
)
# TimeSpan.Parse, invariant culture: [-][d.]hh:mm[:ss[.fffffff]] or [-]d.
_TIMESPAN = re.compile(r"^\s*(-)?(?:(\d+)\.)?(\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.(\d{1,7}))?)?\s*$")


@pytest.fixture(autouse=True)
def _fast_broker(monkeypatch):
    monkeypatch.setattr(dt, "_POLL_SECONDS", 0.5)
    monkeypatch.setattr(dt, "_POLL_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(dt, "_ACK_WINDOW", dt.timedelta(seconds=0.2))
    dt._reset_broker_state()
    yield
    dt._reset_broker_state()


def _convert(clr_type: str, value):
    if clr_type in _INT_RANGES:
        assert isinstance(value, int) and not isinstance(value, bool), f"{value!r} is not an {clr_type}"
        bound = _INT_RANGES[clr_type]
        assert -bound <= value < bound, f"{value} overflows {clr_type}"
        return value
    if clr_type == "String":
        assert value is None or isinstance(value, str), f"{value!r} is not a String"
        return value
    if clr_type == "Guid":
        assert isinstance(value, str) and _GUID.match(value), f"{value!r} is not a Guid"
        return uuid.UUID(value.strip("{}()"))
    if clr_type == "TimeSpan":
        match = _TIMESPAN.match(value) if isinstance(value, str) else None
        assert match, f"{value!r} is not a TimeSpan"
        sign, days, hours, minutes, seconds, fraction = match.groups()
        assert int(hours) < 24 and int(minutes) < 60 and int(seconds or 0) < 60, f"{value!r} is out of range"
        span = timedelta(
            days=int(days or 0), hours=int(hours), minutes=int(minutes), seconds=int(seconds or 0),
            microseconds=int((fraction or "0").ljust(7, "0")) // 10,
        )
        return -span if sign else span
    if clr_type == "Byte[]":
        assert value is None or isinstance(value, str), f"{value!r} is not a Byte[]"
        return None if value is None else base64.b64decode(value, validate=True)
    return value  # Object


def _parse(contract: str, payload: dict, required: tuple[str, ...] = ()) -> dict:
    """``payload`` read into ``contract``'s members, as the runner reads it."""
    members = CONTRACTS[contract]["members"]
    parsed = {}
    for key, value in payload.items():
        member = next((name for name in members if name.lower() == key.lower()), None)
        if member is None:
            continue
        converted = _convert(members[member], value)
        # Keys differing only in case set the same member; they must agree.
        assert parsed.get(member, converted) == converted, f"{contract}.{member} has conflicting values"
        parsed[member] = converted
    missing = [name for name in required if parsed.get(name) is None]
    assert not missing, f"{contract} is missing {missing}"
    return parsed


def test_the_contracts_are_those_of_the_runner_version_ci_runs():
    ci_stack = (ROOT / "scripts/ci-stack.sh").read_text()
    pinned = re.search(r"CI_STACK_UPSTREAM_RUNNER_VERSION:-([0-9.]+)", ci_stack).group(1)
    action = yaml.safe_load((ROOT / ".github/actions/emulator/action.yml").read_text())
    assert UPSTREAM["runner_version"] == pinned == str(action["inputs"]["runner-version"]["default"])
    assert UPSTREAM["source"].endswith(f"/tree/v{pinned}")


@pytest.mark.asyncio
async def test_a_job_message_parses_as_a_task_agent_message(client, db_session, test_user, test_token):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    _runner_id, headers, session_id = await _runner(client, test_token)

    message = _parse("TaskAgentMessage", (await _poll(client, headers, session_id, 0)).json(),
                     ("MessageId", "MessageType", "Body"))
    assert message["MessageType"] == "PipelineAgentJobRequest"
    # The job message's id is the job id, below the cancellation id range.
    assert message["MessageId"] == int(json.loads(message["Body"])["requestId"])
    assert message["MessageId"] < dt._CANCELLATION_MESSAGE_BASE


@pytest.mark.asyncio
async def test_a_cancellation_parses_as_the_upstream_job_cancel_message(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    _runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    await _cancel(db_session, job_id)

    message = _parse("TaskAgentMessage", (await _poll(client, headers, session_id, job_id, "Busy")).json(),
                     ("MessageId", "MessageType", "Body"))
    # The runner compares the type ignoring case.
    assert message["MessageType"].lower() == CONTRACTS["JobCancelMessage"]["message_type"].lower()
    assert message["MessageId"] == (1 << 40) + job_id

    cancel = _parse("JobCancelMessage", json.loads(message["Body"]), ("JobId", "Timeout"))
    assert cancel["JobId"] == uuid.UUID(dt._workflow_guid("job", job_id))
    assert cancel["Timeout"] == timedelta(minutes=5)

    # DeleteMessageAsync sends the id back as a long; once deleted it is not sent again.
    _convert(UPSTREAM["delete_message"]["message_id"], message["MessageId"])
    assert (await _ack(client, headers, session_id, message["MessageId"])).status_code == 200
    assert (await _poll(client, headers, session_id, message["MessageId"], "Busy")).status_code == 204


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
async def test_a_report_of_a_job_the_runner_no_longer_holds_unwraps_to_job_not_found(
    client, db_session, test_user, test_token, method
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    _runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    # The job went back to the queue meanwhile.
    await db_session.execute(
        update(WorkflowJob).where(WorkflowJob.id == job_id).values(status="queued", runner_id=None)
    )
    await db_session.commit()

    url = f"/_apis/distributedtask/pools/1/jobrequests/{job_id}"
    if method == "PATCH":
        resp = await client.patch(url, json={"result": "succeeded"}, headers=headers)
    else:
        resp = await client.delete(url, params={"result": "Succeeded"}, headers=headers)

    assert resp.status_code == 404
    wrapped = _parse("WrappedException", resp.json(), ("TypeKey", "TypeName", "Message"))
    expected = UPSTREAM["exceptions"]["TaskAgentJobNotFoundException"]
    # Unwrap picks the exception class by TypeKey; anything else is retried.
    assert wrapped["TypeKey"] == expected["type_key"]
    assert wrapped["TypeName"].split(",")[0] == expected["type_name"]
