"""Private, atomic state shared by local administration and runtime controllers."""

import os
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    from . import windows_state as win
else:
    import fcntl


def private(path):
    if os.name == "nt":
        win.private(path)
        return
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not (
        stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)
    ) or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
        raise OSError("Unsafe state permissions")


def ensure_root(root):
    if os.name == "nt":
        win.ensure_root(root)
    else:
        root.mkdir(mode=0o700, exist_ok=True)
        private(root)
    if not root.is_dir():
        raise OSError("Invalid state directory")


def sync_dir(root):
    if os.name == "nt":
        private(root)
        return  # Atomic replacement uses MOVEFILE_WRITE_THROUGH on NTFS.
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def lock(root, name, exclusive=True, wait=False):
    ensure_root(root)
    path = root / name
    if os.name == "nt":
        with win.lock(path, wait):
            yield
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as handle:
        private(path)
        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        until = time.monotonic() + (5 if wait else 0)
        while True:
            try:
                fcntl.flock(handle, flags | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise
                time.sleep(0.02)
        yield


def replace(src, dst):
    private(Path(src))
    if os.path.lexists(dst):
        private(Path(dst))
    if os.name == "nt":
        win.replace(src, dst)
    else:
        os.replace(src, dst)


def atomic(path, data):
    private(path.parent)
    if os.path.lexists(path):
        private(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        try:
            private(Path(file.name))
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            replace(file.name, path)
            sync_dir(path.parent)
        finally:
            Path(file.name).unlink(missing_ok=True)


@contextmanager
def append_file(path):
    private(path.parent)
    if os.path.lexists(path):
        private(path)
    flags = os.O_APPEND | os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "ab") as stream:
        private(path)
        yield stream
        stream.flush()


def read_private(path, limit):
    private(path)
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Oversized state")
    return data
