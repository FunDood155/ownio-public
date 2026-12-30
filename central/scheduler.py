"""One event-loop-owned model-aware FIFO across independent server slots."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic

from gateway.keys import Fault
from .limits import MAX_WAITING


@dataclass
class Ticket:
    record: dict
    recheck: object
    think: bool
    start: float
    task: asyncio.Task
    future: asyncio.Future


class FleetScheduler:
    def __init__(self, runtime, wait=180, deadline=240, capacity=3):
        if not (0 < wait <= 180 and 0 < deadline <= 240 and 0 <= capacity <= MAX_WAITING):
            raise ValueError("Invalid scheduling limits")
        self.runtime, self.wait, self.deadline, self.capacity = runtime, wait, deadline, capacity
        self.pending = {}
        self.active_records = {}
        self.closing = False
        self.timer = None
        self.runtime.changed = self.pump

    @property
    def active(self):
        # Old status field: first active request; active_count and servers are additive.
        return next(iter(self.active_records.values()), None)

    @property
    def active_count(self):
        return len(self.active_records)

    @property
    def waiting(self):
        return sum(not t.future.done() for t in self.pending.values())

    def check_capacity(self, key, model=None, think=False):
        if self.closing or self.runtime.closing:
            raise Fault(503, "recovery_required")
        if key in self.pending:
            raise Fault(429, "key_busy")
        self.runtime.check_admission(model, think)
        # Admit a free compatible slot even if unrelated waiters fill the queue.
        self.pump()
        if self.waiting >= self.capacity and not self.runtime.candidates(model, think, free=True):
            raise Fault(503, "queue_full")

    def pump(self):
        """Synchronous atomic reservation; highest aged compatible ticket wins each free slot."""
        now = monotonic()

        def order(item):
            ticket = item[1]
            rank = ticket.record.get("priority", 0)
            return -min(2, rank + int((now - ticket.start) // 15)), ticket.start

        for key, ticket in sorted(self.pending.items(), key=order):
            if ticket.future.done():
                continue
            try:
                if self.closing or self.runtime.closing:
                    raise Fault(503, "recovery_required")
                if monotonic() - ticket.start >= self.wait:
                    raise Fault(504, "queue_timeout")
                ticket.recheck()
                self.runtime.check_admission(ticket.record["model"], ticket.think, waiting=True)
                session = self.runtime.choose(ticket.record["model"], ticket.think)
                if session is None:
                    continue
                self.runtime.reserve(session, ticket.record)
                ticket.record["queue_s"] = monotonic() - ticket.start
                self.active_records[key] = ticket.record
                ticket.future.set_result(None)
            except Fault as error:
                # Store as a value so cancelled waiters don't produce unhandled futures.
                ticket.future.set_result(error)
        # Single bounded maintenance timer; never one polling loop per waiter.
        if self.waiting and not self.closing:
            if self.timer is None:
                self.timer = asyncio.get_running_loop().call_later(.2, self.tick)
        elif self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def tick(self):
        self.timer = None
        self.pump()

    @asynccontextmanager
    async def slot(self, record, recheck, *, think=False):
        key = record.get("account_id", record["key_id"])
        self.check_capacity(key, record["model"], think)
        ticket = Ticket(record, recheck, think, monotonic(), asyncio.current_task(),
                        asyncio.get_running_loop().create_future())
        self.pending[key] = ticket
        record["accepted"] = True
        try:
            self.pump()
            try:
                async with asyncio.timeout(max(0, self.wait - (monotonic() - ticket.start))):
                    error = await ticket.future
            except TimeoutError:
                raise Fault(504, "queue_timeout") from None
            if error is not None:
                raise error
            recheck()
            elapsed = monotonic() - (ticket.start + record["queue_s"])
            async with asyncio.timeout(max(0, self.deadline - elapsed)):
                yield
        finally:
            record.setdefault("queue_s", monotonic() - ticket.start)
            if self.active_records.pop(key, None) is not None:
                self.runtime.release(record)
            self.pending.pop(key, None)
            if not ticket.future.done():
                ticket.future.cancel()
            self.pump()

    async def shutdown(self):
        self.closing = True
        self.pump()
        if self.pending:
            _, tasks = await asyncio.wait([t.task for t in self.pending.values()], timeout=2)
            for task in tasks:
                task.cancel()
            if tasks:
                _, remaining = await asyncio.wait(tasks, timeout=3)
                if remaining:
                    raise RuntimeError("Fleet shutdown left unfinished request tasks; verify recovery state")
