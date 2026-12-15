# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import subprocess
import sys
from pathlib import Path
from typing import cast
from xml.etree import ElementTree

import pytest
import test_suite
import yaml
from pydantic import ValidationError
from test_suite.fixtures.run_spec import RunSpec, from_extras, to_extras
from test_suite.fixtures.run_spec.extras import TEST_SUITE_NAME, TEST_SUITE_PROPERTY

pytest_plugins = ["pytester"]

_SUITE = Path(test_suite.__file__).parent
_EXAMPLE = _SUITE.parents[1] / "docs" / "reference" / "run-spec.example.yaml"

_SPEC = """
topology: {topology}
target:
  charm: postgresql-k8s
  application: postgresql
  endpoint: database
neighbor:
  charm: data-integrator
  application: data-integrator
  endpoint: postgresql
tests:
  - {test}
"""


_EXISTING = ("--current-state", "empty_model", "--target-controller", "c", "--target-model", "m")


def _collect(
    tmp_path: Path,
    *args: str,
    topology: str = "single-model",
    test: str = "test_deploy",
    spec_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[str]:
    spec = tmp_path / "spec.yaml"
    spec.write_bytes(spec_bytes or _SPEC.format(topology=topology, test=test).encode())
    return _collect_args(tmp_path, "--spec", str(spec), *args)


def _collect_args(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", _SUITE.name, "--collect-only", "-q", *_EXISTING, *args],
        cwd=_SUITE.parent,
        capture_output=True,
        text=True,
        check=False,
    )


def test_documented_example_is_valid() -> None:
    spec = RunSpec.from_file(_EXAMPLE)

    assert spec.target.charm == "postgresql-k8s"
    assert from_extras(to_extras(spec)) == spec


def test_application_defaults() -> None:
    spec = RunSpec.model_validate({"target": {"charm": "a"}, "neighbor": {"charm": "a"}})

    assert (spec.target_application, spec.neighbor_application) == ("a", "a-neighbor")


def test_extras_round_trip_a_minimal_spec() -> None:
    minimal = RunSpec.model_validate({"target": {"charm": "postgresql-k8s"}})

    assert to_extras(minimal) == {
        TEST_SUITE_PROPERTY: [TEST_SUITE_NAME],
        "charm_qa:spec:topology": ["single-model"],
        "charm_qa:spec:target.charm": ["postgresql-k8s"],
    }
    assert from_extras(to_extras(minimal)) == minimal


def test_extras_round_trip_a_full_spec() -> None:
    full = RunSpec.model_validate(
        {
            "topology": "cross-model",
            "target": {
                "charm": "postgresql-k8s",
                "application": "pg-primary",
                "channel": "14/stable",
                "revision": 468,
                "arch": "amd64",
                "juju": "3.6/stable",
                "base": "ubuntu@22.04",
                "s3-api": True,
                "k8s-api": True,
                "endpoint": "database",
                "role": "provider",
                "interface": "postgresql_client",
            },
            "neighbor": {
                "charm": "data-integrator",
                "application": "app-client",
                "channel": "latest/edge",
                "revision": 41,
                "lxd-api": True,
                "endpoint": "postgresql",
            },
            "tests": ["test_deploy", "test_backup"],
        }
    )

    extras = to_extras(full)

    assert {key: value for key, value in extras.items() if key.endswith("-api")} == {
        "charm_qa:spec:target.k8s-api": ["true"],
        "charm_qa:spec:target.s3-api": ["true"],
        "charm_qa:spec:neighbor.lxd-api": ["true"],
    }
    assert extras["charm_qa:spec:target.application"] == ["pg-primary"]
    assert extras["charm_qa:spec:neighbor.revision"] == ["41"]
    assert extras["charm_qa:spec:tests"] == ["test_backup", "test_deploy"]
    # Identical repeats and unrelated reporter keys are ignored.
    noisy = {**extras, "charm_qa:failure:charm:postgresql-k8s:status": ["blocked"]}
    noisy["charm_qa:spec:target.charm"] = ["postgresql-k8s", "postgresql-k8s"]
    assert from_extras(noisy) == full.model_copy(update={"tests": ["test_backup", "test_deploy"]})


def test_unset_capabilities_stay_dont_care_through_extras() -> None:
    spec = RunSpec.model_validate({"target": {"charm": "a", "k8s-api": True, "s3-api": None}})

    extras = to_extras(spec)
    reconstructed = from_extras(extras)

    assert "charm_qa:spec:target.s3-api" not in extras
    assert reconstructed.target.s3_api is None and reconstructed.target.k8s_api is True
    assert reconstructed == spec


def _extras(**extra: list[str]) -> dict[str, list[str]]:
    return {
        TEST_SUITE_PROPERTY: [TEST_SUITE_NAME],
        "charm_qa:spec:topology": ["single-model"],
        "charm_qa:spec:target.charm": ["a"],
        **{f"charm_qa:spec:{key.replace('__', '.').replace('_', '-')}": value for key, value in extra.items()},
    }


@pytest.mark.parametrize(
    ("extras", "message"),
    [
        pytest.param({}, "charm_qa:test_suite must equal", id="missing-test-suite"),
        pytest.param({TEST_SUITE_PROPERTY: ["charmcraft-spread"]}, "charm_qa:test_suite must equal", id="wrong-suite"),
        pytest.param({**_extras(), "charm_qa:spec:unknown": ["x"]}, "unknown charm_qa:spec:", id="unknown-property"),
        pytest.param(
            {**_extras(), "charm_qa:spec:target.charm.extra": ["x"]}, "unknown charm_qa:spec:", id="path-below-a-field"
        ),
        pytest.param({**_extras(), "charm_qa:spec:target": ["x"]}, "unknown charm_qa:spec:", id="role-as-a-value"),
        pytest.param({**_extras(), "charm_qa:spec:version": ["1"]}, "unknown charm_qa:spec:", id="unrecorded-version"),
        pytest.param(_extras(target__charm=["a", "b"]), "single value", id="conflicting-scalar"),
        pytest.param(_extras(target__k8s_api=["false"]), "must be 'true'", id="false-flag"),
        pytest.param(_extras(target__k8s_api=["true", "false"]), "single value", id="conflicting-flag"),
        pytest.param(_extras(target__features=["k8s-api"]), "unknown charm_qa:spec:", id="legacy-features-list"),
        pytest.param(_extras(target__revision=["0"]), "positive integer", id="non-positive-revision"),
        pytest.param(
            {k: v for k, v in _extras().items() if k != "charm_qa:spec:topology"}, "missing required", id="no-topology"
        ),
    ],
)
def test_invalid_extras_are_rejected(extras: dict[str, list[str]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        from_extras(extras)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"target": {"charm": "a", "endpoint": "e"}}, id="target-endpoint-without-neighbor"),
        pytest.param({"model_topology": "single-model", "target": {"charm": "a"}}, id="renamed-field"),
        pytest.param(
            {"topology": "cross-model", "target": {"charm": "a", "endpoint": "e"}}, id="cross-model-without-neighbor"
        ),
        pytest.param(
            {"target": {"charm": "a"}, "neighbor": {"charm": "b", "lxd-api": True}},
            id="single-model-neighbor-capability",
        ),
        pytest.param({"target": {"charm": "a"}, "neighbor": {"charm": "a", "application": "a"}}, id="same-application"),
        pytest.param({"target": {"charm": "a", "base": 22.04}}, id="unquoted-base"),
        pytest.param({"target": {"charm": "a", "base": "22.04"}}, id="base-without-os"),
        pytest.param({"target": {"charm": "a", "k8s-api": True, "lxd-api": True}}, id="two-substrates"),
        pytest.param({"target": {"charm": "a", "k8s-api": False}}, id="false-flag"),
        pytest.param({"target": {"charm": "a", "features": ["k8s-api"]}}, id="legacy-features-list"),
        pytest.param({"target": {"charm": "a", "juju": "stable"}}, id="juju-without-track"),
        pytest.param({"target": {"charm": "a"}, "tests": ["t", "t"]}, id="duplicate-tests"),
        pytest.param({"target": {"charm": "a", "revision": 0}}, id="zero-revision"),
    ],
)
def test_invalid_spec_is_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RunSpec.model_validate(data)


_PROBE = """
import inspect
import json


def test_probe(request, run_spec, target_charm, target_application, target_revision, same_controller):
    print("PROBE " + json.dumps(
        {
            "topology": run_spec.topology,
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

        pytest_plugins = ["test_suite.fixtures.controller_spec", "test_suite.fixtures.run_spec.plugin"]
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
        _SPEC.format(topology="cross-model", test="test_probe").replace(
            "  endpoint: database\n", "  endpoint: database\n  revision: 468\n"
        ),
        encoding="utf-8",
    )

    probed = _probe(pytester, "--spec", str(spec), "--neighbor-cloud", "n")

    assert probed == {
        "topology": "cross-model",
        "charm": "postgresql-k8s",
        "application": "postgresql",
        "revision": 468,
        "same_controller": True,
    }


@pytest.mark.parametrize(
    ("target", "neighbor", "expected_target", "expected_neighbor"),
    [
        ("k8s-api", "o7k-api", "kubernetes", "machine"),
        ("o7k-api", "k8s-api", "machine", "kubernetes"),
        ("lxd-api", "lxd-api", "machine", "machine"),
        (None, None, "machine", "kubernetes"),
    ],
)
def test_legacy_platform_fixtures_use_each_roles_substrate(
    pytester: pytest.Pytester, target: str | None, neighbor: str | None, expected_target: str, expected_neighbor: str
) -> None:
    spec = pytester.path / "spec.yaml"
    spec.write_text(
        yaml.safe_dump(
            {
                "topology": "cross-controller",
                "target": {"charm": "a", "endpoint": "e", **({target: True} if target else {})},
                "neighbor": {"charm": "b", "endpoint": "e", **({neighbor: True} if neighbor else {})},
            }
        ),
        encoding="utf-8",
    )
    pytester.makeconftest(
        """
        from test_suite.conftest import pytest_addoption, target_platform, neighbor_platform

        pytest_plugins = ["test_suite.fixtures.controller_spec", "test_suite.fixtures.run_spec.plugin"]
        """
    )
    pytester.makepyfile(
        f"""
        def test_platforms(target_platform, neighbor_platform):
            assert target_platform == {expected_target!r}
            assert neighbor_platform == {expected_neighbor!r}
        """
    )

    result = pytester.runpytest_subprocess(
        "-q",
        "--spec",
        str(spec),
        "--neighbor-cloud",
        "n",
        "--target-platform",
        "machine",
        "--neighbor-platform",
        "kubernetes",
    )

    result.assert_outcomes(passed=1)


def test_empty_neighbor_cloud_builds_a_single_model_spec(pytester: pytest.Pytester) -> None:
    probed = _probe(
        pytester, "--target-charm", "a", "--neighbor-cloud", "", "-W", "ignore::pytest.PytestDeprecationWarning"
    )

    assert probed["topology"] == "single-model"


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


@pytest.mark.parametrize(
    "unset", [(), ("--target-channel", ""), ("--target-revision", "default"), ("--neighbor-cloud", "")]
)
def test_spec_selects_only_its_tests(tmp_path: Path, unset: tuple[str, ...]) -> None:
    result = _collect(tmp_path, *unset)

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
            ("--neighbor-cloud", ""),
            "cross-model",
            "test_deploy",
            "requires --neighbor-cloud",
            id="cmr-with-empty-neighbor-cloud",
        ),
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


@pytest.mark.parametrize(
    "extra",
    [
        "suite_commit: abcdef1",
        "host:\n  arch: amd64",
        "target:\n  charm: a\n  deployment:\n    applications: {}",
        "target:\n  charm: a\n  downgrade_revision: null",
    ],
)
def test_suite_rejects_constraints_it_cannot_enforce(tmp_path: Path, extra: str) -> None:
    text = extra if extra.startswith("target:") else f"target:\n  charm: a\n{extra}"
    result = _collect(tmp_path, spec_bytes=text.encode())

    assert result.returncode == 4
    assert "cannot yet honor" in result.stdout + result.stderr


def test_neighbor_release_pins_cannot_be_ignored_when_resuming(tmp_path: Path) -> None:
    result = _collect(tmp_path, spec_bytes=b"target:\n  charm: a\nneighbor:\n  charm: b\n  revision: 41\n")

    assert result.returncode == 4
    assert "Neighbor release pins require" in result.stdout + result.stderr


def test_target_release_pins_cannot_be_ignored_when_resuming(tmp_path: Path) -> None:
    result = _collect(tmp_path, spec_bytes=b"target:\n  charm: a\n  revision: 41\n")

    assert result.returncode == 4
    assert "Target release constraints require" in result.stdout + result.stderr


def test_suite_rejects_partially_selected_endpoints(tmp_path: Path) -> None:
    result = _collect(tmp_path, spec_bytes=b"target:\n  charm: a\n  endpoint: db\nneighbor:\n  charm: b\n")

    assert result.returncode == 4
    assert "requires target and neighbor endpoints together" in result.stdout + result.stderr


def _write(tmp_path: Path, name: str, content: object) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def test_junit_records_the_spec(tmp_path: Path) -> None:
    data = yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8"))
    for field in ("channel", "revision", "arch", "base"):
        data["target"].pop(field, None)
    spec_path = _write(tmp_path, "spec.yaml", data)
    junit = tmp_path / "junit.xml"

    result = _collect_args(tmp_path, "--spec", str(spec_path), "--junitxml", str(junit))

    assert result.returncode == 0, result.stdout + result.stderr
    properties: dict[str, list[str]] = {}
    for element in ElementTree.parse(junit).iter("property"):
        properties.setdefault(element.get("name", ""), []).append(element.get("value", ""))
    assert from_extras(properties) == RunSpec.from_file(spec_path)


def test_deprecated_options_do_not_emit_spec_properties(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"

    result = _collect_args(
        tmp_path,
        "--target-charm",
        "postgresql-k8s",
        "--junitxml",
        str(junit),
        "-W",
        "ignore::pytest.PytestDeprecationWarning",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    names = [element.get("name", "") for element in ElementTree.parse(junit).iter("property")]
    assert not [name for name in names if name.startswith("charm_qa:")]
