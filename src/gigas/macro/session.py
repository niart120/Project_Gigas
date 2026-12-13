"""Prewarm one restricted worker and consume it exactly once per macro."""

import asyncio
import logging
import math
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING

from gigas.game_io.input.models import InvalidSequenceError, parse_state
from gigas.macro._process import ProtocolError, Worker

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from gigas.game_io.capture.models import Frame
    from gigas.game_io.observation import ObservationResolution
    from gigas.services.input import StateSender

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MacroRequest:
    """One project-relative entry point and its JSON arguments."""

    path: str
    entrypoint: str = "run"
    args: dict[str, object] = field(default_factory=dict)
    timeout_s: float = 300
    debug: bool = False

    def __post_init__(self) -> None:
        """Reject absolute paths, parent components and NTFS alternate streams."""
        p = PureWindowsPath(self.path)
        if (
            not math.isfinite(self.timeout_s)
            or self.timeout_s <= 0
            or isinstance(self.timeout_s, bool)
            or p.anchor
            or ".." in p.parts
            or ":" in self.path
            or p.suffix.lower() != ".py"
            or any(part.endswith((" ", ".")) for part in p.parts)
            or not self.entrypoint.isidentifier()
        ):
            message = "正の有限な実行秒数、プロジェクト内の.py相対パス、関数名が必要です"
            raise ValueError(message)


class MacroSession:
    """Own a private runtime and at most one worker for one authorized endpoint."""

    def __init__(self, project: "Path") -> None:
        """Start preparation in the background without loading project code."""
        self.project = project
        self._next: asyncio.Task[Worker] | None = asyncio.create_task(self._prepare())
        self._closing = False

    async def _prepare(self) -> Worker:
        worker = await asyncio.to_thread(Worker, self.project)
        try:
            await worker.ready()
        except BaseException:
            await asyncio.to_thread(worker.close)
            raise
        return worker

    async def ready(self) -> Worker:
        """Wait for initial imports without transferring ownership to the caller."""
        if self._closing:
            message = "マクロ実行環境を終了しています"
            raise ProtocolError(message)
        if self._next is None:
            self._next = asyncio.create_task(self._prepare())
        try:
            return await asyncio.shield(self._next)
        except Exception:
            # A new request may prepare another restricted process. Never replay this request.
            self._next = None
            raise

    async def recycle(self, worker: Worker) -> None:
        """Reap the used child before allowing another one to start."""
        if self._next is None or self._next.result() is not worker:
            message = "マクロの実行元が一致しません"
            raise RuntimeError(message)
        await asyncio.to_thread(worker.close)
        if not self._closing:
            self._next = asyncio.create_task(self._prepare())

    async def close(self) -> None:
        """Close after input and recycle have drained, including incomplete preparation."""
        self._closing = True
        if self._next is None:
            return
        try:
            worker = await self._next
        except Exception:
            logger.exception("Macro preparation failed")
        else:
            await asyncio.to_thread(worker.close)


@dataclass(slots=True)
class Invocation:
    """Parent-side protocol for one admitted operation, independent of the MCP waiter."""

    session: MacroSession
    request: MacroRequest
    started: float = field(default_factory=lambda: asyncio.get_running_loop().time())
    latest: "Callable[[],Frame|None]" = field(default=lambda: None)
    resolution: "ObservationResolution" = "full_hd"
    observations: int = 0
    observation_failures: int = 0
    worker: Worker | None = None
    reason: str = "interrupted"
    value: object = None
    error: str = ""

    async def drive(self, send: "StateSender") -> None:
        """Run in the input owner's task. Never wait for child teardown on cancellation."""
        expires_at = self.started + self.request.timeout_s
        deadline = asyncio.timeout_at(expires_at)
        try:
            async with deadline:
                self.worker = await self.session.ready()
                await self._serve(self.worker, send, expires_at)
        except TimeoutError as error:
            expired = deadline.expired() or asyncio.get_running_loop().time() >= expires_at
            self.reason = "timeout" if expired else "ipc_timeout"
            self.error = str(error) or (
                "実行期限に達しました" if expired else "マクロの応答がありません"
            )
        except OSError as error:
            self.reason = "startup_error" if self.worker is None else "protocol_error"
            self.error = str(error) or "マクロとの通信が切断されました"
        except (ProtocolError, ValueError, RecursionError) as error:
            self.reason = "protocol_error"
            self.error = str(error)

    async def _serve(self, worker: Worker, send: "StateSender", expires_at: float) -> None:
        loop = asyncio.get_running_loop()
        if loop.time() >= expires_at:
            raise TimeoutError
        await worker.reply(
            {
                "path": self.request.path,
                "project": str(self.session.project),
                "entrypoint": self.request.entrypoint,
                "args": self.request.args,
            }
        )
        while True:
            kind, value = await worker.read()
            # A queued read can resume before the overdue timeout callback runs.
            if loop.time() >= expires_at:
                raise TimeoutError
            if kind == "result":
                self.reason = "completed"
                self.value = value
                return
            if kind == "error" and isinstance(value, str):
                self.reason = "exception"
                self.error = value[-16384:]
                return
            if kind == "observe" and value is None:
                self.observations += 1
                frame = self.latest()
                if frame is None:
                    self.observation_failures += 1
                    await worker.reply("観測できる映像がありません")
                elif not await worker.publish(frame, self.resolution):
                    self.observation_failures += 1
                continue
            if kind != "input":
                message = "未知のマクロ要求です"
                raise ProtocolError(message)
            try:
                await send(parse_state(value))
            except InvalidSequenceError as error:
                await worker.reply(str(error))
            else:
                await worker.reply(None)

    def output(self) -> dict[str, object]:
        """Consume only the stream tails not yet returned for this invocation."""
        return self.worker.output() if self.worker else {}

    async def finish(self) -> None:
        """Collect the worker and its output after input release."""
        if self.worker is not None:
            await self.session.recycle(self.worker)
