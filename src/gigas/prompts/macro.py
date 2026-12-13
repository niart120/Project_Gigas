"""Install only GIGAS-owned skill assets into the application's dedicated home."""

from importlib.resources import files
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from pathlib import Path

SKILL_PATH = "skills/gigas-macro/SKILL.md"
ASSETS = (
    "references/api.md",
    "references/runtime.md",
    "examples/inspect_frame.py",
    "examples/press_if_match.py",
    "SKILL.md",
)


def install_skill(home: "Path") -> None:
    """Refresh bundled files atomically, preserving unrelated skills and config."""
    root = home / SKILL_PATH
    source = files("gigas.prompts").joinpath("gigas-macro")
    for name in ASSETS:
        target = root.parent / name
        data = source.joinpath(*name.split("/")).read_bytes()
        if target.is_file() and target.read_bytes() == data:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            temp.write_bytes(data)
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
