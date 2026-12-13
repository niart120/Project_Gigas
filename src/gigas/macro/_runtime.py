"""Private read-only runtime and disposable Windows desktop for a project session."""

import shutil
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from gigas.macro._access import project_access
from gigas.macro._windows import grant_runtime, identity

if TYPE_CHECKING:
    from collections.abc import Generator


def ocr_available() -> bool:
    """Return whether the optional CPU engine and bundled models are installed."""
    libs = Path(sysconfig.get_path("purelib"))
    return (libs / "onnxruntime").is_dir() and all(
        (libs / "rapidocr" / "models" / name).is_file()
        for name in (
            "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
            "PP-OCRv6_det_small.onnx",
            "PP-OCRv6_rec_small.onnx",
        )
    )


def _stage(dst: Path) -> None:
    base = Path(sys.base_prefix)
    for file in [base / "python.exe", *base.glob("*.dll")]:
        shutil.copyfile(file, dst / file.name)
    for name in ("Lib", "DLLs"):
        shutil.copytree(
            base / name,
            dst / name,
            ignore=shutil.ignore_patterns(
                "site-packages", "__pycache__", "test", "idlelib", "tkinter", "ensurepip"
            ),
        )
    libs = Path(sysconfig.get_path("purelib"))
    modules = ["numpy", "numpy.libs", "cv2"]
    if ocr_available():
        modules.extend(
            [
                "rapidocr",
                "onnxruntime",
                "pyclipper",
                "shapely",
                "shapely.libs",
                "PIL",
                "colorlog",
                "yaml",
                "tqdm",
                "omegaconf",
                "requests",
                "urllib3",
                "charset_normalizer",
                "idna",
                "certifi",
                "packaging",
                "flatbuffers",
                "google/protobuf",
                "colorama",
            ]
        )
        shutil.copyfile(libs / "six.py", dst / "Lib" / "six.py")
    for name in modules:
        shutil.copytree(
            libs / name, dst / "Lib" / name, ignore=shutil.ignore_patterns("__pycache__", "tests")
        )
    for module in ("_worker.py", "_sdk.py"):
        shutil.copyfile(Path(__file__).with_name(module), dst / "Lib" / module)


@contextmanager
def _desktop(sid: bytes) -> "Generator[str]":
    with subprocess.Popen(  # noqa: S603 -- fixed installed module, isolated Python.
        [sys.executable, "-IB", "-m", "gigas.macro._desktop", sid.hex()],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as helper:
        try:
            if helper.stdout is None:
                raise OSError
            name = helper.stdout.readline(1024).decode("ascii").strip()
            if not name or helper.poll() is not None:
                message = "マクロ用デスクトップを作成できません"
                raise OSError(message)
            yield name
        finally:
            if helper.stdin is not None:
                helper.stdin.close()
            try:
                helper.wait(5)
            except subprocess.TimeoutExpired:
                helper.kill()


@dataclass
class Runtime:
    folder: Path
    sid: bytes
    desktop: str
    resources: ExitStack

    @classmethod
    def create(cls, project: Path) -> "Runtime":
        with ExitStack() as stack:
            sid = stack.enter_context(identity())
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="gigas-macro-")))
            grant_runtime(folder, sid)
            desktop = stack.enter_context(_desktop(sid))
            _stage(folder)
            stack.enter_context(project_access(project, sid))
            return cls(folder, sid, desktop, stack.pop_all())
