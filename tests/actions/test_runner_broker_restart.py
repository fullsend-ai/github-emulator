"""A broker restart does not lose the cancellation of a job a runner runs.

The broker keeps which job each runner holds, and which messages it
acknowledged, in process memory (see docs/guides/runner-broker-protocol.md).
A restart forgets them while the runners keep running their jobs. Two
cancellations were then never sent:

- a runner handed a job before the restart, which had not yet polled as
  Busy, was marked idle by its next Online poll once the job was
  cancelled, as a cancelled job is no longer in progress;
- a job deleted with its repository left nothing in the database to send a
  cancellation for.

Each test resets the broker state, as a restart does, between the hand-out
and the cancellation.
"""

import json

import pytest
from sqlalchemy import delete, select, update

from app.api import actions_distributed_task as dt
from app.models.actions import Runner, WorkflowJob
from tests.actions.test_runner_broker_races import _ack, _cancel, _runner, _take_job
from tests.actions.test_runner_lost_handout import _poll, _workflow


@pytest.fixture(autouse=True)
def _fast_broker(monkeypatch):
    monkeypatch.setattr(dt, "_POLL_SECONDS", 0.5)
    monkeypatch.setattr(dt, "_POLL_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(dt, "_ACK_WINDOW", dt.timedelta(seconds=0.2))
    dt._reset_broker_state()
    yield
    dt._reset_broker_state()


async def _runner_busy(db_session, runner_id) -> bool:
    db_session.expire_all()
    return (await db_session.execute(select(Runner).where(Runner.id == runner_id))).scalar_one().busy


def _restart():
    # What a restart of the emulator process does to the broker.
    dt._reset_broker_state()


@pytest.mark.asyncio
async def test_after_a_restart_an_online_poll_keeps_the_cancellation_of_a_handed_out_job(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    _restart()
    await _cancel(db_session, job_id)

    # The runner has not polled as Busy yet; it names the job it received.
    resp = await _poll(client, headers, session_id, job_id, "Online")
    assert resp.status_code == 200
    assert resp.json()["messageType"] == "JobCancellation"
    assert resp.json()["messageId"] == dt._CANCELLATION_MESSAGE_BASE + job_id
    assert json.loads(resp.json()["body"])["jobId"] == dt._workflow_guid("job", job_id)
    assert await _runner_busy(db_session, runner_id)

    # Once the runner acknowledges it, its next Online poll frees it.
    assert (await _ack(client, headers, session_id, resp.json()["messageId"])).status_code == 200
    assert (await _poll(client, headers, session_id, resp.json()["messageId"], "Online")).status_code == 204
    assert not await _runner_busy(db_session, runner_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["Online", "Busy"])
async def test_after_a_restart_the_cancellation_of_a_job_deleted_with_its_repository_is_sent(
    client, db_session, test_user, test_token, status
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    _restart()
    # What deleting the repository does to its jobs while the runner runs one.
    await db_session.execute(delete(WorkflowJob).where(WorkflowJob.id == job_id))
    await db_session.commit()

    resp = await _poll(client, headers, session_id, job_id, status)
    assert resp.status_code == 200
    assert resp.json()["messageType"] == "JobCancellation"
    assert json.loads(resp.json()["body"])["jobId"] == dt._workflow_guid("job", job_id)
    assert await _runner_busy(db_session, runner_id)

    # Acknowledged, the runner's next Online poll frees it.
    assert (await _ack(client, headers, session_id, resp.json()["messageId"])).status_code == 200
    assert (await _poll(client, headers, session_id, resp.json()["messageId"], "Online")).status_code == 204
    assert not await _runner_busy(db_session, runner_id)


@pytest.mark.asyncio
async def test_after_a_restart_a_runner_still_running_its_job_stays_busy(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    _restart()

    assert (await _poll(client, headers, session_id, job_id, "Online")).status_code == 204
    assert await _runner_busy(db_session, runner_id)
    assert dt._holding[runner_id] == (job_id, dt._workflow_guid("job", job_id))
    db_session.expire_all()
    job = (await db_session.execute(select(WorkflowJob).where(WorkflowJob.id == job_id))).scalar_one()
    assert (job.status, job.runner_id) == ("in_progress", runner_id)


@pytest.mark.asyncio
async def test_after_a_restart_an_idle_runner_naming_a_deleted_job_holds_nothing(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    # The runner reports the job's end, then the repository is deleted.
    assert (await client.delete(
        f"/_apis/distributedtask/pools/1/jobrequests/{job_id}",
        params={"result": "Succeeded"}, headers=headers,
    )).status_code == 204
    await db_session.execute(delete(WorkflowJob).where(WorkflowJob.id == job_id))
    await db_session.commit()
    _restart()

    assert (await _poll(client, headers, session_id, job_id, "Online")).status_code == 204
    assert runner_id not in dt._holding
    assert not await _runner_busy(db_session, runner_id)


@pytest.mark.asyncio
async def test_after_a_restart_a_deleted_job_is_not_masked_by_an_older_cancelled_one(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=2)
    runner_id, headers, session_id = await _runner(client, test_token)
    # A shared runner finishes a cancelled job, then is handed another one.
    older = await _take_job(client, headers, session_id)
    await _cancel(db_session, older)
    cancelled = await _poll(client, headers, session_id, older, "Online")
    assert cancelled.json()["messageType"] == "JobCancellation"
    assert (await _ack(client, headers, session_id, cancelled.json()["messageId"])).status_code == 200
    handed = await _poll(client, headers, session_id, cancelled.json()["messageId"], "Online")
    assert handed.json()["messageType"] == "PipelineAgentJobRequest"
    newer = int(json.loads(handed.json()["body"])["requestId"])
    assert (await _ack(client, headers, session_id, newer)).status_code == 200
    assert newer != older
    _restart()
    # Its repository is deleted; the older job keeps its runner and conclusion.
    await db_session.execute(delete(WorkflowJob).where(WorkflowJob.id == newer))
    await db_session.commit()

    for status in ("Online", "Busy"):
        resp = await _poll(client, headers, session_id, newer, status)
        assert resp.status_code == 200
        assert resp.json()["messageType"] == "JobCancellation"
        assert json.loads(resp.json()["body"])["jobId"] == dt._workflow_guid("job", newer)
    assert dt._holding[runner_id] == (newer, dt._workflow_guid("job", newer))


@pytest.mark.asyncio
async def test_after_a_restart_a_deleted_job_older_than_the_cancelled_one_does_not_replace_it(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=2)
    runner_id, headers, session_id = await _runner(client, test_token)
    older = await _take_job(client, headers, session_id)
    await _cancel(db_session, older)
    cancelled = await _poll(client, headers, session_id, older, "Online")
    assert (await _ack(client, headers, session_id, cancelled.json()["messageId"])).status_code == 200
    handed = await _poll(client, headers, session_id, cancelled.json()["messageId"], "Online")
    newer = int(json.loads(handed.json()["body"])["requestId"])
    assert (await _ack(client, headers, session_id, newer)).status_code == 200
    _restart()
    # The older job is gone and the job the runner holds is cancelled: the
    # database names the newer job, and the stale message names a lower id.
    await db_session.execute(delete(WorkflowJob).where(WorkflowJob.id == older))
    await db_session.commit()
    await _cancel(db_session, newer)

    resp = await _poll(client, headers, session_id, older, "Busy")
    assert resp.status_code == 200
    assert resp.json()["messageType"] == "JobCancellation"
    assert json.loads(resp.json()["body"])["jobId"] == dt._workflow_guid("job", newer)
    assert dt._holding[runner_id] == (newer, dt._workflow_guid("job", newer))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["Online", "Busy"])
async def test_after_a_restart_the_held_job_is_not_taken_for_a_cancelled_one_with_a_higher_id(
    client, db_session, test_user, test_token, status
):
    run = await _workflow(client, db_session, test_user, test_token, jobs=2)
    low, high = sorted((await db_session.execute(
        select(WorkflowJob.id).where(WorkflowJob.run_id == run.id)
    )).scalars().all())
    runner_id, headers, session_id = await _runner(client, test_token)
    # An org runner takes the job created last first (the other waits), has it
    # cancelled, and is then handed the job created first: hand-out order is
    # not creation order.
    await db_session.execute(update(WorkflowJob).where(WorkflowJob.id == low).values(status="waiting"))
    await db_session.commit()
    assert await _take_job(client, headers, session_id) == high
    await _cancel(db_session, high)
    cancelled = await _poll(client, headers, session_id, high, "Online")
    assert cancelled.json()["messageType"] == "JobCancellation"
    assert (await _ack(client, headers, session_id, cancelled.json()["messageId"])).status_code == 200
    await db_session.execute(update(WorkflowJob).where(WorkflowJob.id == low).values(status="queued"))
    await db_session.commit()
    handed = await _poll(client, headers, session_id, cancelled.json()["messageId"], "Online")
    assert int(json.loads(handed.json()["body"])["requestId"]) == low
    assert (await _ack(client, headers, session_id, low)).status_code == 200
    _restart()
    # The job it holds is deleted with its repository; the finished, cancelled
    # job with the higher id keeps the runner and its conclusion.
    await db_session.execute(delete(WorkflowJob).where(WorkflowJob.id == low))
    await db_session.commit()

    resp = await _poll(client, headers, session_id, low, status)
    assert resp.status_code == 200
    assert resp.json()["messageType"] == "JobCancellation"
    assert resp.json()["messageId"] == dt._CANCELLATION_MESSAGE_BASE + low
    assert json.loads(resp.json()["body"])["jobId"] == dt._workflow_guid("job", low)
    assert dt._holding[runner_id] == (low, dt._workflow_guid("job", low))


@pytest.mark.asyncio
async def test_after_a_restart_a_runner_with_no_recorded_job_holds_its_newest_cancelled_one(
    client, db_session, test_user, test_token
):
    await _workflow(client, db_session, test_user, test_token, jobs=1)
    runner_id, headers, session_id = await _runner(client, test_token)
    job_id = await _take_job(client, headers, session_id)
    # A runner claimed before held_job_id existed.
    await db_session.execute(update(Runner).where(Runner.id == runner_id).values(held_job_id=None))
    await db_session.commit()
    _restart()
    await _cancel(db_session, job_id)

    resp = await _poll(client, headers, session_id, job_id, "Online")
    assert resp.status_code == 200
    assert resp.json()["messageType"] == "JobCancellation"
    assert dt._holding[runner_id] == (job_id, dt._workflow_guid("job", job_id))
