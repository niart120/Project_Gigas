"""Windows LPAC launch with mandatory job assignment and explicit handle inheritance."""

import ctypes as c
import os
import subprocess
import uuid
from contextlib import contextmanager
from ctypes import wintypes as w
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path
    from typing import SupportsInt

    from _win32typing import PyHANDLE, PySID

import ntsecuritycon as nt
import win32api
import win32job as job
import win32security as sec
import win32service

kernel = c.WinDLL("kernel32", use_last_error=True)
userenv = c.WinDLL("userenv", use_last_error=True)
ptr = c.c_void_p
size = c.c_size_t


class Startup(c.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("reserved", ptr),
        ("desktop", ptr),
        ("title", ptr),
        ("geometry", w.DWORD * 7),
        ("flags", w.DWORD),
        ("show", w.WORD),
        ("count", w.WORD),
        ("buffer", ptr),
        ("stdin", w.HANDLE),
        ("stdout", w.HANDLE),
        ("stderr", w.HANDLE),
        ("attrs", ptr),
    ]


class Capabilities(c.Structure):
    _fields_ = [("sid", ptr), ("caps", ptr), ("count", w.DWORD), ("reserved", w.DWORD)]


class SidAttr(c.Structure):
    _fields_ = [("sid", ptr), ("attr", w.DWORD)]


def registry_read() -> bytes:
    groups = c.POINTER(ptr)()
    ids = c.POINTER(ptr)()
    n = w.DWORD()
    m = w.DWORD()
    check(
        c.WinDLL("kernelbase", use_last_error=True).DeriveCapabilitySidsFromName(
            "registryRead", c.byref(groups), c.byref(n), c.byref(ids), c.byref(m)
        )
    )
    try:
        return c.string_at(ids[0], c.windll.advapi32.GetLengthSid(ptr(ids[0])))
    finally:
        for entry, count in [(groups, n.value), (ids, m.value)]:
            for i in range(count):
                kernel.LocalFree(ptr(entry[i]))
            kernel.LocalFree(entry)


class Process(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def check(ok: int) -> None:
    if not ok:
        raise c.WinError(c.get_last_error())


@contextmanager
def identity() -> "Generator[bytes]":
    sid = ptr()
    name = "Gigas.Macro." + uuid.uuid4().hex
    hr = userenv.CreateAppContainerProfile(name, name, name, None, 0, c.byref(sid))
    if hr:
        error = f"create profile: {hr:#x}"
        raise OSError(error)
    try:
        n = c.windll.advapi32.GetLengthSid(sid)
        yield c.string_at(sid, n)
    finally:
        c.windll.advapi32.FreeSid(sid)
        hr = userenv.DeleteAppContainerProfile(name)
        if hr:
            error = f"delete profile: {hr:#x}"
            raise OSError(error)


def binary_sid(value: bytes) -> "PySID":
    # pywin32 also accepts a buffer, missing in types-pywin32.
    return sec.SID(value)  # ty: ignore[too-many-positional-arguments]


def grant_runtime(path: "Path", sid: bytes) -> None:
    flag = sec.DACL_SECURITY_INFORMATION
    kind = sec.SE_FILE_OBJECT
    acl = sec.GetNamedSecurityInfo(str(path), kind, flag).GetSecurityDescriptorDacl()
    mask = nt.FILE_GENERIC_READ | nt.FILE_GENERIC_EXECUTE
    acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3, mask, binary_sid(sid))
    sec.SetNamedSecurityInfo(str(path), kind, flag, None, None, acl, None)


def make_job() -> "PyHANDLE":
    # The stub declares None even though the Windows binding returns PyHANDLE.
    handle = cast("PyHANDLE", job.CreateJobObject(None, ""))
    typ = job.JobObjectExtendedLimitInformation
    info = job.QueryInformationJobObject(int(handle), typ)
    info["BasicLimitInformation"].update(
        LimitFlags=job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS | job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        ActiveProcessLimit=1,
    )
    job.SetInformationJobObject(int(handle), typ, info)
    rules = w.DWORD(job.JOB_OBJECT_UILIMIT_ALL)
    check(
        kernel.SetInformationJobObject(
            w.HANDLE(int(handle)), job.JobObjectBasicUIRestrictions, c.byref(rules), 4
        )
    )
    return handle


@contextmanager
def isolated_desktop(sid: bytes) -> "Generator[str]":
    old = win32service.GetProcessWindowStation()
    sa = sec.SECURITY_ATTRIBUTES()
    owner = sec.GetTokenInformation(sec.OpenProcessToken(win32api.GetCurrentProcess(), 8), 1)[0]
    me = sec.ConvertSidToStringSid(owner)
    app = sec.ConvertSidToStringSid(binary_sid(sid))
    sa.SECURITY_DESCRIPTOR = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:(A;;GA;;;SY)(A;;GA;;;{me})(A;;GA;;;{app})S:(ML;;NW;;;LW)", 1
    )
    station = win32service.CreateWindowStation("", 0, 0x10000000, sa)
    name = c.create_unicode_buffer(300)
    try:
        check(
            c.windll.user32.GetUserObjectInformationW(
                ptr(int(cast("SupportsInt", station))), 2, name, 600, None
            )
        )
        if not name.value or name.value.lower() == "winsta0":
            message = "対話セッションから分離できません"
            raise OSError(message)
        desktop_name = "Gigas" + uuid.uuid4().hex
        station.SetProcessWindowStation()
        try:
            desk = win32service.CreateDesktop(desktop_name, 0, 0x10000000, sa)
        finally:
            old.SetProcessWindowStation()
        try:
            yield name.value + "\\" + desktop_name
        finally:
            desk.CloseDesktop()
    finally:
        station.CloseWindowStation()


def launch(
    sid: bytes,
    cwd: "Path",
    argv: "Sequence[str]",
    job_handle: int,
    stdio: "Sequence[int]",
    *,
    desktop: str,
    handles: "Sequence[int]",
) -> int:
    inherited = set(stdio).union(handles)
    si = Startup(
        cb=c.sizeof(Startup), flags=0x100, stdin=stdio[0], stdout=stdio[1], stderr=stdio[2]
    )
    buf = c.create_string_buffer(sid)
    # JOB_LIST and HANDLE_LIST must be in force before the first instruction.
    attrs: dict[int, c.Array | w.DWORD | Capabilities] = {
        0x2000D: (w.HANDLE * 1)(int(job_handle)),
        0x20002: (w.HANDLE * len(inherited))(*inherited),
    }
    # ALL_APPLICATION_PACKAGES_POLICY opt-out, then SECURITY_CAPABILITIES.
    attrs[0x2000F] = w.DWORD(1)
    reg = c.create_string_buffer(registry_read())
    cap = SidAttr(c.addressof(reg), 4)
    attrs[0x20009] = Capabilities(c.addressof(buf), c.addressof(cap), 1)
    total = size()
    kernel.InitializeProcThreadAttributeList(None, len(attrs), 0, c.byref(total))
    attrbuf = c.create_string_buffer(total.value)
    si.attrs = c.addressof(attrbuf)
    check(kernel.InitializeProcThreadAttributeList(attrbuf, len(attrs), 0, c.byref(total)))
    proc = Process()
    desk = c.create_unicode_buffer(desktop)
    si.desktop = c.addressof(desk)
    try:
        for key, value in attrs.items():
            check(
                kernel.UpdateProcThreadAttribute(
                    attrbuf, 0, size(key), c.byref(value), size(c.sizeof(value)), None, None
                )
            )
        clean = {
            key: os.environ[key]
            for key in [
                "SystemRoot",
                "WINDIR",
                "SystemDrive",
                "USERPROFILE",
                "LOCALAPPDATA",
                "APPDATA",
                "TEMP",
                "TMP",
                "ProgramData",
            ]
            if key in os.environ
        }
        env = c.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(clean.items())))
        cmd = c.create_unicode_buffer(subprocess.list2cmdline(argv))
        check(
            kernel.CreateProcessW(
                str(argv[0]),
                cmd,
                None,
                None,
                True,
                0x08080400,
                env,
                str(cwd),
                c.byref(si),
                c.byref(proc),
            )
        )
    finally:
        kernel.DeleteProcThreadAttributeList(attrbuf)
    win32api.CloseHandle(proc.thread)
    return int(proc.process)
