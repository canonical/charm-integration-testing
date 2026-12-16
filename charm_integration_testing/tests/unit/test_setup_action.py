# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
ACTION = ROOT / "actions/setup/action.yaml"


def _configure_paths(tmp_path: Path, **variables: str) -> subprocess.CompletedProcess[str]:
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    script = next(step["run"] for step in action["runs"]["steps"] if step.get("id") == "paths")
    environment = os.environ | {
        "ACTION_PATH": str(ACTION.parent),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_ENV": str(tmp_path / "env"),
    }
    environment.pop("VALIDATORS_PATH", None)
    environment.pop("CHARM_OVERRIDES_PATH", None)
    environment.update(variables)
    return subprocess.run(["bash", "-eu", "-c", script], env=environment, capture_output=True, text=True, check=False)


def test_setup_action_exports_its_own_root_and_preserves_overrides(tmp_path: Path) -> None:
    result = _configure_paths(tmp_path, VALIDATORS_PATH="/custom/validators", CHARM_OVERRIDES_PATH="")

    assert result.returncode == 0
    assert f"root={ROOT}\n" in (tmp_path / "output").read_text(encoding="utf-8")
    content = (tmp_path / "env").read_text(encoding="utf-8")
    assert f"CHARM_QA_ROOT={ROOT}\n" in content
    assert "VALIDATORS_PATH=/custom/validators\n" in content
    assert "CHARM_OVERRIDES_PATH=\n" in content


def test_setup_action_defaults_reference_its_own_files(tmp_path: Path) -> None:
    result = _configure_paths(tmp_path)

    assert result.returncode == 0
    content = (tmp_path / "env").read_text(encoding="utf-8")
    assert f"VALIDATORS_PATH={ROOT}/validators\n" in content
    assert f"CHARM_OVERRIDES_PATH={ROOT}/static/charm-overrides\n" in content


def test_setup_action_rejects_multiline_environment_values(tmp_path: Path) -> None:
    result = _configure_paths(tmp_path, VALIDATORS_PATH="/valid\nINJECTED=value")

    assert result.returncode != 0
    assert "line breaks" in result.stdout
    assert not (tmp_path / "env").exists()
