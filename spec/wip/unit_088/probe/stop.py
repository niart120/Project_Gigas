"""Control a deliberately unresponsive AppContainer and verify parent-owned release."""

import _winapi
import ctypes
import os
import time
from contextlib import ExitStack
from dataclasses import dataclass, field

import win32api
import win32event
import win32job
from isolation import isolated_desktop, launch, make_job

# Child reads a synthetic pixel through a dedicated mapping. It never touches hardware.
CHILD = """
import _winapi, ctypes, os, sys, time
import numpy as np
import cv2
mode, handle = sys.argv[1:]
addr = _winapi.MapViewOfFile(int(handle), 4, 0, 0, 4096)
frame = np.frombuffer(ctypes.string_at(addr, 12), dtype=np.uint8).reshape(2, 2, 3)
assert frame[0, 0, 0] == 42
print('ready')
if mode == 'import':
    assert os.getcwd() not in sys.path
    assert sys.stdin.readline().strip() == 'go'
    sys.path.insert(0,os.getcwd())
    import stuck
print('hold')
if mode == 'crash':
    os._exit(7)
if mode == 'flood':
    while True:
        sys.stderr.write('x'*4096)
if mode == 'broken':
    os.close(1)
if mode == 'bad':
    print('invalid')
if mode == 'late':
    print('hold')
while True:
    pass
"""


@dataclass
class Device:
    log: list = field(default_factory=list)
    active: int | None = None

    def accept(self, source, message):
        if source != self.active or message != b"hold":
            return False
        self.log.append(("held", time.perf_counter()))
        return True

    def stop(self, fail):
        self.active = None
        self.blocked_at = time.perf_counter()
        if self.log and self.log[-1][0] == "held":
            self.log.append(("release", time.perf_counter()))
            self.log.append(("unconfirmed" if fail else "sent", time.perf_counter()))


def read_line(pipe, deadline):
    data = bytearray()
    while time.monotonic() < deadline:
        try:
            remaining, _ = _winapi.PeekNamedPipe(pipe)
        except BrokenPipeError:
            return b""
        if remaining:
            val, _ = _winapi.ReadFile(pipe, 1)
            if val == b"\n":
                return bytes(data).strip()
            data.extend(val)
            if len(data) > 64:
                error = "oversized"
                raise ValueError(error)
        else:
            time.sleep(0.002)
    error = "no message"
    raise TimeoutError(error)


def trial(exe, folder, sid, source, device, mode):
    with ExitStack() as stack:

        def own(h):
            stack.callback(win32api.CloseHandle, h)
            return h

        rx, tx = _winapi.CreatePipe(None, 0)
        own(rx)
        err, out = map(own, _winapi.CreatePipe(None, 0))
        source_pipe, start = map(own, _winapi.CreatePipe(None, 0))
        mapping = own(_winapi.CreateFileMapping(-1, 0, 4, 0, 4096, ""))
        view = _winapi.MapViewOfFile(mapping, 2, 0, 0, 4096)
        stack.callback(_winapi.UnmapViewOfFile, view)
        ctypes.memset(view, 42, 12)
        desk = stack.enter_context(isolated_desktop(sid))
        group = make_job()
        stack.callback(group.Close)
        for h in (tx, out, source_pipe, mapping):
            os.set_handle_inheritable(h, True)
        args = [str(exe), "-ISBu", "-c", CHILD, mode, str(mapping)]
        try:
            process = own(
                launch(
                    sid,
                    folder,
                    args,
                    group,
                    [source_pipe, tx, out],
                    handles=(mapping,),
                    desktop=desk,
                )
            )
        finally:
            win32api.CloseHandle(tx)
        device.active = source
        end = time.monotonic() + 10
        try:
            assert read_line(rx, end) == b"ready"
            if mode == "import":
                assert _winapi.PeekNamedPipe(rx)[0] == 0
                (folder / "stuck.py").write_text("print('entered')\nwhile True: pass")
                _winapi.WriteFile(start, b"go\n")
                assert read_line(rx, end) == b"entered"
            else:
                assert device.accept(source, read_line(rx, end))
            if mode == "crash":
                assert not win32event.WaitForSingleObject(process, 3000)
            elif mode == "broken":
                assert not read_line(rx, end)
                assert win32event.WaitForSingleObject(process, 0) == 258
            elif mode == "bad":
                assert not device.accept(source, read_line(rx, end))
            elif mode == "flood":
                time.sleep(0.05)
                assert _winapi.PeekNamedPipe(err)[0] > 0
            else:
                time.sleep(0.05)
                assert win32event.WaitForSingleObject(process, 0) == 258
            request = time.perf_counter()
            device.stop(mode == "release_error")
            if mode != "import":
                assert device.log[-2][0] == "release"
                assert device.log[-1][0] == ("unconfirmed" if mode == "release_error" else "sent")
                release = round((device.log[-2][1] - request) * 1000, 3)
            else:
                release = None
            if mode == "late":
                device.active = source + 1
                assert not device.accept(source, read_line(rx, end))
                device.active = None
            if mode != "crash":
                win32job.TerminateJobObject(group, 1)
            assert win32event.WaitForSingleObject(process, 3000) == 0
            print(
                mode,
                "block/release/done(ms)",
                round((device.blocked_at - request) * 1000, 3),
                release,
                round((device.log[-1][1] - request) * 1000, 3) if release is not None else None,
                "stop->exit(ms)",
                round((time.perf_counter() - request) * 1000, 2),
            )
        except Exception:
            size, _ = _winapi.PeekNamedPipe(err)
            if size:
                print(_winapi.ReadFile(err, min(512, size)))
            raise


def run_stops(exe, project, sid):
    (project / "stuck.py").write_text("raise AssertionError")
    device = Device()
    counts = []
    for source, mode in enumerate(
        (
            "import",
            "loop",
            "flood",
            "broken",
            "bad",
            "crash",
            "release_error",
            "late",
            "loop",
            "loop",
        )
    ):
        trial(exe, project, sid, source, device, mode)
        n = ctypes.c_ulong()
        assert ctypes.windll.kernel32.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(n))
        counts.append(n.value)
    print("parent handles", counts)
    assert counts[-1] <= max(counts[:3])
