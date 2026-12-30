"""NTFS state. Imported only on Windows; no chmod-based ACL assumptions."""

import os
import msvcrt
import ntsecuritycon
import stat
import time
from contextlib import contextmanager
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32file
import win32security


def user_sid():
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()


def check_path(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise OSError("Private state requires an absolute local path")
    if win32file.GetDriveType(path.anchor) != win32con.DRIVE_FIXED:
        raise OSError("Private state requires a local fixed drive")
    if win32api.GetVolumeInformation(path.anchor)[4].upper() != "NTFS":
        raise OSError("Private state requires NTFS")
    for item in (path, *path.parents):
        info = item.lstat()
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError("Reparse point in private path")
    if path.is_file() and path.stat().st_nlink != 1:
        raise OSError("Linked private file")


def private(path):
    try:
        check_path(path)
        sid = user_sid()
        sd = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
        acl = sd.GetSecurityDescriptorDacl()
        if sd.GetSecurityDescriptorOwner() != sid or acl is None or acl.GetAceCount() != 1:
            raise OSError("Private state ACL must allow only the current SID")
        (ace_type, flags), mask, trustee = acl.GetAce(0)
        if ace_type != win32security.ACCESS_ALLOWED_ACE_TYPE or trustee != sid:
            raise OSError("Unsafe private state ACL")
        if mask & ntsecuritycon.FILE_ALL_ACCESS != ntsecuritycon.FILE_ALL_ACCESS:
            raise OSError("Private state must retain owner access")
        if path.is_dir():
            inherit = win32con.CONTAINER_INHERIT_ACE | win32con.OBJECT_INHERIT_ACE
            if flags & inherit != inherit or not sd.GetSecurityDescriptorControl()[0] & 0x1000:
                raise OSError("Private directory ACL must be protected and inheritable")
    except pywintypes.error:
        raise OSError("Cannot verify private NTFS state") from None


def ensure_root(root):
    if not os.path.lexists(root):
        try:
            check_path(root.parent)
            sid = user_sid()
            sid_text = win32security.ConvertSidToStringSid(sid)
            # Protected DACL, one inheritable full-access ACE for the owner.
            sd = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f"O:{sid_text}D:P(A;OICI;FA;;;{sid_text})", 1)
            sa = pywintypes.SECURITY_ATTRIBUTES()
            sa.SECURITY_DESCRIPTOR = sd
            win32file.CreateDirectory(str(root), sa)
        except pywintypes.error as exc:
            if exc.winerror != 183:  # Already created by a concurrent admin.
                raise OSError("Cannot create private NTFS state") from None
    private(root)


@contextmanager
def lock(path, wait):
    if os.path.lexists(path):
        private(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_BINARY, 0o600)
    with os.fdopen(fd, "rb+") as handle:
        private(path)
        until = time.monotonic() + (5 if wait else 0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= until:
                    raise BlockingIOError("Private state lock unavailable") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def replace(src, dst):
    try:
        win32api.MoveFileEx(str(src), str(dst), 0x1 | 0x8)  # REPLACE_EXISTING | WRITE_THROUGH
    except pywintypes.error:
        raise OSError("Private state replacement failed") from None
