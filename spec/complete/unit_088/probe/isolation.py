"""Windows isolation probe. All grants must target disposable fixtures only."""

import ctypes as c
import os
import subprocess
import uuid
from contextlib import contextmanager
from ctypes import wintypes as w

import ntsecuritycon as nt
import win32api
import win32con
import win32file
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


def registry_read():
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


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


@contextmanager
def identity():
    sid = ptr()
    name = "Gigas.Probe." + uuid.uuid4().hex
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


def grant(path, sid, *, writable=False):
    flag = sec.DACL_SECURITY_INFORMATION
    kind = sec.SE_FILE_OBJECT
    acl = sec.GetNamedSecurityInfo(str(path), kind, flag).GetSecurityDescriptorDacl()
    mask = nt.FILE_GENERIC_READ | nt.FILE_GENERIC_EXECUTE
    if writable:
        mask |= nt.FILE_GENERIC_WRITE | nt.DELETE | nt.FILE_DELETE_CHILD
    acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3, mask, sec.SID(sid))
    sec.SetNamedSecurityInfo(str(path), kind, flag, None, None, acl, None)


def allow_fixture(path, sid):
    flags = win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS
    h = win32file.CreateFile(
        str(path), nt.READ_CONTROL | nt.WRITE_DAC, 3, None, win32con.OPEN_EXISTING, flags, None
    )
    try:
        info = win32file.GetFileInformationByHandle(h)
        attrs = info[0]
        folder = bool(attrs & win32con.FILE_ATTRIBUTE_DIRECTORY)
        if attrs & 1024 or (not folder and info[7] != 1):
            return
        sd = sec.GetKernelObjectSecurity(h, sec.DACL_SECURITY_INFORMATION)
        acl = sd.GetSecurityDescriptorDacl()
        mask = nt.FILE_GENERIC_READ | nt.FILE_GENERIC_WRITE | nt.DELETE | nt.FILE_DELETE_CHILD
        if folder:
            mask |= nt.FILE_TRAVERSE
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3 if folder else 0, mask, sec.SID(sid))
        sd.SetSecurityDescriptorDacl(True, acl, False)
        sec.SetKernelObjectSecurity(h, sec.DACL_SECURITY_INFORMATION, sd)
        if folder:
            for sub in path.iterdir():
                allow_fixture(sub, sid)
    finally:
        h.Close()


def make_job():
    handle = job.CreateJobObject(None, "")
    typ = job.JobObjectExtendedLimitInformation
    info = job.QueryInformationJobObject(handle, typ)
    info["BasicLimitInformation"].update(
        LimitFlags=job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS | job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        ActiveProcessLimit=1,
    )
    job.SetInformationJobObject(handle, typ, info)
    rules = w.DWORD(job.JOB_OBJECT_UILIMIT_ALL)
    check(
        kernel.SetInformationJobObject(
            w.HANDLE(int(handle)), job.JobObjectBasicUIRestrictions, c.byref(rules), 4
        )
    )
    return handle


@contextmanager
def isolated_desktop(sid):
    old = win32service.GetProcessWindowStation()
    sa = sec.SECURITY_ATTRIBUTES()
    owner = sec.GetTokenInformation(sec.OpenProcessToken(win32api.GetCurrentProcess(), 8), 1)[0]
    me = sec.ConvertSidToStringSid(owner)
    app = sec.ConvertSidToStringSid(sec.SID(sid))
    sa.SECURITY_DESCRIPTOR = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:(A;;GA;;;SY)(A;;GA;;;{me})(A;;GA;;;{app})S:(ML;;NW;;;LW)", 1
    )
    station = win32service.CreateWindowStation("", 0, 0x10000000, sa)
    name = c.create_unicode_buffer(300)
    try:
        check(c.windll.user32.GetUserObjectInformationW(ptr(int(station)), 2, name, 600, None))
        assert name.value.lower() != "winsta0"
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


def launch(sid, cwd, argv, job_handle, stdio, *, desktop, handles=()):
    inherited = set(stdio).union(handles)
    si = Startup(
        cb=c.sizeof(Startup), flags=0x100, stdin=stdio[0], stdout=stdio[1], stderr=stdio[2]
    )
    buf = c.create_string_buffer(sid)
    attrs = {
        0x20009: Capabilities(c.addressof(buf)),
        0x2000D: (w.HANDLE * 1)(int(job_handle)),
        0x20002: (w.HANDLE * len(inherited))(*inherited),
    }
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
    return proc.process
