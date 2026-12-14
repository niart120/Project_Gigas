"""Build and smoke test GIGAS in a fresh environment outside the repository."""

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from tarfile import open as open_tar
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
RESOURCE = "gigas/prompts/play.md"

RESOURCE_PROBE = """
import hashlib
import sys
from importlib.resources import files
from pathlib import Path

import gigas
from gigas.prompts.macro import ASSETS, SKILL_PATH, install_skill
from gigas.macro._mxc import _library
from PySide6.QtCore import qVersion

installed = Path(sys.argv[1]).resolve()
origin = Path(gigas.__file__).resolve()
assert Path(sys.prefix).resolve() == installed, sys.prefix
assert origin.is_relative_to(installed), origin
resource = files("gigas.prompts").joinpath("play.md")
assert Path(str(resource)).resolve().is_relative_to(installed), resource
text = resource.read_text(encoding="utf-8")
assert text.strip(), resource
assert hashlib.sha256(text.encode("utf-8")).hexdigest() == sys.argv[2], resource
home=installed.parent / "codex_home"
install_skill(home)
skill=home / SKILL_PATH
assets=[skill.parent / name for name in ASSETS]
before=[asset.read_bytes() for asset in assets]
assert all(before)
for asset in assets:
    asset.write_bytes(b"old")
other=home / "skills" / "unrelated"
other.write_bytes(b"preserved")
install_skill(home)
assert [asset.read_bytes() for asset in assets] == before
assert other.read_bytes() == b"preserved"
_library()
print(f"Installed from {origin} (Python {sys.version.split()[0]}, Qt {qVersion()})")
"""

MACRO_PROBE = r"""
import asyncio
import shutil
from datetime import UTC, datetime
from pathlib import Path
import cv2
import numpy as np
from gigas.game_io.capture.models import Frame
from gigas.macro.session import Invocation, MacroRequest, MacroSession
from gigas.prompts.macro import SKILL_PATH


async def main():
    project=Path.cwd() / 'project'
    project.mkdir()
    sent=[]
    async def send(state):
        sent.append(state.buttons)

    session=MacroSession(project)
    try:
        path=project / 'play.py'
        for fail in (False, True, False):
            await session.ready()
            path.write_text("def run(game):\n    game.press('B', duration_ms=10)\n    " +
                            ("raise ValueError('expected')" if fail else "return 42"))
            invocation=Invocation(session, MacroRequest(path.name, timeout_s=10))
            await invocation.drive(send)
            await invocation.finish()
            if fail:
                assert invocation.reason=='exception' and 'expected' in invocation.error
            else:
                assert invocation.value==42, invocation.error
        assert sent==[('B',),()]*3

        examples = (Path.cwd() / 'codex_home' / SKILL_PATH).parent / 'examples'
        shutil.copytree(examples, project / 'macros')
        pixels = np.zeros((24, 32, 3), dtype=np.uint8)
        pixels[12:16, 16:20] = [20, 60, 90]
        frame = Frame(pixels.tobytes(), 32, 24, 1, 1, datetime.now(UTC), 0)
        assert cv2.imwrite(str(project / 'prompt.png'), pixels[12:20, 16:24])

        async def example(name, **args):
            request = MacroRequest('macros/' + name + '.py', args=args, timeout_s=10)
            call = Invocation(session, request, latest=lambda: frame)
            await call.drive(send)
            await call.finish()
            assert call.reason == 'completed', call.error
            return call.value

        sent.clear()
        info = await example('inspect_frame')
        assert info == {'width': 32, 'height': 24, 'center_bgr': [20, 60, 90]}
        assert await example('press_if_match', template='prompt.png', x=0, y=0) == 'no_match'
        assert not sent
        assert await example('press_if_match', template='prompt.png', x=16, y=12) == 'pressed'
        assert sent == [('A',), ()]
    finally:
        await session.close()

asyncio.run(main())
print('Installed MXC worker: input, exception, recovery and skill examples passed')
"""

APP_PROBE = """
import os
import runpy
import sys
from importlib.metadata import distribution

os.environ["LOCALAPPDATA"] = sys.argv[2]
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMainWindow

shown = []
closed = False

def close_window():
    for window in QApplication.topLevelWidgets():
        if isinstance(window, QMainWindow) and window.isVisible():
            assert not window.sidebar_button.icon().isNull(), "sidebar icon missing"
            shown.append(window)
            window.close()
            break

original_exec = QApplication.exec

def run_loop():
    global closed
    QTimer.singleShot(0, close_window)
    code = original_exec()
    closed = bool(shown) and not shown[0].isVisible()
    return code

QApplication.exec = staticmethod(run_loop)
entry = sys.argv[1]
del sys.argv[1:]  # Keep the probe's arguments out of the application.
if entry == "module":
    try:
        runpy.run_module("gigas", run_name="__main__")
    except SystemExit as result:
        assert result.code == 0, result.code
else:
    (script,) = distribution("gigas").entry_points.select(group="console_scripts", name="gigas")
    assert script.load()() == 0
assert closed, f"{entry}: no main window completed the Qt close cycle"
print(f"{entry}: main window opened and closed")
"""

CAPTURE_PROBE = """
import multiprocessing
import sys
import time

from gigas.game_io.capture import CaptureService
from gigas.game_io.capture.config import CaptureOptions

if __name__ == "__main__":
    service = CaptureService()
    service.start()
    try:
        # Resolve an impossible DirectShow path; never open a physical device.
        assert service.connect(CaptureOptions("gigas:package-probe-missing-device"))
        deadline = time.monotonic() + 20
        while service.snapshot().phase not in ("error", "closed"):
            assert time.monotonic() < deadline, service.snapshot()
            time.sleep(0.02)
        state = service.snapshot()
        assert state.phase == "error", state
        assert state.error == "映像取得元が見つからない", state
    finally:
        service.shutdown()
        service.join(6)
    assert not service.is_alive(), service.snapshot()
    assert not multiprocessing.active_children()
    assert not any(name.startswith("PySide6") for name in sys.modules)
    print("Installed capture worker spawned, rejected missing device, and exited")
"""


def check_resources(sdist: Path, wheel: Path) -> str:
    """Check both archives and return the expected installed text digest."""
    assets = (
        "gigas/prompts/gigas-macro/SKILL.md",
        "gigas/prompts/gigas-macro/references/api.md",
        "gigas/prompts/gigas-macro/references/runtime.md",
        "gigas/prompts/gigas-macro/examples/inspect_frame.py",
        "gigas/prompts/gigas-macro/examples/press_if_match.py",
        "gigas/macro/mxc/mxc_ffi.dll",
        "gigas/macro/mxc/LICENSE.md",
        "gigas/macro/mxc/README.md",
    )
    with ZipFile(wheel) as binary, open_tar(sdist, "r:gz") as source:
        for asset in assets:
            original_bytes = (ROOT / "src" / asset).read_bytes()
            stream = source.extractfile(f"{sdist.name.removesuffix('.tar.gz')}/src/{asset}")
            if (
                not original_bytes
                or not stream
                or stream.read() != original_bytes
                or binary.read(asset) != original_bytes
            ):
                message = f"Missing or inconsistent package asset: {asset}"
                raise ValueError(message)
    with ZipFile(wheel) as archive:
        wheel_text = archive.read(RESOURCE).decode("utf-8")
    with open_tar(sdist, "r:gz") as archive:
        member = f"{sdist.name.removesuffix('.tar.gz')}/src/{RESOURCE}"
        stream = archive.extractfile(member)
        if stream is None:
            message = f"Expected a file in the sdist: {member}"
            raise ValueError(message)
        sdist_text = stream.read().decode("utf-8")
    original = (ROOT / "src" / RESOURCE).read_bytes().decode("utf-8")
    if not original.strip() or original != wheel_text or original != sdist_text:
        message = f"Resource is empty or differs between source and archives: {RESOURCE}"
        raise ValueError(message)
    # importlib.resources.read_text normalizes Windows line endings.
    normalized = original.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def run(command: list[str], cwd: Path, *, timeout: int = 180) -> None:
    """Run a local packaging command with a bounded wait."""
    subprocess.run(command, cwd=cwd, check=True, timeout=timeout)  # noqa: S603 -- local tools


def main() -> None:
    """Build once and check resources and startup from the installed wheel."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--macro", action="store_true", help="Exercise MXC on a supported Windows host"
    )
    options = parser.parse_args()
    with TemporaryDirectory(prefix="gigas-package-") as directory:
        work = Path(directory).resolve()
        if work.is_relative_to(ROOT):
            message = f"Use a temporary directory outside {ROOT}"
            raise ValueError(message)
        artifacts = work / "dist"
        run(["uv", "build", "--out-dir", str(artifacts)], ROOT)
        (sdist,) = artifacts.glob("*.tar.gz")
        (wheel,) = artifacts.glob("*.whl")
        digest = check_resources(sdist, wheel)

        venv = work / "venv"
        run(["uv", "venv", "--python", sys.executable, str(venv)], work)
        python = str(venv / "Scripts" / "python.exe")
        run(["uv", "pip", "install", "--python", python, "--link-mode", "copy", str(wheel)], work)
        run([python, "-I", "-c", RESOURCE_PROBE, str(venv), digest], work)
        print(f"Resource verified in {sdist.name} and {wheel.name}", flush=True)  # noqa: T201 -- CLI
        if options.macro:
            run([python, "-I", "-c", MACRO_PROBE], work, timeout=60)
        run([python, "-I", "-c", CAPTURE_PROBE], work, timeout=30)
        for entry in ("module", "script"):
            run(
                [python, "-I", "-c", APP_PROBE, entry, str(work / f"settings-{entry}")],
                work,
                timeout=15,
            )


if __name__ == "__main__":
    main()
