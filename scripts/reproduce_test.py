# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Validate reproduction inputs and optionally run the selected checkout's suite."""

import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import subprocess  # nosec B404
import tempfile
from pathlib import Path
from typing import Any


def git(checkout: Path, *args: str) -> str:
    output = subprocess.check_output(["git", "-C", str(checkout), *args], text=True)  # nosec B603, B607
    return output.strip()


def preview_suite(checkout: Path, runner: Path, runner_args: list[str]) -> dict[str, Any]:
    """Collect with the selected runner; never fall back to this checkout's pytest."""
    with tempfile.TemporaryDirectory(prefix="cit-preview-") as directory:
        output = Path(directory) / "collection.json"
        environment = dict(os.environ)
        environment["CIT_REPRODUCTION_PREVIEW"] = str(output)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["PYTHONPATH"] = os.pathsep.join(
            [str(Path(__file__).resolve().parent), *filter(None, [environment.get("PYTHONPATH")])]
        )
        # Invoke the explicitly selected, trusted runner without a shell.
        result = subprocess.run(  # nosec B603
            [
                str(runner),
                *runner_args,
                "-p",
                "no:cacheprovider",
                "-p",
                "reproduction_pytest",
            ],
            cwd=checkout,
            env=environment,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise ValueError(
                f"Selected runner collection failed (exit {result.returncode}); no execution is permitted.\n"
                f"{result.stdout}\n{result.stderr}"
            )
        if not output.is_file():
            raise ValueError("Selected runner did not produce a pytest collection preview; no execution is permitted")
        report: dict[str, Any] = json.loads(output.read_text())
        if not report["scheduled_tests"]:
            raise ValueError("Selected runner scheduled no tests; choose a nonempty test selection")
        return report


def material_gaps(preview: dict[str, Any], *, generating: bool, validators_configured: bool) -> list[str]:
    """Flag known material inputs, without evaluating or copying fixture defaults."""
    fixtures = {name for test in preview["scheduled_tests"] for name in test["fixtures_not_evaluated"]}
    options = preview["parsed_options"]
    gaps = []
    for name in (
        "target_cloud",
        "target_charm",
        "target_application",
        "target_endpoint",
        "neighbor_charm",
        "neighbor_application",
        "neighbor_endpoint",
    ):
        if name in fixtures and not options.get(name):
            gaps.append(f"{name}: --{name.replace('_', '-')} is unresolved for a selected fixture.")
    if not generating:
        if "target_downgrade_revision" in fixtures and options.get("target_downgrade_revision") in (
            None,
            "",
            "default",
        ):
            gaps.append(
                "target_downgrade_revision: no explicit revision; selected tests may select one or skip at runtime."
            )
        if "validators_path" in fixtures and not validators_configured:
            gaps.append("validators_path: VALIDATORS_PATH is unset; validation availability has not been established.")
    return gaps


def resolve_generation_output(path: Path) -> Path:
    # Check before resolving: dangling links otherwise look like unused paths.
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError(f"Generation output must not use symbolic links: {path}")
    return path.resolve()


def build_plan(args: argparse.Namespace) -> dict[str, Any]:
    checkout = args.checkout.resolve(strict=True)
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        raise ValueError("--commit must be a full commit SHA, not a branch or tag")
    if git(checkout, "rev-parse", "HEAD") != args.commit:
        raise ValueError("Checkout HEAD does not match --commit")
    if git(checkout, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Checkout has tracked modifications or untracked files; use a clean checkout")
    runner = checkout / "scripts/run-tests.sh"
    if not runner.is_file():
        raise ValueError("Selected checkout has no scripts/run-tests.sh")
    git(checkout, "ls-files", "--error-unmatch", "scripts/run-tests.sh")

    runner_args = args.runner_args
    if runner_args[:1] == ["--"]:
        runner_args = runner_args[1:]
    # The selected checkout owns option parsing, including aliases and ini
    # settings. Collection is guarded by the observer and never runs fixtures.
    if os.environ.get("PYTEST_ADDOPTS"):
        raise ValueError("Move PYTEST_ADDOPTS into the explicit suite arguments before previewing")
    if os.environ.get("PYTEST_PLUGINS"):
        raise ValueError("Move PYTEST_PLUGINS into explicit -p suite arguments before previewing")
    preview = preview_suite(checkout, runner, runner_args)
    parsed = preview["parsed_options"]
    if parsed.get("collectonly"):
        raise ValueError(
            "Remove collection-only options from the suite arguments/configuration; the helper previews automatically"
        )

    replay = args.mode == "original-saved-bundle"
    generating = not replay and not args.bundle_sha256
    state = "no_bundle" if generating else "no_controller"
    if parsed.get("current_state") != state:
        raise ValueError(f"{args.mode} requires --current-state {state}")
    cmr = bool(parsed.get("neighbor_cloud"))
    if not cmr and (parsed.get("neighbor_bundle") or args.neighbor_bundle_sha256):
        raise ValueError("A neighbor bundle requires --neighbor-cloud")
    if cmr:
        # Names are otherwise generated by fixtures on each invocation. Pin them
        # across generation and deployment so saved offer URLs remain usable.
        required = ["target_controller", "target_model", "neighbor_model", "neighbor_bundle"]
        if not parsed.get("same_controller"):
            required.append("neighbor_controller")
        for name in required:
            if not parsed.get(name):
                raise ValueError(f"CMR requires explicit --{name.replace('_', '-')}")
        if parsed.get("same_controller") and parsed["target_model"] == parsed["neighbor_model"]:
            raise ValueError("CMR requires distinct target and neighbor models on the shared controller")
    if not parsed.get("target_bundle"):
        raise ValueError("Provide an explicit --target-bundle input or output path")
    bundle = Path(parsed["target_bundle"])
    if not bundle.is_absolute():
        raise ValueError("--target-bundle must be absolute to avoid checkout-relative ambiguity")
    bundle = resolve_generation_output(bundle) if generating else bundle.resolve()
    digest = None
    if not generating:
        if not args.bundle_sha256:
            raise ValueError("Replay requires --bundle-sha256 from the retained original artifact")
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        if digest != args.bundle_sha256:
            raise ValueError("Saved bundle SHA256 does not match --bundle-sha256")
    elif bundle.exists():
        raise ValueError("Generation output already exists; choose a new bundle path")

    neighbor = None
    if cmr:
        path = Path(parsed["neighbor_bundle"])
        if not path.is_absolute():
            raise ValueError("--neighbor-bundle must be absolute")
        path = resolve_generation_output(path) if generating else path.resolve()
        if path == bundle or (path.exists() and bundle.exists() and path.samefile(bundle)):
            raise ValueError("Target and neighbor bundles must use distinct paths")
        neighbor_digest = None
        if generating:
            if args.neighbor_bundle_sha256:
                raise ValueError("Generation cannot use --neighbor-bundle-sha256 without --bundle-sha256")
            if path.exists():
                raise ValueError("Neighbor generation output already exists; choose a new bundle path")
        else:
            if not args.neighbor_bundle_sha256:
                raise ValueError("CMR replay requires --neighbor-bundle-sha256")
            neighbor_digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if neighbor_digest != args.neighbor_bundle_sha256:
                raise ValueError("Neighbor bundle SHA256 does not match --neighbor-bundle-sha256")
        neighbor = {"path": str(path), "role": "output" if generating else "input", "sha256": neighbor_digest}

    files = {}
    for path in args.input_file:
        resolved = path.resolve(strict=True)
        files[str(resolved)] = hashlib.sha256(resolved.read_bytes()).hexdigest()
    # Detect changed exported inputs without recording credential contents.
    environment = {
        name: hashlib.sha256(value.encode()).hexdigest() for name, value in sorted(os.environ.items()) if name != "_"
    }

    # These suite options accept either inline JSON or a file, relative to the
    # selected runner's working directory. Reuse its parsed values (including
    # ini addopts) rather than parsing the command line again.
    metadata_directories = {}
    for side in ("target", "neighbor"):
        for setting in ("model_config", "controller_bootstrap_config", "controller_bootstrap_constraints"):
            value = parsed.get(f"{side}_{setting}")
            if value and not str(value).strip().startswith("{"):
                resolved = (checkout / str(value).strip()).resolve(strict=True)
                files[str(resolved)] = hashlib.sha256(resolved.read_bytes()).hexdigest()
        value = parsed.get(f"{side}_controller_bootstrap_metadata_source")
        if value:
            directory = (checkout / str(value)).resolve(strict=True)
            if not directory.is_dir():
                raise ValueError(f"Bootstrap metadata source must be a directory: {directory}")
            entries = {}
            for path in sorted(directory.rglob("*")):
                if path.is_symlink() or not (path.is_file() or path.is_dir()):
                    raise ValueError(f"Bootstrap metadata must contain only regular files and directories: {path}")
                entries[path.relative_to(directory).as_posix()] = (
                    hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                )
            metadata_directories[str(directory)] = entries
    if generating and any(
        test["nodeid"].rsplit("::", 1)[-1] != "test_build_bundle" for test in preview["scheduled_tests"]
    ):
        raise ValueError("Generation schedule includes tests other than test_build_bundle; deployment is not permitted")
    if (
        generating
        and not parsed.get("mermaid_output")
        and any("bundle_mermaid_output" in test["fixtures_not_evaluated"] for test in preview["scheduled_tests"])
    ):
        raise ValueError("Selected generation test requires --mermaid-output; provide a diagram output path")
    if generating and parsed.get("mermaid_output"):
        diagram = resolve_generation_output(checkout / parsed["mermaid_output"])
        if diagram == bundle or (neighbor is not None and str(diagram) == neighbor["path"]):
            raise ValueError("Mermaid and bundle outputs must use distinct paths")
        if diagram.exists():
            raise ValueError("Mermaid generation output already exists; choose a new diagram path")

    return {
        "status": "plan-only; no tests executed",
        "source_execution": args.execution_id,
        "mode": args.mode,
        "phase": "generate" if generating else "run",
        "checkout": str(checkout),
        "commit": args.commit,
        "bundle": {"path": str(bundle), "role": "output" if generating else "input", "sha256": digest},
        "neighbor_bundle": neighbor,
        "input_files": files,
        "metadata_directories": metadata_directories,
        "environment_fingerprints": environment,
        "suite_preview": preview,
        "material_gaps": material_gaps(
            preview, generating=generating, validators_configured=bool(os.environ.get("VALIDATORS_PATH", "").strip())
        ),
        "reported_environment_differences": args.difference,
        "missing_information": args.missing,
        "not_verified": [
            "Relationship between the supplied execution ID, commit and artifact",
            "Fixture-derived values, bundle completeness, charm and resource availability",
            "Dependency compatibility, credentials and environment readiness",
        ],
        "argv": [str(runner), *runner_args],
        "command": f"cd {shlex.quote(str(checkout))} && {shlex.join([str(runner), *runner_args])}",
    }


def execute(args: argparse.Namespace) -> int:
    # Revalidate at execution time rather than accepting an editable plan as authority.
    plan = build_plan(args)
    reviewed = json.loads(args.reviewed_plan.read_text())
    if reviewed != plan:
        raise ValueError("Inputs differ from the reviewed plan; create and review a new preview")
    gaps = [*plan["material_gaps"], *args.missing, *args.difference]
    if gaps and not args.accept_differences:
        raise ValueError(
            "Resolve the listed gaps or obtain consent before using --accept-differences:\n"
            + "\n".join(f"- {gap}" for gap in gaps)
        )
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    receipt = output / "execution.json"
    plan.update(
        status="running",
        accepted_differences=args.accept_differences,
        started_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    receipt.write_text(json.dumps(plan, indent=2) + "\n")
    code = 1
    try:
        with (output / "runner.log").open("w") as log:
            result = subprocess.run(  # nosec B603
                plan["argv"], cwd=plan["checkout"], stdout=log, stderr=subprocess.STDOUT
            )
        code = result.returncode
        plan.update(status="finished", runner_exit_code=code)
    except KeyboardInterrupt:
        code = 130
        plan.update(status="interrupted")
    except OSError as error:
        plan.update(status="runner-start-failed", error=str(error))
    finally:
        plan["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for entry in (plan["bundle"], plan["neighbor_bundle"]):
            if entry is None:
                continue
            bundle = Path(entry["path"])
            actual_hash = hashlib.sha256(bundle.read_bytes()).hexdigest() if bundle.is_file() else None
            entry["sha256_after"] = actual_hash
            if entry["role"] == "input" and actual_hash != entry["sha256"]:
                plan["status"] = "input-bundle-changed"
                code = 1
            elif plan["phase"] == "generate" and code == 0 and actual_hash is None:
                plan["status"] = "generated-bundle-missing"
                code = 1
        receipt.write_text(json.dumps(plan, indent=2) + "\n")
    print(f"Execution record: {receipt}\nRunner output: {output / 'runner.log'}")
    return code if code >= 0 else 128 - code


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", required=True, choices=("original-saved-bundle", "current-code-generation"))
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--execution-id", required=True, type=int)
    parser.add_argument("--bundle-sha256")
    parser.add_argument("--neighbor-bundle-sha256", help="SHA256 of the neighbor bundle used for CMR replay")
    parser.add_argument("--plan-output", type=Path, help="Save a new preview file for review before execution")
    parser.add_argument("--reviewed-plan", type=Path, help="Previously reviewed preview; required for execution")
    parser.add_argument(
        "--input-file",
        action="append",
        default=[],
        type=Path,
        help="Configuration or credential file to fingerprint without recording contents (repeatable)",
    )
    parser.add_argument(
        "--accept-differences",
        action="store_true",
        help="Record consent to listed differences, missing information and detected material gaps",
    )
    parser.add_argument(
        "--execute", action="store_true", help="Run after reviewing inputs and preparing the environment"
    )
    parser.add_argument("--output-dir", type=Path, help="New directory for execution record and runner output")
    parser.add_argument("--difference", action="append", default=[], help="Known environment difference (repeatable)")
    parser.add_argument("--missing", action="append", default=[], help="Missing original information (repeatable)")
    parser.add_argument("runner_args", nargs=argparse.REMAINDER, help="Existing suite arguments after --")
    args = parser.parse_args()
    if args.execute and (args.output_dir is None or not args.output_dir.is_absolute()):
        parser.error("--execute requires a new absolute --output-dir")
    if args.output_dir and not args.execute:
        parser.error("--output-dir requires --execute")
    if args.execute and (args.reviewed_plan is None or args.plan_output is not None):
        parser.error("--execute requires --reviewed-plan and cannot write --plan-output")
    if not args.execute and (args.reviewed_plan or args.accept_differences):
        parser.error("--reviewed-plan and --accept-differences require --execute")
    try:
        if args.execute:
            raise SystemExit(execute(args))
        plan = build_plan(args)
        if args.plan_output:
            with args.plan_output.open("x") as output:
                output.write(json.dumps(plan, indent=2) + "\n")
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
