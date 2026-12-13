from dataclasses import replace
from pathlib import Path

from gigas.storage.settings import load_settings, save_settings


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
