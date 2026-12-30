"""One cheap, bounded sampler per Connector process, never on the WSS loop."""
import math
import platform
import threading
from time import monotonic, time

import psutil

from central.protocol import Resources

SAMPLE_SECONDS = 10


def optional(probe):
    try:
        return probe()
    except (OSError, psutil.Error, ValueError, NotImplementedError, TypeError, AttributeError):
        return None


def number(value, maximum=2**63-1):
    if type(value) in (int, float) and 0 <= value <= maximum and math.isfinite(value):
        return value
    return None


def byte_pair(value, used):
    if value is None:
        return None, None
    try:
        total, consumed = number(value.total), number(used(value))
    except (TypeError, AttributeError, ValueError, OverflowError):
        return None, None
    if total is None or consumed is None or consumed > total:
        return None, None
    return int(total), int(consumed)


def sample(path, first=False):
    system = platform.system()
    cpu = optional(lambda: psutil.cpu_percent(interval=None))
    cpu = None if first else number(cpu, 100)
    count = number(optional(psutil.cpu_count), 4096)
    ram = optional(psutil.virtual_memory)
    disk = optional(lambda: psutil.disk_usage(str(path)))
    ram_total, ram_used = byte_pair(ram, lambda m: m.total - m.available)
    disk_total, disk_used = byte_pair(disk, lambda d: d.used)
    boot = optional(psutil.boot_time)
    uptime = number(time() - boot) if boot is not None else None
    return Resources(sampled_at=int(time()), age_s=0,
        os=system if system in ("Windows", "Linux") else "Other",
        cpu_percent=cpu, cpu_count=int(count) if count else None,
        ram_total=ram_total, ram_used=ram_used, disk_total=disk_total, disk_used=disk_used,
        uptime_s=int(uptime) if uptime is not None else None)


class Sampler:
    def __init__(self, path, interval=SAMPLE_SECONDS):
        self.path, self.interval = path, interval
        self.stop = threading.Event()
        self.latest = None
        self.thread = threading.Thread(target=self._work, daemon=True, name="ownio-telemetry")

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=.2)

    def _work(self):
        first = True
        while not self.stop.is_set():
            started = monotonic()
            try:
                value = sample(self.path, first)
                self.latest = (monotonic(), value)
            except (OSError, ValueError, psutil.Error):
                self.latest = None
            first = False
            # An adaptive interval can change while the sampler is idle.
            while not self.stop.is_set():
                interval = self.interval() if callable(self.interval) else self.interval
                remaining = interval - (monotonic() - started)
                if remaining <= 0:
                    break
                self.stop.wait(min(.25, remaining))

    def snapshot(self):
        latest = self.latest
        if latest is None:
            return None
        at, value = latest
        return value.model_copy(update={"age_s": min(86400, monotonic() - at)})
