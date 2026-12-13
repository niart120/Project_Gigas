"""Build explicit Windows ProcessContainer policy for the installed interpreter."""

import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path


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


def require_supported(report: object) -> None:
    if (
        not isinstance(report, dict)
        or report.get("tier") != "base-container"
        or report.get("needsDaclAugmentation") is not False
    ):
        message = "このWindows環境ではACLを変更せずにMXCを利用できません"
        raise OSError(message)


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        message = f"マクロの実行に必要な環境変数 {name} が設定されていません"
        raise OSError(message)
    return value


def policy(project: Path) -> bytes:
    base = Path(sys.base_prefix).resolve()
    sdk = Path(__file__).resolve().parent
    libs = Path(sysconfig.get_path("purelib")).resolve()
    protected = [
        base,
        Path(sys.prefix).resolve(),
        sdk,
        (Path(_required_env("LOCALAPPDATA")) / "GIGAS").resolve(),
    ]
    if (
        not project.is_absolute()
        or project == project.parent
        or project.drive.startswith("\\\\")
        or project.resolve(strict=True) != project
        or not project.is_dir()
        or Path(_required_env("USERPROFILE")).resolve().is_relative_to(project)
        or any(root.is_relative_to(project) or project.is_relative_to(root) for root in protected)
    ):
        message = "独立したローカルのプロジェクトフォルダーが必要です"
        raise PermissionError(message)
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
                "attr",
                "attrs",
                "requests",
                "urllib3",
                "charset_normalizer",
                "idna",
                "certifi",
                "packaging",
                "flatbuffers",
                "google/protobuf",
                "colorama",
                "six.py",
            ]
        )

    argv = [str(base / "python.exe"), "-ISBu", str(sdk / "_worker.py"), str(libs)]
    env = [f"{key}={_required_env(key)}" for key in ("SystemRoot", "WINDIR", "SystemDrive")]
    env.append(f"LOCALAPPDATA={project}")
    return json.dumps(
        {
            "version": "1.0.0",
            "containment": "processcontainer",
            "process": {"commandLine": subprocess.list2cmdline(argv), "cwd": str(sdk), "env": env},
            "filesystem": {
                "readwritePaths": [str(project)],
                "readonlyPaths": [
                    str(base),
                    str(sdk),
                    *(str(libs / name) for name in modules if (libs / name).exists()),
                ],
            },
            "network": {
                "egress": {"default": "deny"},
                "ingress": {"default": "deny", "hostLoopback": "deny"},
            },
            # OpenCV needs Win32k during DLL initialization.
            "ui": {"disable": False, "clipboard": "none", "injection": False},
            "processContainer": {
                "filesystem": {"enumeratePaths": [str(libs)]},
                "ui": {
                    "isolation": "container",
                    "desktopSystemControl": False,
                    "systemSettings": "none",
                    "ime": False,
                },
            },
        }
    ).encode()
