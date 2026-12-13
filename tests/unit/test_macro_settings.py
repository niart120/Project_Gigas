from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from gigas.app.settings_worker import SettingsIO, SettingsWorker
from gigas.storage.settings import load_settings, save_settings

if TYPE_CHECKING:
    from gigas.app.settings_worker import OperationResult


def test_macro_consent_stays_with_one_project_and_root(tmp_path: Path) -> None:
    path = tmp_path / "settings.toml"
    project = tmp_path / "work"
    initial = load_settings(path)
    assert not initial.macros.allows("p", project)
    consent = initial.macros.with_permission("p", project)
    save_settings(path, replace(initial, macros=replace(consent, resolution="640x360")))
    current = load_settings(path)
    assert current.macros.resolution == "640x360"
    assert current.macros.allows("p", project)
    assert not current.macros.allows(None, project)
    assert not current.macros.allows("p", tmp_path)
    assert not current.macros.allows("new", project)
    save_settings(path, replace(current, macros=current.macros.with_permission("p", None)))
    assert load_settings(path).macros.projects == ()


def test_unavailable_folder_preserves_permission_until_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(_folder: Path) -> bytes:
        raise FileNotFoundError

    monkeypatch.setattr("gigas.app.settings_worker.probe", unavailable)
    path = tmp_path / "settings.toml"
    folder = tmp_path / "offline"
    initial = load_settings(path)
    save_settings(path, replace(initial, macros=initial.macros.with_permission("p", folder)))
    worker = SettingsWorker(path, SettingsIO())
    results: list[OperationResult] = []
    worker.completed.connect(results.append)
    worker.perform("load", None)
    saved = results[-1].settings
    assert saved is not None
    assert saved.macros.allows("p", folder)
    worker.perform("save", replace(saved, preview_fps=15))
    assert not results[-1].error
    assert load_settings(path).macros.allows("p", folder)
    worker.perform("save", replace(saved, macros=saved.macros.with_permission("p", None)))
    assert not results[-1].error
    assert not load_settings(path).macros.projects
