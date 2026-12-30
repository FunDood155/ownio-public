import asyncio
from contextlib import asynccontextmanager
from time import monotonic

from .keys import Fault


class Scheduler:
    """One event loop owns admission. No awaits between checking and reserving."""

    def __init__(self, runtime, wait=180, deadline=240, capacity=3):
        if not (0 < wait <= 180 and 0 < deadline <= 240 and 0 <= capacity <= 3):
            raise ValueError("Invalid scheduling limits")
        self.runtime = runtime
        self.wait = wait
        self.deadline = deadline
        self.capacity = capacity
        self.pending = {}
        self.active = None
        self.closing = False

    @property
    def active_count(self):
        return int(self.active is not None)

    @property
    def waiting(self):
        return len(self.pending) - self.active_count

    def check(self):
        if self.closing or self.runtime.recovery:
            raise Fault(503, "recovery_required")
        check = getattr(self.runtime, "check_admission", None)
        if check is not None:
            check()

    def check_capacity(self, key, model=None, think=False):
        self.check()
        if key in self.pending:
            raise Fault(429, "key_busy")
        if self.pending and len(self.pending) - int(self.active is not None) >= self.capacity:
            raise Fault(503, "queue_full")

    @asynccontextmanager
    async def slot(self, record, recheck, *, think=False):
        key = record["key_id"]
        self.check_capacity(key)
        start = monotonic()
        self.pending[key] = asyncio.current_task()
        record["accepted"] = True
        try:
            while True:
                self.check()
                remaining = self.wait - (monotonic() - start)
                if remaining <= 0:
                    raise Fault(504, "queue_timeout")
                recheck()
                if next(iter(self.pending)) == key:
                    break
                await asyncio.sleep(min(0.1, remaining))
            self.active = record
            record["queue_s"] = monotonic() - start
            async with asyncio.timeout(self.deadline):
                yield
        finally:
            record.setdefault("queue_s", monotonic() - start)
            if self.active is record:
                self.active = None
            del self.pending[key]

    async def shutdown(self):
        self.closing = True
        if self.pending:
            _, tasks = await asyncio.wait(list(self.pending.values()), timeout=2)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=2)
