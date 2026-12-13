"""One-shot isolated entry point. Only this file and the SDK enter the runtime."""

import _winapi
import ctypes
import io
import json
import msvcrt
import os
import runpy
import sys
import traceback
from pathlib import Path
from typing import TYPE_CHECKING

import cv2  # noqa: F401 -- preload before accepting the project.
import numpy as np

if TYPE_CHECKING:
    from gigas.macro._sdk import Frame, Game
else:
    from _sdk import Frame, Game


def _main() -> None:
    out = msvcrt.open_osfhandle(int(sys.argv[1]), os.O_BINARY | os.O_WRONLY)
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")

    def post(kind: str, value: object = None) -> None:
        data = json.dumps([kind, value], allow_nan=False).encode("ascii") + b"\n"
        if len(data) > 1_048_576:
            message = "マクロの通信データが1 MiBを超えました"
            raise ValueError(message)
        os.write(out, data)

    def receive() -> object:
        data = json.loads(sys.stdin.buffer.readline())
        post("ack")
        return data

    def send(state: dict[str, object]) -> None:
        post("input", state)
        error = receive()
        if error is not None:
            raise ValueError(error)

    addr = _winapi.MapViewOfFile(int(sys.argv[2]), 4, 0, 0, 0)

    def observe() -> Frame:
        post("observe")
        shape = receive()
        if isinstance(shape, str):
            raise RuntimeError(shape)  # noqa: TRY004 -- the parent reports a capture error.
        if not isinstance(shape, list):
            raise TypeError
        height, width = shape
        data = ctypes.string_at(addr, height * width * 3)
        return Frame(np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3))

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
        post("result", result)
    except BaseException:  # noqa: BLE001 -- SystemExit must report a failed invocation too.
        post("error", traceback.format_exc()[-16384:])


if __name__ == "__main__":
    _main()
