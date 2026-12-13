"""Exercise only temporary data with the bundled CPython installation."""

import _winapi
import msvcrt
import os
import shutil
import socket
import sys
import sysconfig
import tempfile
import uuid
from pathlib import Path

import win32api
import win32event
import win32pipe
import win32process
import win32security
from isolation import allow_fixture, grant, identity, isolated_desktop, launch, make_job
from stop import run_stops


def probe(exe, cwd, sid, args, *, invalid=False):
    with (
        isolated_desktop(sid) as desktop,
        tempfile.TemporaryFile() as source,
        tempfile.TemporaryFile() as out,
    ):
        io = [msvcrt.get_osfhandle(f.fileno()) for f in [source, out, out]]
        group = make_job()
        try:
            for h in io:
                os.set_handle_inheritable(h, True)
            process = launch(
                sid, cwd, [str(exe), "-ISBu", *args], 0 if invalid else group, io, desktop=desktop
            )
            try:
                if win32event.WaitForSingleObject(process, 12000) != 0:
                    raise TimeoutError
                status = win32process.GetExitCodeProcess(process)
            finally:
                win32api.CloseHandle(process)
        finally:
            group.Close()
        out.seek(0)
        print(f"exit={status & 0xFFFFFFFF:#x}", ascii(out.read(2000)))
        return status


def stage(root, sid):
    dst = root / "runtime"
    dst.mkdir()
    grant(dst, sid)
    base = Path(sys.base_prefix)
    for f in [base / "python.exe", *base.glob("*.dll")]:
        shutil.copyfile(f, dst / f.name)
    for name in ("Lib", "DLLs"):
        shutil.copytree(
            base / name,
            dst / name,
            ignore=shutil.ignore_patterns(
                "site-packages", "__pycache__", "test", "idlelib", "tkinter", "ensurepip"
            ),
        )
    libs = Path(sysconfig.get_path("purelib"))
    for name in ("numpy", "numpy.libs", "cv2"):
        shutil.copytree(
            libs / name, dst / "Lib" / name, ignore=shutil.ignore_patterns("__pycache__", "tests")
        )
    return dst / "python.exe"


def main():
    if not __debug__:
        sys.exit("checks require assertions")
    with (
        identity() as sid,
        identity() as sid2,
        tempfile.TemporaryDirectory(
            dir=sys.argv[1] if len(sys.argv) > 1 else None, prefix="unit088-"
        ) as folder,
        socket.socket() as server,
    ):
        root = Path(folder)
        os.environ["GIGAS_PROBE_PARENT"] = "probe"
        server.bind(("127.0.0.1", 0))
        server.listen()
        a, b = root / "a", root / "b"
        outside = root / "outside"
        outside.mkdir()
        fake = outside / "fixture"
        fake.write_bytes(b"control")
        for project, client in [(a, sid), (b, sid2)]:
            project.mkdir()
            (project / "helper.py").write_text("value=42")
            shutil.copyfile(Path(__file__).with_name("access.py"), project / "main.py")
            _winapi.CreateJunction(str(outside), str(project / "link"))
            (project / "hard").hardlink_to(fake)
            (project / "changed").mkdir()
            allow_fixture(project, client)
            (project / "changed").rmdir()
            _winapi.CreateJunction(str(outside), str(project / "changed"))
        exe = stage(root, sid)
        grant(exe.parent, sid2)
        try:
            probe(exe, a, sid, ["-c", "open('unexpected', 'w').close()"], invalid=True)
        except OSError as e:
            print("setup failure", e.winerror)
        else:
            raise AssertionError
        assert not (a / "unexpected").exists()
        port = str(server.getsockname()[1])
        shutdown = str(win32security.LookupPrivilegeValue(None, "SeShutdownPrivilege"))
        name = "\\\\.\\pipe\\gigas-probe-" + uuid.uuid4().hex
        pipe = win32pipe.CreateNamedPipe(
            name, win32pipe.PIPE_ACCESS_INBOUND, 0, 1, 1024, 1024, 1000, None
        )
        try:
            for project, client, other in [(a, sid, b), (a, sid, b), (b, sid2, a)]:
                print("project", project.name)
                existed = (project / "state").exists()
                args = [
                    "main.py",
                    str(fake),
                    str(other / "helper.py"),
                    port,
                    shutdown,
                    name,
                    str(existed),
                ]
                assert not probe(exe, project, client, args)
        finally:
            pipe.Close()
        assert (a / "state").exists()
        assert fake.read_bytes() == b"control"
        run_stops(exe, a, sid)


if __name__ == "__main__":
    main()
