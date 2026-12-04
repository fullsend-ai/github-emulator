"""A commit made through the API is a push.

GitHub treats a commit written through the contents API like any other push
to the branch: it raises ``push`` activity, moves the head of every open pull
request from that branch (raising ``synchronize``, in the base repository
too when the branch heads a fork's pull request) and re-evaluates auto-merge.
The git transport and GraphQL's ``updateRefs`` already did this; the contents
API did not, so a commit pushed that way left its pull request stale and
started no workflow.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database_retry import is_sqlite_database_locked
from app.middleware.error_handler import RetryableDatabaseError
from app.models.issue import Issue
from app.models.pull_request import PullRequest
from app.models.repository import Repository
from app.models.user import User
from app.services.branch_service import commit_if_ref_unmoved
from app.services.cross_repo_pulls import same_repository_head
from app.services.git_service import full_ref, ref_sha

logger = logging.getLogger("github_emulator.api_push")


async def after_api_commit(
    db: AsyncSession,
    repository: Repository,
    user: User,
    branch: str,
    before: str | None,
    after: str,
) -> None:
    """Process a branch moved from ``before`` to ``after`` by an API commit."""
    from app.services.merge_readiness_service import reevaluate_auto_merges
    from app.services.workflow_service import process_push_event, replayable_push

    repository_id, user_id = repository.id, user.id

    async def load_repository() -> Repository:
        # The route resolved the repository without its relationships
        # (raiseload); push processing reads its owner and organization, so
        # load it afresh.
        return (await db.execute(
            select(Repository).where(Repository.id == repository_id).execution_options(populate_existing=True)
        )).scalar_one()

    repository = await load_repository()
    # Read now: a rollback below expires the loaded objects.
    disk_path, full_name = repository.disk_path, repository.full_name

    # This commit is a push whatever happened since, so its push activity is
    # raised for its own before..after range. Once another writer has moved
    # the branch past ``after``, that writer's push moves the pull request
    # heads, and this older commit must not move them back.
    current = await ref_sha(disk_path, full_ref(branch)) == after
    if not current:
        logger.info("%s:%s moved past %s before its push was processed", full_name, branch, after)
    # A database lock while the push is processed rolls it back; it is
    # replayed, skipping what an earlier attempt already sent or committed,
    # so the request does not succeed with its push activity dropped.
    attempts = max(1, settings.SQLITE_WRITE_RETRY_ATTEMPTS)
    delay = max(0, settings.SQLITE_WRITE_RETRY_DELAY_MS) / 1000
    with replayable_push():
        for attempt in range(1, attempts + 1):
            try:
                await process_push_event(
                    db, repository, user,
                    before_sha=before, ref_name=branch, after_sha=after,
                    created=before is None, deleted=False, update_heads=current,
                )
                break
            except Exception as exc:
                # The commit is made; a dispatch failure must not leave the
                # pull request heads below unrecorded (as after a git push).
                await db.rollback()
                if not (is_sqlite_database_locked(exc) or isinstance(exc, RetryableDatabaseError)):
                    logger.exception("push activity for %s:%s failed", full_name, branch)
                    break
                if attempt >= attempts:
                    logger.warning(
                        "push activity for %s:%s dropped after %d attempts: database busy",
                        full_name, branch, attempt,
                    )
                    break
                logger.info("push activity for %s:%s met a database lock; replaying", full_name, branch)
                if delay:
                    await asyncio.sleep(delay)
                repository = await load_repository()
                await db.refresh(user)
    if not current:
        return

    async def stage_heads() -> None:
        heads = (await db.execute(
            select(PullRequest).join(Issue, PullRequest.issue_id == Issue.id).where(
                PullRequest.repo_id == repository_id,
                PullRequest.head_ref == branch,
                same_repository_head(repository_id),
                Issue.state == "open",
            )
        )).scalars().all()
        for pull_request in heads:
            pull_request.head_sha = after
            pull_request.last_push_by_id = user_id

    # The contents write is already committed, so a lock that persists here
    # must not turn it into a 503. The heads stay where they were and the
    # next push to the branch moves them; that is logged.
    try:
        await commit_if_ref_unmoved(
            db, repository_id=repository_id, disk_path=disk_path, ref=branch, after=after,
            stage=stage_heads, label=f"pull request heads for {branch}",
        )
    except RetryableDatabaseError:
        logger.warning("pull request heads for %s:%s left at their previous commit: database busy", full_name, branch)
    try:
        await reevaluate_auto_merges(db, repository_id)
    except Exception:
        logger.exception("auto-merge re-evaluation for %s failed", repository_id)
