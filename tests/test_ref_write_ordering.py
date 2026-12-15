"""Ref writes outside the API are ordered with API writes, push processing
is replayed after a database lock, and a ref is put back after any failure
to record it.

The repository write lock covered only the API's ref writes. A git push's
post-push task and GraphQL ``updateRefs`` moved pull request heads without
it, so while an API write raised its push, a newer push could record its
head and the API write then wrote its older one over it. A database lock
while an API commit's push was processed dropped its workflows, webhooks
and ``synchronize`` activity. And only a lock that persisted put the ref
back: any other failure to record it left the ref moved and answered 500.
"""

import asyncio
import base64
import os
import subprocess

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from app.models.actions import WorkflowRun
from app.models.pull_request import PullRequest
from app.models.repository import Repository
from app.services.git_service import ref_sha
from tests.conftest import API, auth_headers
from tests.test_api_commit_lock_replay import _branch_row_sha, _open_pull_request
from tests.test_create_commit_on_branch import _repo
from tests.test_update_refs_graphql import WORKFLOW

ZERO = "0" * 40


def _commit_on(disk_path, parent, message):
    """A new commit on top of ``parent``, as a git client would push it."""
    identity = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@example.com"))
    }
    return subprocess.run(
        ["git", "commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", message],
        env={**os.environ, **identity, "GIT_DIR": disk_path}, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _update_ref(disk_path, ref, new, old):
    subprocess.run(["git", "update-ref", ref, new, old], env={**os.environ, "GIT_DIR": disk_path}, check=True)


async def _pull_head(db_session, branch="topic"):
    db_session.expire_all()
    return (await db_session.execute(select(PullRequest.head_sha).where(PullRequest.head_ref == branch))).scalar_one()


async def _repository(db_session, name):
    db_session.expire_all()
    return (await db_session.execute(select(Repository).where(Repository.name == name))).scalar_one()


def _pause_first_push(monkeypatch):
    """Pause the first push processing (an API write's, after its ref check) until released."""
    from app.services import workflow_service

    paused, release = asyncio.Event(), asyncio.Event()
    real = workflow_service.process_push_event

    async def paused_push(*args, **kwargs):
        if not paused.is_set():
            paused.set()
            await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(workflow_service, "process_push_event", paused_push)
    return paused, release


@pytest.mark.asyncio
async def test_a_git_push_waits_for_an_api_write_to_raise_its_push(
    client, test_token, test_user, db_session, db_engine, monkeypatch
):
    """An API write is raising its push when a newer git push lands: the git
    push's post-push work waits, and the branch record and the pull request
    head end at the newer commit."""
    import app.database as database
    from app.git import smart_http

    monkeypatch.setattr(database, "async_session", async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False))
    name, head = await _repo(client, test_token, "order-git-push")
    url, _first, _number = await _open_pull_request(client, test_token, name, head)
    repository = await _repository(db_session, name)
    repo_id, disk_path = repository.id, repository.disk_path
    paused, release = _pause_first_push(monkeypatch)

    body = {"message": "api", "content": base64.b64encode(b"api\n").decode(), "branch": "topic"}
    put = asyncio.create_task(client.put(f"{url}/contents/api.txt", json=body, headers=auth_headers(test_token)))
    await paused.wait()
    api_commit = await ref_sha(disk_path, "refs/heads/topic")

    # A newer git push: receive-pack moves the ref, then schedules its post-push work.
    newer = _commit_on(disk_path, api_commit, "git push")
    _update_ref(disk_path, "refs/heads/topic", newer, api_commit)
    push = asyncio.create_task(smart_http._post_receive_pack_tasks(repo_id, test_user.id))
    await asyncio.sleep(0.3)
    assert not push.done()  # waiting for the API write's lock

    release.set()
    resp = await put
    await push
    assert resp.status_code == 201, resp.text
    assert resp.json()["commit"]["sha"] == api_commit
    _, recorded = await _branch_row_sha(db_session, name, "topic")
    assert recorded == newer
    assert await _pull_head(db_session) == newer


@pytest.mark.asyncio
async def test_update_refs_waits_for_an_api_write_to_the_repository(client, test_token, db_session, monkeypatch):
    from tests.test_update_refs_graphql import _update

    name, head = await _repo(client, test_token, "order-update-refs")
    repository = await _repository(db_session, name)
    repo_node = base64.b64encode(f"Repository:{repository.id}".encode()).decode()
    paused, release = _pause_first_push(monkeypatch)

    body = {"message": "api", "content": base64.b64encode(b"api\n").decode()}
    put = asyncio.create_task(client.put(f"{API}/repos/testuser/{name}/contents/api.txt", json=body,
                                         headers=auth_headers(test_token)))
    await paused.wait()
    update = asyncio.create_task(_update(client, test_token, repo_node, ("refs/heads/other", ZERO, head, False)))
    await asyncio.sleep(0.3)
    assert not update.done()
    assert await ref_sha(repository.disk_path, "refs/heads/other") is None

    release.set()
    assert (await put).status_code == 201
    assert "errors" not in await update
    assert await ref_sha(repository.disk_path, "refs/heads/other") == head


@pytest.fixture
def locked_synchronize(monkeypatch):
    """Fail the first commit of a pull_request_target run with a database lock, ``state["fail"]`` times."""
    from app.services import workflow_service

    state = {"fail": 0}
    real_commit = AsyncSession.commit

    def is_target_run(obj):
        return isinstance(obj, WorkflowRun) and obj.event == "pull_request_target"

    def flushed(session, _context):
        if any(is_target_run(obj) for obj in session.new):
            session.info["target_run"] = True

    def ended(session, *_):
        session.info.pop("target_run", None)

    event.listen(Session, "after_flush", flushed)
    event.listen(Session, "after_commit", ended)
    event.listen(Session, "after_soft_rollback", ended)

    async def commit(self):
        pending = any(is_target_run(obj) for obj in self.new) or self.sync_session.info.get("target_run")
        if pending and state["fail"] > 0:
            state["fail"] -= 1
            raise OperationalError("INSERT", {}, Exception("database is locked"))
        return await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", commit)
    monkeypatch.setattr("app.services.api_push.settings.SQLITE_WRITE_RETRY_DELAY_MS", 0)
    webhooks = []
    real_schedule = workflow_service.schedule_webhooks

    async def schedule(db, repo_id, org_id, name, payload):
        webhooks.append(name)
        return await real_schedule(db, repo_id, org_id, name, payload)

    monkeypatch.setattr(workflow_service, "schedule_webhooks", schedule)
    state["webhooks"] = webhooks
    yield state
    event.remove(Session, "after_flush", flushed)
    event.remove(Session, "after_commit", ended)
    event.remove(Session, "after_soft_rollback", ended)


@pytest.mark.asyncio
async def test_push_activity_is_replayed_after_a_transient_lock(client, test_token, db_session, locked_synchronize):
    """The push's runs commit, then its pull request's synchronize meets a
    lock: the replay delivers the synchronize and sends and creates nothing
    twice."""
    name, head = await _repo(client, test_token, "replay-push")
    h = auth_headers(test_token)
    workflow = {"message": "wf", "content": base64.b64encode(WORKFLOW.encode()).decode()}
    assert (await client.put(f"{API}/repos/testuser/{name}/contents/.github/workflows/sync.yml",
                             json=workflow, headers=h)).status_code == 201
    main = (await client.get(f"{API}/repos/testuser/{name}/branches/main")).json()["commit"]["sha"]
    url, _first, _number = await _open_pull_request(client, test_token, name, main)
    sha = (await client.get(f"{url}/contents/t.txt?ref=topic", headers=h)).json()["sha"]

    locked_synchronize["webhooks"].clear()
    locked_synchronize["fail"] = 1
    body = {"message": "u", "content": base64.b64encode(b"u\n").decode(), "branch": "topic", "sha": sha}
    resp = await client.put(f"{url}/contents/t.txt", json=body, headers=h)
    assert resp.status_code == 200, resp.text
    assert locked_synchronize["fail"] == 0  # the lock was met
    moved = resp.json()["commit"]["sha"]

    runs = (await db_session.execute(select(WorkflowRun).where(WorkflowRun.head_sha.in_([moved, main])))).scalars().all()
    pushes = [run for run in runs if run.event == "push" and run.head_sha == moved]
    synchronizes = [run for run in runs if run.event == "pull_request_target"]
    assert len(pushes) == 1
    assert len(synchronizes) == 1
    assert await _pull_head(db_session) == moved
    assert locked_synchronize["webhooks"].count("push") == 1
    assert locked_synchronize["webhooks"].count("pull_request_target") == 1


@pytest.mark.asyncio
async def test_a_lock_met_scheduling_webhooks_is_replayed(client, test_token, db_session, monkeypatch):
    """The webhook query autoflushes the pull request's new head and meets a
    lock: the session is left failed, so the error must reach the replay
    (swallowed, the next query raises PendingRollbackError and the
    synchronize activity is dropped)."""
    from sqlalchemy.engine import Engine

    from app.services import workflow_service

    name, head = await _repo(client, test_token, "replay-webhook-lock")
    h = auth_headers(test_token)
    main = (await client.get(f"{API}/repos/testuser/{name}/branches/main")).json()["commit"]["sha"]
    url, _first, _number = await _open_pull_request(client, test_token, name, main)
    sha = (await client.get(f"{url}/contents/t.txt?ref=topic", headers=h)).json()["sha"]

    state = {"fail": 1}

    def lock_on_head_update(conn, cursor, statement, *_):
        if state["fail"] > 0 and statement.lstrip().upper().startswith("UPDATE PULL_REQUESTS"):
            state["fail"] -= 1
            raise OperationalError("UPDATE", {}, Exception("database is locked"))

    delivered = []
    real_schedule = workflow_service.schedule_webhooks

    async def schedule(db, repo_id, org_id, event_name, payload):
        await real_schedule(db, repo_id, org_id, event_name, payload)
        delivered.append(event_name)

    monkeypatch.setattr(workflow_service, "schedule_webhooks", schedule)
    monkeypatch.setattr("app.services.api_push.settings.SQLITE_WRITE_RETRY_DELAY_MS", 0)
    event.listen(Engine, "before_cursor_execute", lock_on_head_update)
    try:
        body = {"message": "u", "content": base64.b64encode(b"u\n").decode(), "branch": "topic", "sha": sha}
        resp = await client.put(f"{url}/contents/t.txt", json=body, headers=h)
    finally:
        event.remove(Engine, "before_cursor_execute", lock_on_head_update)
    assert resp.status_code == 200, resp.text
    assert state["fail"] == 0  # the lock was met
    assert await _pull_head(db_session) == resp.json()["commit"]["sha"]
    assert delivered.count("push") == 1
    assert delivered.count("pull_request_target") == 1


@pytest.mark.asyncio
async def test_a_failure_other_than_a_lock_moves_the_branch_back(client, test_token, db_session, monkeypatch):
    """The record fails before it commits (here the repository is gone from
    the database): the branch goes back, and the error is raised."""
    from app.services import branch_service

    name, head = await _repo(client, test_token, "move-back-other")
    repository = await _repository(db_session, name)
    disk_path = repository.disk_path
    after = _commit_on(disk_path, head, "api")
    _update_ref(disk_path, "refs/heads/main", after, head)

    async def failing_record(*_args, **_kwargs):
        raise RuntimeError("repository deleted meanwhile")

    monkeypatch.setattr(branch_service, "record_branch", failing_record)
    with pytest.raises(RuntimeError):
        await branch_service.record_moved_branch(db_session, repository, "main", head, after)
    assert await ref_sha(disk_path, "refs/heads/main") == head
    _, recorded = await _branch_row_sha(db_session, name, "main")
    assert recorded == head


@pytest.mark.asyncio
async def test_a_failure_other_than_a_lock_removes_a_created_ref(client, test_token, db_session):
    from app.services.branch_service import replay_ref_record

    name, head = await _repo(client, test_token, "move-back-created")
    repository = await _repository(db_session, name)
    disk_path = repository.disk_path
    _update_ref(disk_path, "refs/heads/created", head, "")

    async def failing_stage():
        raise RuntimeError("database error")

    with pytest.raises(RuntimeError):
        await replay_ref_record(db_session, repository.id, disk_path, "refs/heads/created", None, head, failing_stage)
    assert await ref_sha(disk_path, "refs/heads/created") is None


@pytest.mark.asyncio
async def test_a_failure_after_the_commit_leaves_the_branch(client, test_token, db_session, monkeypatch):
    """The record is committed and something fails afterwards: the branch
    stays where the record says it is."""
    from app.services import branch_service

    name, head = await _repo(client, test_token, "keep-after-commit")
    repository = await _repository(db_session, name)
    disk_path = repository.disk_path
    after = _commit_on(disk_path, head, "api")
    _update_ref(disk_path, "refs/heads/main", after, head)
    real = branch_service.commit_if_ref_unmoved

    async def fails_after_commit(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError("after the commit")

    monkeypatch.setattr(branch_service, "commit_if_ref_unmoved", fails_after_commit)
    with pytest.raises(RuntimeError):
        await branch_service.record_moved_branch(db_session, repository, "main", head, after)
    assert await ref_sha(disk_path, "refs/heads/main") == after
    _, recorded = await _branch_row_sha(db_session, name, "main")
    assert recorded == after


@pytest.mark.asyncio
async def test_moving_back_a_ref_of_a_repository_gone_from_disk_does_not_raise(tmp_path):
    from app.services.git_service import move_ref_back

    assert await move_ref_back(str(tmp_path / "gone.git"), "refs/heads/main", None, "a" * 40) is False


@pytest.mark.asyncio
async def test_aliased_update_refs_on_two_repositories_do_not_deadlock(client, test_token, monkeypatch):
    """Two requests update the same two repositories in opposite orders: each
    field's lock is released before the next field, so neither request holds
    one repository's lock while waiting for the other's."""
    from tests.test_update_refs_graphql import _head
    from tests.test_update_refs_graphql import _repo as _graphql_repo

    node_a, head_a = await _graphql_repo(client, test_token, "order-deadlock-a")
    node_b, head_b = await _graphql_repo(client, test_token, "order-deadlock-b")
    paused, release = _pause_first_push(monkeypatch)

    def request(first, second, ref):
        def field(alias, node, head):
            return (
                f'{alias}: updateRefs(input: {{repositoryId: "{node}", refUpdates: '
                f'[{{name: "{ref}", beforeOid: "{ZERO}", afterOid: "{head}", force: false}}]}}) '
                "{ clientMutationId }"
            )

        query = "mutation { " + field("first", *first) + " " + field("second", *second) + " }"
        return client.post("/api/graphql", json={"query": query}, headers=auth_headers(test_token))

    # Request one pauses inside its first field, holding repository a's lock.
    one = asyncio.create_task(request((node_a, head_a), (node_b, head_b), "refs/heads/one"))
    await paused.wait()
    # Request two's first field takes repository b's lock, then it waits for a's.
    two = asyncio.create_task(request((node_b, head_b), (node_a, head_a), "refs/heads/two"))
    await asyncio.sleep(0.3)
    release.set()

    responses = await asyncio.wait_for(asyncio.gather(one, two), timeout=15)
    for response in responses:
        assert response.status_code == 200, response.text
        assert "errors" not in response.json(), response.text
    assert await _head(client, test_token, "order-deadlock-a", "one") == head_a
    assert await _head(client, test_token, "order-deadlock-b", "two") == head_b


@pytest.mark.asyncio
async def test_mixed_create_commit_and_update_refs_on_two_repositories_do_not_deadlock(
    client, test_token, monkeypatch
):
    """Two requests each commit to one repository with createCommitOnBranch,
    then update the other's refs with updateRefs, in opposite orders: the
    commit's lock is released when its field is done, as updateRefs' is, so
    neither request holds one repository's lock while waiting for the
    other's."""
    from app.services import branch_service
    from tests.test_create_commit_on_branch import _input
    from tests.test_update_refs_graphql import _head
    from tests.test_update_refs_graphql import _repo as _graphql_repo

    node_a, head_a = await _graphql_repo(client, test_token, "mixed-deadlock-a")
    node_b, head_b = await _graphql_repo(client, test_token, "mixed-deadlock-b")

    # Pause the first commit's branch record (inside its field) until released.
    # Request two's own commit record sets ``two_recorded``.
    paused, release, two_recorded = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real = branch_service.record_moved_branch

    async def paused_record(*args, **kwargs):
        if not paused.is_set():
            paused.set()
            await release.wait()
        else:
            two_recorded.set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(branch_service, "record_moved_branch", paused_record)

    def request(commit_to, commit_head, path, refs_of, refs_head, ref):
        query = (
            "mutation($c: CreateCommitOnBranchInput!) { "
            "commit: createCommitOnBranch(input: $c) { commit { oid } } "
            f'refs: updateRefs(input: {{repositoryId: "{refs_of}", refUpdates: '
            f'[{{name: "{ref}", beforeOid: "{ZERO}", afterOid: "{refs_head}", force: false}}]}}) '
            "{ clientMutationId } }"
        )
        variables = {"c": _input(commit_to, commit_head, additions=[(path, b"x\n")])["input"]}
        return client.post("/api/graphql", json={"query": query, "variables": variables},
                           headers=auth_headers(test_token))

    # Request one pauses inside its commit to repository a, holding a's lock.
    one = asyncio.create_task(request("mixed-deadlock-a", head_a, "one.txt", node_b, head_b, "refs/heads/one"))
    two = None
    try:
        # A broken interception fails here instead of hanging the suite.
        await asyncio.wait_for(paused.wait(), timeout=15)
        # Request two commits to repository b, then its updateRefs waits for a's lock.
        two = asyncio.create_task(request("mixed-deadlock-b", head_b, "two.txt", node_a, head_a, "refs/heads/two"))
        await asyncio.wait_for(two_recorded.wait(), timeout=15)
        await asyncio.sleep(0.3)
        # Request one still holds a's lock, so request two is blocked: not
        # done, and its updateRefs write to repository a is not yet visible.
        assert not two.done()
        assert await _head(client, test_token, "mixed-deadlock-a", "two") is None
    except BaseException:
        for task in (one, two):
            if task is not None:
                task.cancel()
        raise
    finally:
        release.set()

    responses = await asyncio.wait_for(asyncio.gather(one, two), timeout=15)
    oids = []
    for response in responses:
        assert response.status_code == 200, response.text
        assert "errors" not in response.json(), response.text
        oids.append(response.json()["data"]["commit"]["commit"]["oid"])
    assert await _head(client, test_token, "mixed-deadlock-a", "main") == oids[0]
    assert await _head(client, test_token, "mixed-deadlock-b", "main") == oids[1]
    assert await _head(client, test_token, "mixed-deadlock-b", "one") == head_b
    assert await _head(client, test_token, "mixed-deadlock-a", "two") == head_a
