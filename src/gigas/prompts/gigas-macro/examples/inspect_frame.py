"""Inspect the macro frame without sending input."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gigas.macro._sdk import Game


def run(game: "Game") -> dict[str, object]:
    """Read the latest frame once.

    Args:
        game: Game interface supplied by GIGAS.

    Returns:
        Image dimensions and the center pixel in BGR order.
    """
    image = game.observe().bgr
    height, width = image.shape[:2]
    return {
        "width": width,
        "height": height,
        "center_bgr": image[height // 2, width // 2].tolist(),
    }
