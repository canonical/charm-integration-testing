# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
import test_suite
from pydantic import ValidationError
from test_suite.fixtures.run_spec import RunSpec

pytest_plugins = ["pytester"]

_SUITE = Path(test_suite.__file__).parent
_EXAMPLE = _SUITE.parents[1] / "docs" / "reference" / "run-spec.example.yaml"

_SPEC = """
model_topology: {topology}
target:
  charm: postgresql-k8s
  application: postgresql
  endpoint: database
  revision: 468
neighbor:
  charm: data-integrator
  application: data-integrator
  endpoint: postgresql
tests:
  - {test}
"""


def _collect(
    tmp_path: Path,
    *args: str,
    topology: str = "single-model",
    test: str = "test_deploy",
    spec_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[str]:
    spec = tmp_path / "spec.yaml"
    spec.write_bytes(spec_bytes or _SPEC.format(topology=topology, test=test).encode())
    return subprocess.run(
        [sys.executable, "-m", "pytest", _SUITE.name, "--collect-only", "-q", "--run-spec", str(spec), *args],
        cwd=_SUITE.parent,
        capture_output=True,
        text=True,
        check=False,
    )


def test_documented_example_is_valid() -> None:
    spec = RunSpec.from_file(_EXAMPLE)

    assert spec.target.charm == "postgresql-k8s"


def test_task_accepts_run_spec() -> None:
    root = _SUITE.parents[1]
    result = subprocess.run(
        [
            "bash",
            str(root / "scripts" / "run-tests.sh"),
            "--collect-only",
            "-q",
            "--run-spec",
            str(root / "docs" / "how-to" / "local-clouds-run-spec.yaml"),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_deploy.py::test_deploy" in result.stdout
    assert "test_deploy_target_old_revision.py" not in result.stdout


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"target": {"charm": "a", "application": "a"}, "version": 1}, id="unknown-field"),
        pytest.param(
            {"model_topology": "cross-model", "target": {"charm": "a", "application": "a", "endpoint": "e"}},
            id="cross-model-without-neighbor",
        ),
        pytest.param(
            {"target": {"charm": "a", "application": "a"}, "neighbor": {"charm": "b", "application": "b"}},
            id="neighbor-without-endpoints",
        ),
        pytest.param({"target": {"charm": "a", "application": "a", "series": 22.04}}, id="unquoted-series"),
        pytest.param({"target": {"charm": "a", "application": "a"}, "tests": ["t", "t"]}, id="duplicate-tests"),
    ],
)
def test_invalid_spec_is_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RunSpec.model_validate(data)


_PROBE = """
import json


def test_probe(request, run_spec, target_charm, target_application, target_revision, same_controller):
    print("PROBE " + json.dumps(
        {
            "topology": run_spec.model_topology,
            "charm": target_charm,
            "application": target_application,
            "revision": target_revision,
            "same_controller": same_controller,
        }
    ))
"""


def _probe(pytester: pytest.Pytester, *args: str) -> dict[str, object]:
    pytester.makeconftest(
        """
        from test_suite.conftest import pytest_addoption, target_charm, target_application, target_revision

        pytest_plugins = ["test_suite.fixtures.controller_spec", "test_suite.fixtures.run_spec"]
        """
    )
    pytester.makepyfile(test_probe=_PROBE)
    result = pytester.runpytest_subprocess("-s", "-q", "-p", "no:cacheprovider", *args)
    result.assert_outcomes(passed=1)
    line = next(line for line in result.outlines if line.startswith("PROBE "))
    return cast(dict[str, object], json.loads(line.removeprefix("PROBE ")))


def test_fixtures_read_the_run_spec(pytester: pytest.Pytester) -> None:
    spec = pytester.path / "spec.yaml"
    spec.write_text(
        _SPEC.format(topology="cross-model", test="test_probe"),
        encoding="utf-8",
    )

    probed = _probe(pytester, "--run-spec", str(spec), "--neighbor-cloud", "n")

    assert probed == {
        "topology": "cross-model",
        "charm": "postgresql-k8s",
        "application": "postgresql",
        "revision": 468,
        "same_controller": True,
    }


def test_deprecated_options_build_a_run_spec(pytester: pytest.Pytester) -> None:
    probed = _probe(
        pytester,
        "--target-charm",
        "postgresql-k8s",
        "--target-application",
        "postgresql",
        "--target-revision",
        "468",
        "--neighbor-cloud",
        "n",
        "-W",
        "ignore::pytest.PytestDeprecationWarning",
    )

    assert probed == {
        "topology": "cross-controller",
        "charm": "postgresql-k8s",
        "application": "postgresql",
        "revision": 468,
        "same_controller": False,
    }


@pytest.mark.parametrize("unset", [(), ("--target-channel", ""), ("--target-revision", "default")])
def test_spec_selects_only_its_tests(tmp_path: Path, unset: tuple[str, ...]) -> None:
    result = _collect(
        tmp_path, "--current-state", "empty_model", "--target-controller", "c", "--target-model", "m", *unset
    )

    assert result.returncode == 0, result.stdout + result.stderr
    planned = [line for line in result.stdout.splitlines() if "::" in line]
    assert planned == ["charm_integration_testing/test_suite/test_deploy.py::test_deploy"]


@pytest.mark.parametrize(
    ("args", "topology", "test", "message"),
    [
        pytest.param(
            ("--target-charm", "other"),
            "single-model",
            "test_deploy",
            "cannot be combined with --target-charm",
            id="conflicting-option",
        ),
        pytest.param((), "single-model", "test_missing", "unknown tests: test_missing", id="unknown-test"),
        pytest.param((), "cross-model", "test_deploy", "requires --neighbor-cloud", id="cmr-without-neighbor-cloud"),
        pytest.param(
            ("--neighbor-cloud", "n"),
            "single-model",
            "test_deploy",
            "requires --neighbor-cloud",
            id="single-model-with-neighbor-cloud",
        ),
    ],
)
def test_invalid_combination_exits(
    tmp_path: Path, args: tuple[str, ...], topology: str, test: str, message: str
) -> None:
    result = _collect(tmp_path, *args, topology=topology, test=test)

    assert result.returncode == 4, result.stdout + result.stderr
    assert message in result.stdout + result.stderr


def test_non_utf8_spec_exits(tmp_path: Path) -> None:
    result = _collect(tmp_path, spec_bytes=b"target: \xff\n")

    assert result.returncode == 4, result.stdout + result.stderr
    assert "Invalid run spec" in result.stdout + result.stderr
