"""Trusted bootstrap for a single MXC process. Never imported in the GUI."""

import ctypes as c
import io
import json
import msvcrt
import os
import runpy
import struct
import sys
import threading
import traceback
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gigas.macro._sdk import Frame, Game
else:
    sys.path[:0] = [str(Path(__file__).parent), sys.argv[1]]
    from _sdk import Frame, Game


class _Limits(c.Structure):
    _fields_ = [
        ("times", c.c_int64 * 2),
        ("flags", c.c_uint32),
        ("sizes", c.c_size_t * 2),
        ("active", c.c_uint32),
        ("affinity", c.c_size_t),
        ("priority", c.c_uint32),
        ("scheduling", c.c_uint32),
    ]


def _restrict() -> None:
    # Keep the nested job handle open for the worker's entire lifetime.
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = c.c_void_p
    job = c.c_void_p(kernel.CreateJobObjectW(None, None))
    limit = _Limits(flags=8, active=1)  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    if (
        not job
        or not kernel.SetInformationJobObject(job, 2, c.byref(limit), c.sizeof(limit))
        or not kernel.AssignProcessToJobObject(job, c.c_void_p(-1))
    ):
        raise c.WinError(c.get_last_error())


def _main() -> None:
    _restrict()
    msvcrt.setmode(0, os.O_BINARY)
    out = os.dup(1)
    msvcrt.setmode(out, os.O_BINARY)
    read, write = os.pipe()
    os.dup2(write, 1)
    os.close(write)
    lock = threading.Lock()

    def packet(kind: bytes, data: bytes) -> None:
        with lock:
            os.write(out, struct.pack(">cI", kind, len(data)) + data)

    def forward() -> None:
        while data := os.read(read, 32768):
            packet(b"L", data)

    logs = threading.Thread(target=forward, daemon=True)
    logs.start()
    import cv2  # noqa: F401,PLC0415 -- preload inside the job.
    import numpy as np  # noqa: PLC0415

    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")

    def post(kind: str, value: object = None) -> None:
        data = json.dumps([kind, value], allow_nan=False).encode("ascii") + b"\n"
        if len(data) > 1_048_576:
            message = "マクロの通信データが1 MiBを超えました"
            raise ValueError(message)
        packet(b"Q", data)

    def receive() -> object:
        data = json.loads(sys.stdin.buffer.readline())
        post("ack")
        return data

    def send(state: dict[str, object]) -> None:
        post("input", state)
        error = receive()
        if error is not None:
            raise ValueError(error)

    def observe() -> Frame:
        post("observe")
        shape = json.loads(sys.stdin.buffer.readline())
        if isinstance(shape, str):
            post("ack")
            raise RuntimeError(shape)  # noqa: TRY004 -- capture error.
        height, width = shape
        data = sys.stdin.buffer.read(height * width * 3)
        frame = Frame(np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3))
        post("ack")
        return frame

    post("ready")
    request = receive()
    if not isinstance(request, dict):
        raise TypeError
    try:
        root = Path(request["project"])
        os.chdir(root)
        # Ignore existing project bytecode even for same-size, same-mtime edits.
        sys.pycache_prefix = str(Path(sys.executable).parent / "empty-cache")
        sys.path.insert(0, str(root))
        path = root / request["path"]
        sys.path.insert(0, str(path.parent))
        sys.argv = [str(path)]
        module = runpy.run_path(str(path))
        function = module[request["entrypoint"]]
        result = function(Game(send, observe), **request["args"])

        json.dumps(result, allow_nan=False)
    except BaseException:  # noqa: BLE001 -- report SystemExit and import errors too.
        error = traceback.format_exc()[-16384:]
    else:
        error = None
    os.close(1)
    logs.join(timeout=1)
    if error is not None:
        post("error", error)
    else:
        try:
            post("result", result)
        except ValueError:
            post("error", traceback.format_exc()[-16384:])


if __name__ == "__main__":
    _main()
