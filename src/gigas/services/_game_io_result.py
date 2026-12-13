"""MCP response images and output delivery shared by sequences and macros."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gigas.game_io.observation import ObservationError

if TYPE_CHECKING:
    from gigas.game_io.observation import Observation
    from gigas.services.observation import ObservationService


@dataclass(slots=True)
class Sample:
    offset_ms: int
    step: int | None = None
    image: "Observation | None" = None

    def metadata(self) -> dict[str, object]:
        return {
            "offset_ms": self.offset_ms,
            "step": self.step,
            "observation_id": self.image.observation_id if self.image else None,
            "captured_at": self.image.captured_at.isoformat() if self.image else None,
        }


@dataclass(slots=True)
class ToolOutcome:
    metadata: dict[str, object]
    image: "Observation | None" = None
    samples: tuple[Sample, ...] = ()
    error: bool = False
    pending: dict[str, object] = field(default_factory=dict)

    def deliver(self) -> "ToolOutcome":
        if not self.pending:
            return self
        result = ToolOutcome(self.metadata | self.pending, self.image, self.samples, self.error)
        self.pending.clear()
        return result


async def try_observe(observations: "ObservationService") -> "Observation | ObservationError":
    try:
        return await observations.observe()
    except ObservationError as error:
        return error
    except Exception as error:  # noqa: BLE001 -- keep input facts on encoder failure.
        return ObservationError("OBSERVATION_ENCODING_ERROR", str(error))
