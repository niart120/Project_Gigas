"""Separate macro output from bounded request frames on MXC's standard pipes."""

import asyncio
import json
import queue
import struct
import threading
from typing import TYPE_CHECKING

import cv2

from gigas.game_io.observation import ObservationError, resized_bgr
from gigas.macro._mxc import Process

if TYPE_CHECKING:
    from pathlib import Path

    from gigas.game_io.capture.models import Frame
    from gigas.game_io.observation import ObservationResolution

_LIMIT = 1_048_576
_OUTPUT = 16384
IPC_TIMEOUT = 5.0


class ProtocolError(RuntimeError):
    """The worker failed to complete the private protocol."""


class _Tail:
    def __init__(self) -> None:
        self._data = bytearray()
        self._lock = threading.Lock()
        self._truncated = False

    def append(self, data: bytes) -> None:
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


class Worker:
    def __init__(self, project: "Path") -> None:
        self.stdout, self.stderr = _Tail(), _Tail()
        self._requests: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
        self._closed = False
        self._lock = threading.Lock()
        self._process = Process(project)
        self._readers = [
            threading.Thread(target=fn, daemon=True) for fn in (self._receive, self._errors)
        ]
        try:
            for thread in self._readers:
                thread.start()
        except BaseException:
            self.close()
            raise

    def _errors(self) -> None:
        while data := self._process.read(stderr=True):
            self.stderr.append(data)

    def _receive(self) -> None:
        pending = bytearray()
        try:
            while data := self._process.read():
                pending.extend(data)
                while len(pending) >= 5:
                    kind, n = struct.unpack_from(">cI", pending)
                    if kind not in (b"L", b"Q") or n > _LIMIT:
                        return
                    if len(pending) < 5 + n:
                        break
                    body = bytes(pending[5 : 5 + n])
                    del pending[: 5 + n]
                    if kind == b"L":
                        self.stdout.append(body)
                    else:
                        self._requests.put_nowait(body)
        except queue.Full:
            return
        finally:
            if self._requests.full():
                self._requests.get_nowait()
            self._requests.put_nowait(None)

    def _publish(self, frame: "Frame", resolution: "ObservationResolution") -> None:
        pixels = resized_bgr(frame, resolution)
        self._write(json.dumps(pixels.shape[:2]).encode() + b"\n", pixels.tobytes())

    async def publish(self, frame: "Frame", resolution: "ObservationResolution") -> bool:
        async with asyncio.timeout(IPC_TIMEOUT):
            try:
                await asyncio.to_thread(self._publish, frame, resolution)
            except (ObservationError, cv2.error) as error:
                await self.reply(str(error))
                return False
            return True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._process.stop()
        finally:
            for thread in self._readers:
                if thread.ident is not None:
                    thread.join()
            # Cancellation cannot interrupt a worker thread in mxc_stream_write.
            with self._lock:
                self._process.free()

    def _read(self) -> tuple[str, object]:
        data = self._requests.get()
        if data is None:
            message = "マクロとの通信が切断されました"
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

    def _write(self, data: bytes, pixels: bytes | None = None) -> None:
        with self._lock:
            if self._closed:
                raise ProtocolError
            self._process.write(data)
            if pixels is not None:
                self._process.write(pixels)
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
