import json
from pathlib import Path

import pytest

from gigas.macro._runtime import policy, require_supported


def test_policy_only_grants_project_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIGAS_TEST_SECRET", "secret")
    config = json.loads(policy(tmp_path))
    assert config["filesystem"]["readwritePaths"] == [str(tmp_path)]
    assert config["network"]["egress"]["default"] == "deny"
    assert not config["ui"]["injection"]
    assert not config["processContainer"]["ui"]["desktopSystemControl"]
    assert not any(v.startswith("GIGAS_TEST_SECRET=") for v in config["process"]["env"])
    assert config["process"]["cwd"] != str(tmp_path)


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"tier": "base-container"},
        {"tier": "base-container", "needsDaclAugmentation": True},
        {"tier": "appcontainer-dacl", "needsDaclAugmentation": False},
    ],
)
def test_mxc_unavailable_never_uses_legacy_mode(report: dict) -> None:
    with pytest.raises(OSError, match="MXC"):
        require_supported(report)
