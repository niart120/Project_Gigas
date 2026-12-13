"""Parent-owned job, one private command pipe pair and bounded stream tails."""

import _winapi
import asyncio
import ctypes
import json
import msvcrt
import os
import threading
from contextlib import ExitStack
from typing import TYPE_CHECKING

import cv2
import win32api
import win32event

from gigas.game_io.observation import ObservationError, resized_bgr
from gigas.macro._windows import launch, make_job

if TYPE_CHECKING:
    from typing import BinaryIO

    from gigas.game_io.capture.models import Frame
    from gigas.game_io.observation import ObservationResolution
    from gigas.macro._runtime import Runtime

_LIMIT = 1_048_576
_OUTPUT = 16384
IPC_TIMEOUT = 5.0


class ProtocolError(RuntimeError):
    """The child did not complete the private protocol."""


class _Tail:
    def __init__(self, pipe: "BinaryIO") -> None:
        self._data = bytearray()
        self._lock = threading.Lock()
        self._truncated = False
        self.thread = threading.Thread(target=self._drain, args=(pipe,), daemon=True)
        self.thread.start()

    def _drain(self, pipe: "BinaryIO") -> None:
        while data := os.read(pipe.fileno(), 32768):
            with self._lock:
                self._data.extend(data)
                if len(self._data) > _OUTPUT:
                    self._truncated = True
                    del self._data[:-_OUTPUT]

    def take(self) -> dict[str, object]:
        with self._lock:
            value = {"text": self._data.decode("utf-8", "replace"), "truncated": self._truncated}
            self._data.clear()
            self._truncated = False
            return value


def _pipe(stack: ExitStack, child: ExitStack, *, write: bool) -> tuple["BinaryIO", int]:
    reader, writer = os.pipe()
    local, remote = (writer, reader) if write else (reader, writer)
    child.callback(os.close, remote)
    pipe = stack.enter_context(os.fdopen(local, "wb" if write else "rb"))
    return pipe, msvcrt.get_osfhandle(remote)


class Worker:
    def __init__(self, runtime: "Runtime") -> None:
        with ExitStack() as stack, ExitStack() as child:
            self._tx, source = _pipe(stack, child, write=True)
            self._rx, response = _pipe(stack, child, write=False)
            stdout, out = _pipe(stack, child, write=False)
            stderr, err = _pipe(stack, child, write=False)
            group = make_job()
            stack.callback(group.Close)
            mapping = _winapi.CreateFileMapping(-1, 0, 4, 0, 3840 * 2160 * 3, "")
            stack.callback(win32api.CloseHandle, mapping)
            self._addr = _winapi.MapViewOfFile(mapping, 2, 0, 0, 0)
            stack.callback(_winapi.UnmapViewOfFile, self._addr)
            self._copy_lock = threading.Lock()
            self._closed = False
            for handle in (source, response, out, err, mapping):
                os.set_handle_inheritable(handle, True)
            argv = [
                str(runtime.folder / "python.exe"),
                "-ISBu",
                "-m",
                "_worker",
                str(response),
                str(mapping),
            ]
            process = launch(
                runtime.sid,
                runtime.folder,
                argv,
                int(group),
                [source, out, err],
                desktop=runtime.desktop,
                handles=[response, mapping],
            )
            stack.callback(win32api.CloseHandle, process)
            self._process = process
            self._group = group
            self.stdout = _Tail(stdout)
            self.stderr = _Tail(stderr)
            self._resources = stack.pop_all()

    def _publish(self, frame: "Frame", resolution: "ObservationResolution") -> tuple[int, int]:
        pixels = resized_bgr(frame, resolution)
        with self._copy_lock:
            if self._closed:
                raise ProtocolError
            ctypes.memmove(self._addr, pixels.ctypes.data, pixels.nbytes)
        return pixels.shape[:2]

    async def publish(self, frame: "Frame", resolution: "ObservationResolution") -> bool:
        async with asyncio.timeout(IPC_TIMEOUT):
            try:
                shape = await asyncio.to_thread(self._publish, frame, resolution)
            except (ObservationError, cv2.error) as error:
                await self.reply(str(error))
                return False
            await self.reply(shape)
            return True

    def close(self) -> None:
        with self._resources:
            self._group.Close()
            with self._copy_lock:
                self._closed = True
            if win32event.WaitForSingleObject(self._process, 5000) != 0:
                message = "マクロの終了を確認できません"
                raise TimeoutError(message)
            self.stdout.thread.join(2)
            self.stderr.thread.join(2)

    def _read(self) -> tuple[str, object]:
        data = self._rx.readline(_LIMIT + 1)
        if len(data) > _LIMIT or not data.endswith(b"\n"):
            message = "マクロとの通信が切断されたか、応答が上限を超えました"
            raise ProtocolError(message)
        payload = json.loads(data)
        if not isinstance(payload, list) or len(payload) != 2 or not isinstance(payload[0], str):
            message = "マクロの応答形式が不正です"
            raise ProtocolError(message)
        # Reject non-finite floats and malformed strings before returning JSON to MCP.
        json.dumps(payload, allow_nan=False, ensure_ascii=False).encode()
        return payload[0], payload[1]

    async def read(self) -> tuple[str, object]:
        return await asyncio.to_thread(self._read)

    async def ready(self) -> None:
        async with asyncio.timeout(30):
            if await self.read() != ("ready", None):
                message = "マクロの初期化に失敗しました"
                raise ProtocolError(message)

    def _write(self, data: bytes) -> None:
        self._tx.write(data)
        self._tx.flush()
        if self._read() != ("ack", None):
            message = "マクロが受信を確認しませんでした"
            raise ProtocolError(message)

    async def reply(self, value: object) -> None:
        data = json.dumps(value, allow_nan=False).encode("ascii") + b"\n"
        if len(data) > _LIMIT:
            message = "マクロの通信データが1 MiBを超えました"
            raise ProtocolError(message)
        async with asyncio.timeout(IPC_TIMEOUT):
            await asyncio.to_thread(self._write, data)

    def output(self) -> dict[str, object]:
        return {"stdout": self.stdout.take(), "stderr": self.stderr.take()}
