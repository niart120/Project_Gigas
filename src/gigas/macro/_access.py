"""Grant one disposable LPAC identity access to a consenting project tree."""

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import ntsecuritycon as nt
import win32con
import win32file
import win32security as sec

from gigas.macro._windows import binary_sid

if TYPE_CHECKING:
    from collections.abc import Generator

    from _win32typing import PySID


def _change(handle: int, sid: "PySID", *, folder: bool, grant: bool) -> None:
    flag = sec.DACL_SECURITY_INFORMATION
    sd = sec.GetKernelObjectSecurity(handle, flag)
    acl = sd.GetSecurityDescriptorDacl()
    if acl is None:
        message = "アクセス制御リストのない場所には許可できません"
        raise PermissionError(message)
    if grant:
        mask = nt.FILE_GENERIC_READ | nt.FILE_GENERIC_WRITE | nt.DELETE
        if folder:
            mask |= nt.FILE_DELETE_CHILD
            acl.AddAccessAllowedAceEx(
                sec.ACL_REVISION, win32con.CONTAINER_INHERIT_ACE, nt.FILE_TRAVERSE, sid
            )
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3 if folder else 0, mask, sid)
    else:
        found = False
        for i in reversed(range(acl.GetAceCount())):
            ace = acl.GetAce(i)
            if ace[0][0] == sec.ACCESS_ALLOWED_ACE_TYPE and ace[2] == sid:
                acl.DeleteAce(i)
                found = True
        if not found:
            return
    sd.SetSecurityDescriptorDacl(True, acl, False)
    # SetNamedSecurityInfo would propagate to uninspected hard links.
    sec.SetKernelObjectSecurity(handle, flag, sd)


@contextmanager
def _open(path: Path) -> "Generator[tuple[int,bool,bool]]":
    flags = win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS
    handle = win32file.CreateFile(
        str(path),
        nt.READ_CONTROL | nt.WRITE_DAC,
        win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
        None,
        win32con.OPEN_EXISTING,
        flags,
        None,
    )
    try:
        info = win32file.GetFileInformationByHandle(int(handle))
        folder = bool(info[0] & win32con.FILE_ATTRIBUTE_DIRECTORY)
        special = bool(info[0] & win32con.FILE_ATTRIBUTE_REPARSE_POINT) or (
            not folder and info[7] != 1
        )
        yield int(handle), folder, special
    finally:
        handle.Close()


def _walk(path: Path, sid: "PySID", *, grant: bool) -> None:
    # Keep ancestors open without delete sharing until each descendant is checked.
    for item in path.iterdir():
        with _open(item) as (handle, folder, special):
            if special:
                continue
            _change(handle, sid, folder=folder, grant=grant)
            if folder:
                _walk(item, sid, grant=grant)


@contextmanager
def project_access(root: Path, identity: bytes) -> "Generator[None]":
    sid = binary_sid(identity)
    protected = [
        Path(os.environ["USERPROFILE"]),
        Path(os.environ["LOCALAPPDATA"]) / "GIGAS",
        Path(sys.base_prefix),
        Path(sys.prefix),
        Path(__file__).parent,
    ]
    if (
        not root.is_absolute()
        or root == root.parent
        or root.drive.startswith("\\\\")
        or root.resolve(strict=True) != root
        or any(path.resolve().is_relative_to(root) for path in protected)
        or any(root.is_relative_to(path.resolve()) for path in protected[1:])
    ):
        message = "マクロには独立したローカルのプロジェクトフォルダーが必要です"
        raise PermissionError(message)
    with _open(root) as (handle, folder, special):
        if (
            not folder
            or special
            or Path(win32file.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\")) != root
        ):
            message = "プロジェクトの実際のパスが許可時と異なります"
            raise PermissionError(message)
        _change(handle, sid, folder=True, grant=True)
        try:
            _walk(root, sid, grant=True)
            yield
        finally:
            _change(handle, sid, folder=True, grant=False)
            _walk(root, sid, grant=False)
