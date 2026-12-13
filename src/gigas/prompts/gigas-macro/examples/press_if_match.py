"""Press once if a known prompt appears at the expected position."""

from typing import TYPE_CHECKING

import cv2

if TYPE_CHECKING:
    from gigas.macro._sdk import Button, Game


def run(
    game: "Game", *, template: str, x: int, y: int, button: "Button" = "A", threshold: float = 0.98
) -> str:
    """Match a crop at the current macro resolution.

    Args:
        game: Game interface supplied by GIGAS.
        template: Project-relative path to the reference image.
        x: Left column of the region.
        y: Top row of the region.
        button: Button to press on a match.
        threshold: Minimum correlation. Tune this with known frames.

    Returns:
        "pressed" or the reason input was skipped.
    """
    ref = cv2.imread(template)
    if ref is None or ref.std(axis=(0, 1)).max() < 1:
        return "invalid_template"
    height, width = ref.shape[:2]
    image = game.observe().bgr
    region = image[y : y + height, x : x + width]
    if x < 0 or y < 0 or region.shape != ref.shape:
        return "out_of_bounds"
    score = cv2.matchTemplate(region, ref, cv2.TM_CCOEFF_NORMED)[0, 0]
    if score >= threshold:
        game.press(button, duration_ms=80)
        game.wait(150)
        return "pressed"
    return "no_match"
