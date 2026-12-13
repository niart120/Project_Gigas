"""Track input, observations and results for one admitted macro."""

import asyncio
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Self

from gigas.game_io.observation import ObservationError
from gigas.macro.session import Invocation
from gigas.services._game_io_result import ToolOutcome, try_observe
from gigas.services.input import OperationResult
from gigas.storage.input_events import MacroEvent

if TYPE_CHECKING:
    from gigas.game_io.input.models import InputState
    from gigas.game_io.observation import Observation, ObservationResolution
    from gigas.macro.session import MacroRequest, MacroSession
    from gigas.services.input import InputService
    from gigas.services.observation import ObservationService
    from gigas.services.recording import RecordingService


@dataclass(slots=True)
class MacroRun:
    identifier: str
    input_task: asyncio.Task[OperationResult]
    invocation: Invocation
    observations: "ObservationService"
    recording: "RecordingService"
    completed: int = 0
    _capture: "asyncio.Task[Observation | ObservationError] | None" = None

    @classmethod
    def start(
        cls,
        request: "MacroRequest",
        session: "MacroSession",
        inputs: "InputService",
        observations: "ObservationService",
        recording: "RecordingService",
        resolution: "ObservationResolution | None",
    ) -> Self | ToolOutcome:
        macro = Invocation(
            session,
            request,
            latest=observations.latest,
            resolution=resolution or observations.resolution,
        )

        def trace(state: "InputState", sent: bool) -> None:
            run.completed += 1
            if request.debug:
                recording.submit_input(
                    MacroEvent(run.identifier, "input", {"state": asdict(state), "sent": sent})
                )

        accepted = inputs.start_macro(macro.drive, trace)
        if isinstance(accepted, OperationResult):
            return ToolOutcome(asdict(accepted), error=True)
        run = cls(*accepted, macro, observations, recording)
        recording.submit_input(MacroEvent(run.identifier, "started", asdict(request)))
        return run

    async def _observe_progress(self) -> "Observation | ObservationError":
        image = await try_observe(self.observations)
        if not isinstance(image, ObservationError):
            self.recording.submit_input(
                MacroEvent(
                    self.identifier,
                    "observation",
                    {
                        "observation_id": image.observation_id,
                        "captured_at": image.captured_at.isoformat(),
                    },
                )
            )
        return image

    async def progress(self) -> ToolOutcome:
        metadata: dict[str, object] = {
            "dispatch_id": self.identifier,
            "status": "running",
            "kind": "macro",
            "inputs": self.completed,
            "path": self.invocation.request.path,
            "observations": self.invocation.observations,
        }
        image = None
        if self._capture is not None and not self._capture.done():
            image = ObservationError("BUSY", "観測画像の符号化中です")
        elif not self.input_task.done():
            # The run owns the capture even when the requesting HTTP call goes away.
            self._capture = asyncio.create_task(self._observe_progress())
            image = await asyncio.shield(self._capture)
        metadata.update(self.invocation.output())
        if isinstance(image, ObservationError):
            metadata["observation_error"] = {"code": image.code, "message": str(image)}
            image = None
        return ToolOutcome(metadata, image)

    async def finish(self) -> ToolOutcome:
        macro = self.invocation
        try:
            result = await asyncio.shield(self.input_task)
        except asyncio.CancelledError:
            if not self.input_task.cancelled():
                raise
            result = OperationResult("INTERRUPTED", interrupted=True)
        elapsed_ms = round((asyncio.get_running_loop().time() - macro.started) * 1000)
        if result.code not in {"OK", "INTERRUPTED"} and macro.reason == "interrupted":
            macro.reason = "input_error" if result.code == "DEVICE_UNAVAILABLE" else "runtime_error"
        try:
            await macro.finish()
        except Exception as error:  # noqa: BLE001 -- retain release result on cleanup failure.
            macro.reason = "cleanup_error"
            macro.error = str(error)
        # No new progress capture can start once input_task has finished.
        if self._capture is not None:
            await asyncio.shield(self._capture)
        image = await try_observe(self.observations)
        failed = result.code not in {"OK", "INTERRUPTED"} or macro.reason not in {
            "completed",
            "interrupted",
        }
        metadata = asdict(result)
        metadata.pop("operation_id")
        metadata.update(
            dispatch_id=self.identifier,
            kind="macro",
            path=macro.request.path,
            reason=macro.reason,
            elapsed_ms=elapsed_ms,
            inputs=self.completed,
            value=macro.value,
            observations=macro.observations,
            observation_failures=macro.observation_failures,
            status="failed" if failed else result.status,
        )
        if result.code == "OK" and failed:
            metadata["code"] = "MACRO_" + macro.reason.upper()
        if macro.error:
            metadata["traceback" if macro.reason == "exception" else "error"] = macro.error
        if isinstance(image, ObservationError):
            metadata["observation_error"] = {"code": image.code, "message": str(image)}
            image = None
        self.recording.submit_input(
            MacroEvent(
                self.identifier,
                "finished",
                {
                    **metadata,
                    "observation_id": image.observation_id if image else None,
                },
            )
        )
        return ToolOutcome(metadata, image, error=failed, pending=macro.output())
