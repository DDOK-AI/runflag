"""Process-local FIFO for SQLite writes, with opportunistic group commit."""
from collections import deque
from contextlib import closing
from contextvars import copy_context
from threading import Event, Lock

from .teams import Problem

_lock = Lock()
_queues = {}


class _Group:
    def __init__(self, limit):
        self.limit = limit
        self.ready = Event()
        self.done = Event()
        self.tasks = []
        self.error = None


class _Task:
    def __init__(self, write):
        self.write = write
        self.context = copy_context()
        self.error = None


def _commit(group, connect):
    # A ready group is sealed. No caller joins a transaction already in progress.
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if len(group.tasks) == 1:
            group.tasks[0].write(db)
            return
        for task in group.tasks:
            db.execute("SAVEPOINT otlp_request")
            try:
                task.context.run(task.write, db)
            except Exception as exc:
                # FULL/IOERR and some other errors can implicitly roll back the
                # transaction. Never allow a later task to start a new one.
                if not db.in_transaction:
                    raise
                db.execute("ROLLBACK TO otlp_request")
                task.error = exc
            db.execute("RELEASE otlp_request")


def submit(path, connect, write, limit):
    """Group only callers already waiting for the same DB, without a timer."""
    task = _Task(write)
    with _lock:
        queue = _queues.setdefault(path, deque())
        if (queue and not queue[-1].ready.is_set()
                and len(queue[-1].tasks) < min(queue[-1].limit, limit)):
            group = queue[-1]
            leader = False
        else:
            group = _Group(limit)
            queue.append(group)
            leader = True
            if len(queue) == 1:
                group.ready.set()
        group.tasks.append(task)
    if leader:
        try:
            if not group.ready.wait(20):
                raise Problem(503, "수집 대기 시간이 초과됐습니다. 잠시 후 다시 전송하세요.")
            _commit(group, connect)
        except BaseException as exc:
            group.error = exc
            raise
        finally:
            with _lock:
                queue.remove(group)
                if not queue:
                    del _queues[path]
                elif group.ready.is_set():
                    queue[0].ready.set()
                # Wake followers only after the commit or rollback finishes.
                group.done.set()
    else:
        group.done.wait()
        if group.error is not None:
            # Keep the leader's traceback and data private to its caller.
            raise Problem(503, "저장소가 요청을 처리하지 못했습니다. 잠시 후 다시 전송하세요.")
    if task.error is not None:
        raise task.error
