# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Check the reproduction gates without provisioning infrastructure."""

import argparse
import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location(
    "reproduce_test", Path(__file__).resolve().parents[3] / "scripts/reproduce_test.py"
)
assert spec is not None and spec.loader is not None
reproduction = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reproduction)


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[argparse.Namespace, dict[str, Any], Mock]:
    checkout = tmp_path / "checkout"
    (checkout / "scripts").mkdir(parents=True)
    (checkout / "scripts/run-tests.sh").touch()
    commit = "a" * 40
    monkeypatch.setattr(reproduction, "git", lambda _, *args: commit if args[0] == "rev-parse" else "")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    target = tmp_path / "target.yaml"
    neighbor = tmp_path / "neighbor.yaml"
    target.write_text("target bundle\n")
    neighbor.write_text("neighbor bundle\n")
    options = {
        "current_state": "no_controller",
        "target_bundle": str(target),
        "neighbor_bundle": str(neighbor),
        "neighbor_cloud": "local-k8s",
        "same_controller": True,
        "target_controller": "local",
        "target_model": "target",
        "neighbor_model": "neighbor",
    }
    preview = {
        "parsed_options": options,
        "scheduled_tests": [{"nodeid": "suite::test_deploy", "fixtures_not_evaluated": []}],
    }
    monkeypatch.setattr(reproduction, "preview_suite", lambda *args: preview)
    runner = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(reproduction.subprocess, "run", runner)
    args = argparse.Namespace(
        checkout=checkout,
        commit=commit,
        runner_args=[],
        mode="original-saved-bundle",
        bundle_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
        neighbor_bundle_sha256=hashlib.sha256(neighbor.read_bytes()).hexdigest(),
        input_file=[],
        execution_id=1,
        difference=[],
        missing=[],
        reviewed_plan=tmp_path / "reviewed.json",
        output_dir=tmp_path / "execution",
        accept_differences=False,
    )
    return args, preview, runner


@pytest.mark.parametrize("side", ["target", "neighbor"])
@pytest.mark.parametrize("change", ["modify", "add", "delete", "symlink"])
def test_metadata_changes_block_execution(case: Any, side: str, change: str) -> None:
    args, preview, runner = case
    directory = args.checkout / "metadata"
    directory.mkdir()
    source = directory / "index.json"
    source.write_text("original")
    preview["parsed_options"][f"{side}_controller_bootstrap_metadata_source"] = "metadata"
    args.reviewed_plan.write_text(json.dumps(reproduction.build_plan(args)))
    if change == "modify":
        source.write_text("changed")
    elif change == "add":
        (directory / "new.json").write_text("added")
    elif change == "delete":
        source.unlink()
    else:
        (directory / "link").symlink_to(source)
    with pytest.raises(ValueError, match="reviewed plan|regular files"):
        reproduction.execute(args)
    runner.assert_not_called()
    assert not args.output_dir.exists()


@pytest.mark.parametrize("side", ["target", "neighbor"])
def test_changed_bundle_blocks_execution_even_with_updated_hash(case: Any, side: str) -> None:
    args, preview, runner = case
    args.reviewed_plan.write_text(json.dumps(reproduction.build_plan(args)))
    bundle = Path(preview["parsed_options"][f"{side}_bundle"])
    bundle.write_text("changed")
    with pytest.raises(ValueError, match="SHA256"):
        reproduction.execute(args)
    setattr(
        args,
        "bundle_sha256" if side == "target" else "neighbor_bundle_sha256",
        hashlib.sha256(bundle.read_bytes()).hexdigest(),
    )
    with pytest.raises(ValueError, match="reviewed plan"):
        reproduction.execute(args)
    runner.assert_not_called()


@pytest.mark.parametrize("obstacle", ["deployment", "existing-output"])
def test_generation_rejects_deployment_or_existing_outputs(case: Any, obstacle: str) -> None:
    args, preview, runner = case
    args.mode = "current-code-generation"
    args.bundle_sha256 = args.neighbor_bundle_sha256 = None
    preview["parsed_options"]["current_state"] = "no_bundle"
    for side in ("target", "neighbor"):
        Path(preview["parsed_options"][f"{side}_bundle"]).unlink()
    if obstacle == "existing-output":
        Path(preview["parsed_options"]["neighbor_bundle"]).write_text("preserved")
        preview["scheduled_tests"][0]["nodeid"] = "suite::test_build_bundle"
    with pytest.raises(ValueError, match="already exists|Generation schedule"):
        reproduction.build_plan(args)
    runner.assert_not_called()


def test_runner_failure_preserves_status_logs_and_both_hashes(case: Any) -> None:
    args, _, runner = case
    args.reviewed_plan.write_text(json.dumps(reproduction.build_plan(args)))

    def fail(*positional: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        kwargs["stdout"].write("original runner failure\n")
        return subprocess.CompletedProcess(positional[0], 7)

    runner.side_effect = fail
    assert reproduction.execute(args) == 7
    runner.assert_called_once()
    receipt = json.loads((args.output_dir / "execution.json").read_text())
    assert receipt["runner_exit_code"] == 7
    for key in ("bundle", "neighbor_bundle"):
        assert receipt[key]["sha256_after"] == receipt[key]["sha256"]
    assert (args.output_dir / "runner.log").read_text() == "original runner failure\n"


@pytest.mark.parametrize("option", ["target_bundle", "neighbor_bundle", "mermaid_output"])
@pytest.mark.parametrize("link_parent", [False, True])
@pytest.mark.parametrize("after_preview", [False, True])
def test_generation_rejects_symlink_outputs(case: Any, option: str, link_parent: bool, after_preview: bool) -> None:
    # GIVEN unused generation outputs and, optionally, a reviewed plan.
    args, preview, runner = case
    args.mode = "current-code-generation"
    args.bundle_sha256 = args.neighbor_bundle_sha256 = None
    options = preview["parsed_options"]
    options["current_state"] = "no_bundle"
    for side in ("target", "neighbor"):
        Path(options[f"{side}_bundle"]).unlink()
    options["mermaid_output"] = "diagram.mmd"
    preview["scheduled_tests"][0]["nodeid"] = "suite::test_build_bundle"
    destination = args.checkout / options[option]
    if link_parent:
        destination = args.checkout / "linked-directory" / destination.name
        options[option] = str(destination)
    plan = reproduction.build_plan(args)
    assert plan["phase"] == "generate"
    assert plan["bundle"]["path"] == str(Path(options["target_bundle"]))
    assert plan["neighbor_bundle"]["path"] == str(Path(options["neighbor_bundle"]))
    if after_preview:
        args.reviewed_plan.write_text(json.dumps(plan))

    # WHEN an output or its parent becomes a dangling symbolic link.
    outside = args.checkout.parent / "outside"
    link = destination.parent if link_parent else destination
    link.symlink_to(outside, target_is_directory=link_parent)

    # THEN reject it before starting the runner or creating execution output.
    with pytest.raises(ValueError, match="symbolic link"):
        if after_preview:
            reproduction.execute(args)
        else:
            reproduction.build_plan(args)
    runner.assert_not_called()
    assert not args.output_dir.exists()
    assert not outside.exists()
