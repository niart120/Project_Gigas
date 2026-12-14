import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from gigas import __version__


@pytest.mark.parametrize("argument", ["-h", "--help", "--version", "--ver", "--unknown", "file"])
def test_cli_exits_before_gui(argument: str) -> None:
    probe = """
import sys
sys.modules['gigas.app.bootstrap'] = None
from gigas.app import main
raise SystemExit(main())
"""
    result = subprocess.run(  # noqa: S603 -- fixed local probe
        [sys.executable, "-c", probe, argument],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if argument in {"-h", "--help"}:
        assert result.returncode == 0
        assert "--version" in result.stdout
    elif argument == "--version":
        assert result.returncode == 0
        assert result.stdout.strip() == f"gigas {__version__}"
    else:
        assert result.returncode == 2
        assert argument in result.stderr


@pytest.mark.parametrize("entry", ["module", "script"])
def test_entry_opens_window_and_exits(entry: str, tmp_path: Path) -> None:
    probe = """
import runpy
from importlib.metadata import distribution
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMainWindow

timer = QTimer()
seen = []
def close_window():
    for window in QApplication.topLevelWidgets():
        if isinstance(window, QMainWindow) and window.isVisible():
            timer.stop()
            seen.append(window.windowTitle())
            window.close()
timer.timeout.connect(close_window)
original_exec = QApplication.exec
def run_loop():
    timer.start(10)
    code = original_exec()
    if seen:
        print('GIGAS_WINDOW_CLOSED')
    return code
QApplication.exec = staticmethod(run_loop)
"""
    probe += (
        "runpy.run_module('gigas', run_name='__main__')"
        if entry == "module"
        else "raise SystemExit(next(e for e in distribution('gigas').entry_points "
        "if e.name == 'gigas' and e.group == 'console_scripts').load()())"
    )
    result = subprocess.run(  # noqa: S603 -- fixed local probe and current Python executable
        [sys.executable, "-c", probe],
        env={**os.environ, "LOCALAPPDATA": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    # The module must actually enter Qt; a no-op entry never stops the timer.
    assert "GIGAS_WINDOW_CLOSED" in result.stdout
    logs = list((tmp_path / "GIGAS" / "logs").glob("*/gigas.jsonl"))
    assert len(logs) == 1
    rows = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
    assert rows[0]["event"] == "app.starting"
    assert rows[-1]["event"] == "app.stopped"
    assert not (tmp_path / "GIGAS" / "settings.toml").exists()


@pytest.mark.parametrize("failure", ["path", "before_thread", "io_thread_start", "after_thread"])
def test_startup_failure_is_diagnosed_and_cleaned_up(tmp_path: Path, failure: str) -> None:
    probe = "from gigas.app import main\n"
    if failure != "path":
        probe += """
from gigas.app.shell import ApplicationShell
original_start = ApplicationShell.start
def fail_start(self):
"""
        if failure == "io_thread_start":
            probe += """
    def fail_io_start():
        raise RuntimeError('injected startup failure')
    self.io_thread.start = fail_io_start
"""
        if failure in {"after_thread", "io_thread_start"}:
            probe += "    original_start(self)\n"
        probe += """
    raise RuntimeError('injected startup failure')
ApplicationShell.start = fail_start
"""
    probe += "raise SystemExit(main())"
    env = {**os.environ, "LOCALAPPDATA": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"}
    if failure == "path":
        env.pop("LOCALAPPDATA", None)
    result = subprocess.run(  # noqa: S603 -- fixed local probe and current Python executable
        [sys.executable, "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "QThread: Destroyed" not in result.stderr
    assert ("LOCALAPPDATA" if failure == "path" else "RuntimeError") in result.stderr
    if failure == "path":
        assert list(tmp_path.iterdir()) == []
    else:
        logs = list((tmp_path / "GIGAS" / "logs").glob("*/gigas.jsonl"))
        assert len(logs) == 1
        rows = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
        errors = [row for row in rows if row.get("event") == "app.failed"]
        assert len(errors) == 1
        assert "RuntimeError: injected startup failure" in errors[0]["message"]
        assert rows[-1]["event"] == "app.stopped"
