"""One write to a repository's refs at a time.

An API write moves a git ref and then records it, the pull request heads it
moves and the push it raises in the database. Two such writes to one
repository that interleave can leave the database pointing at the older
commit: a later writer's ref move lands between an earlier writer's move and
its record, or an earlier writer puts the ref back after the later one
skipped recording it. So a route takes its repository's lock before it reads
the ref it will move, and holds it until the response is sent:
``RequestContextMiddleware`` releases it. The emulator serves from one
process, so an in-process lock covers every writer.

A git push moves its refs in ``git-receive-pack``, outside the lock, and
records them afterwards in a background task. That task holds the lock with
``repository_write_lock`` while it records the branches, moves the pull
request heads and raises the push, so an API write's push processing and a
git push's cannot interleave and record an older head over a newer one.
"""

import asyncio
import contextlib
import contextvars

_locks: dict[tuple[int, int], asyncio.Lock] = {}
# The locks this request holds, by repository id; None outside a request
# that RequestContextMiddleware wraps (a direct service call holds none).
held: contextvars.ContextVar[dict | None] = contextvars.ContextVar("held_repository_locks", default=None)
# The locks repository_write_lock holds, by repository id, with the task
# holding each: a task created inside the block inherits this context but
# does not hold the lock.
_owned: contextvars.ContextVar[dict | None] = contextvars.ContextVar("owned_repository_locks", default=None)


def _lock(repository_id: int) -> asyncio.Lock:
    # Keyed by event loop too: a lock waits on the loop it was first used in.
    return _locks.setdefault((id(asyncio.get_running_loop()), repository_id), asyncio.Lock())


async def hold_repository_lock(repository_id: int) -> None:
    """Take ``repository_id``'s write lock for the rest of this request."""
    locks = held.get()
    if locks is None or repository_id in locks:
        return
    lock = _lock(repository_id)
    await lock.acquire()
    locks[repository_id] = lock


def release_held(locks: dict) -> None:
    """Release every lock a request took."""
    for lock in locks.values():
        lock.release()
    locks.clear()


@contextlib.asynccontextmanager
async def repository_write_lock(repository_id: int):
    """Hold ``repository_id``'s write lock for the block.

    For work outside a request (the git transport's post-push task) and for
    a write that must not keep the lock to the end of its request (GraphQL
    ``updateRefs`` and ``createCommitOnBranch``: a request of several fields
    could otherwise hold one repository's lock while waiting for another's). Inside a block or a
    request that already holds the lock, it is not taken again.
    """
    owned = _owned.get() or {}
    locks = held.get()
    if owned.get(repository_id) is asyncio.current_task() or (locks is not None and repository_id in locks):
        yield
        return
    async with _lock(repository_id):
        token = _owned.set({**owned, repository_id: asyncio.current_task()})
        try:
            yield
        finally:
            _owned.reset(token)
