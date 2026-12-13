"""Synchronous macro API loaded inside the isolated Python process."""

import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    import numpy as np
    from numpy.typing import NDArray

type Button = Literal[
    "A",
    "B",
    "X",
    "Y",
    "L",
    "R",
    "ZL",
    "ZR",
    "HOME",
    "UP",
    "RIGHT",
    "DOWN",
    "LEFT",
    "PLUS",
    "MINUS",
    "LS",
    "RS",
    "CAPTURE",
    "START",
    "SELECT",
]
type Pair = tuple[int, int] | None
type _State = dict[str, object]


def _state(buttons: tuple[Button, ...], left: Pair, right: Pair, touch: Pair) -> _State:
    if not all(isinstance(button, str) for button in buttons):
        message = "ボタン名は1つずつ位置引数に指定してください"
        raise ValueError(message)
    if len(set(buttons)) != len(buttons):
        message = "ボタン名が重複しています"
        raise ValueError(message)
    result: _State = {"buttons": list(buttons)}
    for key, pair in (("left_stick", left), ("right_stick", right), ("touch", touch)):
        if pair is not None:
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or any(type(i) is not int for i in pair)
            ):
                message = f"{key} には整数の組 (x, y) が必要です"
                raise ValueError(message)
            result[key] = {"x": pair[0], "y": pair[1]}
    return result


def _duration(ms: int) -> None:
    if type(ms) is not int or ms <= 0:
        message = "時間は正の整数ミリ秒で指定してください"
        raise ValueError(message)


class Held:
    """One active input scope."""

    def __init__(self, game: "Game") -> None:
        self._game = game

    def set(
        self,
        *buttons: Button,
        left_stick: Pair = None,
        right_stick: Pair = None,
        touch: Pair = None,
    ) -> None:
        """Replace only this scope's inputs, with no intervening release.

        Raises:
            RuntimeError: This scope has ended.
            ValueError: The combined state would be invalid. No change is applied.
        """
        if self not in self._game._layers:
            message = "保持範囲を抜けた後です"
            raise RuntimeError(message)
        self._game._change(self, _state(buttons, left_stick, right_stick, touch))


@dataclass(frozen=True, slots=True)
class Frame:
    """Read-only BGR pixels, independent of subsequent observations."""

    bgr: "NDArray[np.uint8]"


class Game:
    """Input interface supplied to the macro's entry point."""

    def __init__(
        self, send: "Callable[[_State],None]", observe: "Callable[[],Frame]|None" = None
    ) -> None:
        self._send = send
        self._observe = observe
        self._layers: dict[Held, _State] = {}
        self._last: _State = {"buttons": []}

    def observe(self) -> Frame:
        """Copy the latest frame, which can be the same as the last one.

        Raises:
            RuntimeError: No valid frame is currently available.
        """
        if self._observe is None:
            message = "映像がありません"
            raise RuntimeError(message)
        return self._observe()

    def _change(self, held: Held, value: _State | None) -> None:
        layers = self._layers.copy()
        if value is None:
            del layers[held]
        else:
            layers[held] = value
        buttons: dict[str, None] = {}
        combined: _State = {}
        for layer in layers.values():
            for name, axes in layer.items():
                if name == "buttons" and isinstance(axes, list):
                    buttons.update(dict.fromkeys(axes))
                elif name in combined:
                    message = f"{name} は同時に指定できません"
                    raise ValueError(message)
                else:
                    combined[name] = axes
        combined["buttons"] = list(buttons)
        if combined != self._last:
            self._send(combined)
            self._last = combined
        self._layers = layers

    @contextmanager
    def hold(
        self,
        *buttons: Button,
        left_stick: Pair = None,
        right_stick: Pair = None,
        touch: Pair = None,
    ) -> "Generator[Held]":
        """Keep inputs active until the scope exits, including exceptional exits.

        Yields:
            A scope whose set() updates only its own inputs.
        """
        held = Held(self)
        self._change(held, _state(buttons, left_stick, right_stick, touch))
        try:
            yield held
        finally:
            self._change(held, None)

    def press(
        self,
        *buttons: Button,
        duration_ms: int = 100,
        left_stick: Pair = None,
        right_stick: Pair = None,
        touch: Pair = None,
    ) -> None:
        """Add inputs for 100 ms by default, then restore the prior state without waiting."""
        _duration(duration_ms)
        if (
            not buttons
            and left_stick in (None, (0, 0))
            and right_stick in (None, (0, 0))
            and touch is None
        ):
            message = "押下する入力が必要です"
            raise ValueError(message)
        with self.hold(*buttons, left_stick=left_stick, right_stick=right_stick, touch=touch):
            self.wait(duration_ms)

    def wait(self, duration_ms: int) -> None:
        """Wait for a positive integer number of milliseconds without changing input."""
        _duration(duration_ms)
        while duration_ms:
            chunk = min(duration_ms, 3_600_000)
            time.sleep(chunk / 1000)
            duration_ms -= chunk
