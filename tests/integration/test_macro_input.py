import asyncio
from typing import TYPE_CHECKING, get_args
from unittest.mock import Mock

import pytest

from gigas.game_io.input.config import PROTOCOLS
from gigas.game_io.input.models import InputState, InvalidSequenceError, parse_state
from gigas.macro._process import Worker
from gigas.macro._sdk import Button, Game
from gigas.macro.session import Invocation, MacroRequest, MacroSession
from gigas.services.input import InputService, OperationResult
from tests.integration.test_input_service import Device, press

if TYPE_CHECKING:
    from gigas.services.input import StateSender


def test_button_type_covers_supported_protocols() -> None:
    assert set(get_args(Button.__value__)) == set().union(*(p.buttons for p in PROTOCOLS))


def test_press_defaults_to_100_ms_without_release_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[InputState | float] = []
    game = Game(lambda value: events.append(parse_state(value)))
    monkeypatch.setattr("gigas.macro._sdk.time.sleep", events.append)

    game.press("A")
    game.press(touch=(160, 120))

    assert events == [
        InputState(("A",)),
        0.1,
        InputState(),
        InputState(touch=(160, 120)),
        0.1,
        InputState(),
    ]


def test_hold_and_set_replace_simultaneous_buttons() -> None:
    sent: list[InputState] = []
    game = Game(lambda value: sent.append(parse_state(value)))
    with game.hold("B", "RIGHT") as held:
        held.set("B", "UP")
        held.set()
    assert sent == [InputState(("B", "RIGHT")), InputState(("B", "UP")), InputState()]


def test_invalid_button_arguments_send_nothing() -> None:
    sent: list[InputState] = []
    game = Game(lambda value: sent.append(parse_state(value)))
    with pytest.raises(ValueError, match="ボタン"):
        game.press("A", 100)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="ボタン"):
        game.press(["B", "RIGHT"])  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="重複"):
        game.press("A", "A")
    assert not sent


def test_hold_changes_direction_without_releasing_outer_scope() -> None:
    sent: list[InputState] = []

    def send(value: dict[str, object]) -> None:
        sent.append(parse_state(value))

    game = Game(send)
    with game.hold("B"), game.hold("RIGHT") as direction:
        direction.set("UP")
        with pytest.raises(InvalidSequenceError):
            game.press("DOWN", duration_ms=1)
        game.press("B", "A", duration_ms=1)
    assert [s.buttons for s in sent] == [
        ("B",),
        ("B", "RIGHT"),
        ("B", "UP"),
        ("B", "UP", "A"),
        ("B", "UP"),
        ("B",),
        (),
    ]
    with pytest.raises(RuntimeError):
        direction.set("LEFT")


def test_invalid_state_preserves_scope_and_exception_unwinds() -> None:
    sent: list[InputState] = []

    def send(value: dict[str, object]) -> None:
        sent.append(parse_state(value))

    game = Game(send)
    with game.hold() as held:
        held.set("A")
        held.set("B")
        with pytest.raises(LookupError), game.hold(left_stick=(0, 0), touch=(150, 80)) as nested:  # noqa: PT012
            with pytest.raises(ValueError, match="left_stick"):
                game.press(left_stick=(1, 2), duration_ms=1)
            with pytest.raises(ValueError, match="touch"):
                game.press(touch=(3, 4), duration_ms=1)
            with pytest.raises(InvalidSequenceError):
                nested.set(right_stick=(101, 0))
            with pytest.raises(ValueError, match="ミリ秒"):
                game.press("A", duration_ms=True)
            with pytest.raises(ValueError, match="ミリ秒"):
                game.press("A", duration_ms=0)
            raise LookupError
    assert sent == [
        InputState(("A",)),
        InputState(("B",)),
        InputState(("B",), touch=(150, 80)),
        InputState(("B",)),
        InputState(),
    ]


def test_expired_worker_message_cannot_start_another_press(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        service, device = InputService(), Device()
        await service.connect(device)
        session = Mock(spec=MacroSession)
        session.project = "project"
        worker = Mock(spec=Worker)
        session.ready.return_value = worker
        loop = asyncio.get_running_loop()
        clock = loop.time
        invocation = Invocation(session, MacroRequest("short.py", timeout_s=10))

        async def read() -> tuple[str, object]:
            if worker.read.await_count == 1:
                return "input", {"buttons": ["A"]}
            # Resume from read after the deadline, before the cancellation callback runs.
            monkeypatch.setattr(loop, "time", lambda: clock() + 11)
            return "input", {"buttons": ["B"]}

        worker.read.side_effect = read
        try:
            admission = service.start_macro(invocation.drive)
            assert isinstance(admission, tuple)
            result = await admission[1]
            assert invocation.reason == "timeout"
            assert result.neutral == "sent"
            assert device.calls == ["open", InputState(("A",)), InputState()]
        finally:
            await service.close()

    asyncio.run(scenario())


def test_stop_then_deadline_during_write_releases_after_delivery() -> None:
    async def scenario() -> None:
        writing, release = asyncio.Event(), asyncio.Event()
        deadline = asyncio.timeout(None)

        class DelayedDevice(Device):
            async def send(self, state: InputState) -> None:
                """Complete the press only after both cancellations have arrived."""
                if state.buttons:
                    writing.set()
                    await release.wait()
                await super().send(state)

        async def drive(send: "StateSender") -> None:
            async with deadline:
                await send(InputState(("A",)))

        service, device = InputService(), DelayedDevice()
        await service.connect(device)
        admission = service.start_macro(drive)
        assert isinstance(admission, tuple)
        task = admission[1]
        await writing.wait()
        service.stop_finite()
        deadline.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        release.set()
        result = await task
        assert result.code == "INTERRUPTED"
        assert result.neutral == "sent"
        assert device.calls == ["open", InputState(("A",)), InputState()]
        await service.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["none", "neutral", "send"])
def test_stop_macro_releases_before_reuse(failure: str) -> None:
    async def scenario() -> None:
        service, device = InputService(), Device()
        await service.connect(device)
        a = InputState(("A",))
        device.fail_neutral = failure == "neutral"
        device.fail_send = failure == "send"

        async def drive(send: "StateSender") -> None:
            with pytest.raises(InvalidSequenceError):
                await send(InputState(touch=(0, 0)))
            await send(a)
            await asyncio.Event().wait()

        events: list[tuple[InputState, bool]] = []
        admitted = service.start_macro(drive, lambda s, ok: events.append((s, ok)))
        assert not isinstance(admitted, OperationResult)
        other = service.start_macro(drive)
        assert isinstance(other, OperationResult)
        assert other.code == "BUSY"
        assert service.update_manual(a).code == "BUSY"
        busy = service.start((press(),))
        assert isinstance(busy, OperationResult)
        assert busy.code == "BUSY"
        await asyncio.wait_for(device.pressed.wait(), 1)
        if failure != "send":
            service.stop_finite()
        result = await asyncio.wait_for(admitted[1], 1)
        assert device.calls[:3] == ["open", a, InputState()]
        assert events == [(a, failure != "send"), (InputState(), failure == "none")]
        if failure == "none":
            assert result.code == "INTERRUPTED"
            assert result.neutral == "sent"
            assert service.update_manual(a).code == "OK"
            await service.release_manual()
        else:
            assert result.code == "DEVICE_UNAVAILABLE"
            assert result.neutral == "unconfirmed"
            assert not service.connected
        await service.close()

    asyncio.run(scenario())
