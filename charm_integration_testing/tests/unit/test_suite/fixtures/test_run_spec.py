# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import inspect
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from xml.etree import ElementTree

import pytest
import test_suite
import yaml
from pydantic import ValidationError
from test_suite import conftest
from test_suite.fixtures.run_spec import RunSpec, from_extras, to_extras
from test_suite.fixtures.run_spec import plugin as run_spec_fixture
from test_suite.fixtures.run_spec.extras import TEST_SUITE_NAME, TEST_SUITE_PROPERTY
from test_suite.fixtures.run_spec.locked import EnvironmentSpec, LockedRunSpec

pytest_plugins = ["pytester"]

_SUITE = Path(test_suite.__file__).parent
_EXAMPLE = _SUITE.parents[1] / "docs" / "reference" / "run-spec.example.yaml"

_SPEC = """
topology: {topology}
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


def test_plan_only_leaves_test_selection_to_planner() -> None:
    config = cast(pytest.Config, SimpleNamespace(getoption=lambda option, default=False: option == "--plan-only"))
    items = cast(list[pytest.Item], [object(), object()])
    original = items.copy()

    run_spec_fixture.pytest_collection_modifyitems(config, items)

    assert items == original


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
        pytest.param({"target": {"charm": "a"}, "suite_commit": "abcdef1"}, id="plan-only-field"),
        pytest.param({"target": {"charm": "a", "downgrade_revision": 1}}, id="plan-only-target-field"),
        pytest.param({"target": {"charm": "a"}, "neighbor": {"charm": "b", "arch": "amd64"}}, id="plan-only-neighbor"),
        pytest.param({"target": {"charm": "a", "endpoint": "e"}}, id="target-endpoint-without-neighbor"),
        pytest.param({"target": {"charm": "a", "role": "provider"}}, id="role-without-endpoint"),
        pytest.param({"target": {"charm": "a", "interface": "i"}}, id="interface-without-endpoint"),
        pytest.param({"model_topology": "single-model", "target": {"charm": "a"}}, id="renamed-field"),
        pytest.param(
            {"topology": "cross-model", "target": {"charm": "a", "endpoint": "e"}}, id="cross-model-without-neighbor"
        ),
        pytest.param(
            {"target": {"charm": "a", "endpoint": "e"}, "neighbor": {"charm": "b"}}, id="endpoint-on-one-side-only"
        ),
        pytest.param({"target": {"charm": "a", "endpoint": "e"}}, id="target-endpoint-without-neighbor"),
        pytest.param(
            {"topology": "cross-model", "target": {"charm": "a"}, "neighbor": {"charm": "b"}},
            id="cross-model-without-endpoints",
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


def test_single_model_neighbor_without_endpoints_is_valid() -> None:
    spec = RunSpec.model_validate({"target": {"charm": "a"}, "neighbor": {"charm": "b"}})

    assert spec.target.endpoint is None
    assert spec.neighbor is not None and spec.neighbor.endpoint is None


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
        _SPEC.format(topology="cross-model", test="test_probe"),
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


def _plan(**overrides: object) -> dict[str, object]:
    origin = yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8"))
    plan: dict[str, object] = {
        "suite_commit": "abcdef1",
        "origin": origin,
        "tests": origin["tests"],
        "juju": {"channel": "3/stable"},
        "host": {"arch": "amd64", "juju_version": "3.6.1", "juju_revision": 7},
        "target": {
            **origin["target"],
            "downgrade_revision": None,
            "juju_version": "3.6.1",
            "deployment": {"applications": {}},
        },
        "neighbor": {
            **origin["neighbor"],
            "channel": "latest/stable",
            "revision": 3,
            "arch": "amd64",
            "juju": "3/stable",
            "juju_version": "3.6.1",
            "base": "ubuntu@22.04",
            "role": "requirer",
            "interface": "postgresql_client",
        },
    }
    return {**plan, **overrides}


def test_locked_plan_resolves_a_full_suite_origin() -> None:
    origin = {key: value for key, value in cast(dict[str, object], _plan()["origin"]).items() if key != "tests"}

    plan = LockedRunSpec.model_validate(_plan(origin=origin, tests=None))

    assert plan.origin.tests is None


def test_locked_plan_cannot_narrow_a_full_suite_origin() -> None:
    origin = {key: value for key, value in cast(dict[str, object], _plan()["origin"]).items() if key != "tests"}

    with pytest.raises(ValidationError, match="tests differ"):
        LockedRunSpec.model_validate(_plan(origin=origin))


def test_locked_plan_downgrade_revision_skips_legacy_resolution() -> None:
    data = _plan()
    data["target"] = {**cast(dict[str, object], data["target"]), "downgrade_revision": 41}
    plan = LockedRunSpec.model_validate(data)

    class Request:
        def getfixturevalue(self, name: str) -> object:
            assert name == "run_spec", f"unexpected fixture {name}"
            return plan

    downgrade = inspect.unwrap(conftest.target_downgrade_revision)

    assert downgrade(Request()) == 41


def test_locked_null_downgrade_revision_skips_legacy_resolution() -> None:
    plan = LockedRunSpec.model_validate(_plan())

    class Request:
        def getfixturevalue(self, name: str) -> object:
            assert name == "run_spec", f"unexpected fixture {name}"
            return plan

    assert inspect.unwrap(conftest.target_downgrade_revision)(Request()) is None


def test_locked_plan_fulfills_its_origin() -> None:
    plan = LockedRunSpec.model_validate(_plan())

    assert plan.fulfills(plan.origin)
    assert not plan.fulfills(plan.origin.model_copy(update={"topology": "cross-model"}))


@pytest.mark.parametrize("role", ["host", "target", "neighbor"])
def test_locked_plan_rejects_mismatched_juju_versions(role: str) -> None:
    data = _plan()
    cast(dict[str, object], data[role])["juju_version"] = "4.0.1"

    with pytest.raises(ValidationError, match="Juju versions must have the same major.minor"):
        LockedRunSpec.model_validate(data)


def test_locked_plan_accepts_different_juju_patch_versions() -> None:
    data = _plan()
    cast(dict[str, object], data["target"])["juju_version"] = "3.6.9"

    assert LockedRunSpec.model_validate(data).target.juju_version == "3.6.9"


def test_locked_plan_rejects_invalid_juju_version() -> None:
    data = _plan()
    cast(dict[str, object], data["host"])["juju_version"] = "not-a-version"

    with pytest.raises(ValidationError, match="Juju version"):
        LockedRunSpec.model_validate(data)


def _without(key: str) -> dict[str, object]:
    target = cast(dict[str, object], _plan()["target"])
    return _plan(target={name: value for name, value in target.items() if name != key})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        pytest.param(_without("downgrade_revision"), "downgrade_revision", id="omitted-downgrade-revision"),
        pytest.param(_without("deployment"), "deployment", id="missing-deployment"),
        pytest.param(_plan(suite_commit="main"), "suite_commit", id="suite-commit-not-a-sha"),
        pytest.param(
            _plan(neighbor={**cast(dict[str, object], _plan()["neighbor"]), "role": "provider"}),
            "neighbor.role must differ",
            id="same-role",
        ),
        pytest.param(
            _plan(neighbor={**cast(dict[str, object], _plan()["neighbor"]), "interface": "other"}),
            "neighbor.interface must equal",
            id="different-interface",
        ),
        pytest.param(
            _plan(origin={**cast(dict[str, object], _plan()["origin"]), "tests": ["test_deploy"]}),
            "tests differ",
            id="unfulfilled-origin",
        ),
        pytest.param(
            _plan(neighbor={**cast(dict[str, object], _plan()["neighbor"]), "k8s-api": True}),
            "neighbor capabilities and neighbor.deployment must be null",
            id="single-model-neighbor-capability",
        ),
        pytest.param(
            _plan(target={**cast(dict[str, object], _plan()["target"]), "lxd-api": True}),
            "at most one substrate",
            id="two-target-substrates",
        ),
        pytest.param(
            _plan(target={**cast(dict[str, object], _plan()["target"]), "k8s-api": False}),
            "k8s-api",
            id="false-flag",
        ),
        pytest.param(
            _plan(
                target={
                    **{k: v for k, v in cast(dict[str, object], _plan()["target"]).items() if k != "k8s-api"},
                    "lxd-api": True,
                }
            ),
            "lack requested capabilities",
            id="requested-capability-dropped",
        ),
    ],
)
def test_invalid_locked_plan_is_rejected(data: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        LockedRunSpec.model_validate(data)


def test_explicit_null_downgrade_revision_is_valid() -> None:
    assert LockedRunSpec.model_validate(_plan()).target.downgrade_revision is None


def test_single_charm_locked_plan_without_neighbor_is_valid() -> None:
    origin = {"target": {"charm": "postgresql-k8s"}, "tests": ["test_deploy"]}
    plan = LockedRunSpec.model_validate(
        {
            "suite_commit": "abcdef1",
            "origin": origin,
            "tests": ["test_deploy"],
            "juju": {"channel": "3/stable"},
            "host": {"arch": "amd64", "juju_version": "3.6.1", "juju_revision": 7},
            "target": {
                "charm": "postgresql-k8s",
                "application": "postgresql-k8s",
                "channel": "14/stable",
                "revision": 468,
                "downgrade_revision": None,
                "arch": "amd64",
                "juju": "3/stable",
                "juju_version": "3.6.1",
                "base": "ubuntu@22.04",
                "k8s-api": True,
                "deployment": {"applications": {}},
            },
        }
    )

    assert plan.neighbor is None
    assert plan.neighbor_application is None
    assert plan.fulfills(plan.origin)


def test_locked_single_model_without_neighbor_rejects_target_endpoint() -> None:
    data = _plan()
    origin = cast(dict[str, object], data["origin"])
    origin.pop("neighbor")
    origin_target = cast(dict[str, object], origin["target"])
    for field in ("endpoint", "role", "interface"):
        origin_target.pop(field)
    data["neighbor"] = None

    with pytest.raises(ValidationError, match="target endpoint requires a neighbor"):
        LockedRunSpec.model_validate(data)


def test_locked_plan_records_client_channel_at_juju_path() -> None:
    data = _plan()
    data.pop("juju")

    with pytest.raises(ValidationError, match="juju"):
        LockedRunSpec.model_validate(data)

    serialized = LockedRunSpec.model_validate(_plan()).model_dump(mode="json", by_alias=True, exclude_none=True)
    assert serialized["juju"] == {"channel": "3/stable"}
    assert "juju" not in cast(dict[str, object], serialized["host"])


def test_locked_single_model_neighbor_without_endpoints_round_trips() -> None:
    data = _plan()
    origin = cast(dict[str, object], data["origin"])
    origin_target = cast(dict[str, object], origin["target"])
    origin_neighbor = cast(dict[str, object], origin["neighbor"])
    target = cast(dict[str, object], data["target"])
    neighbor = cast(dict[str, object], data["neighbor"])
    for field in ("endpoint", "role", "interface"):
        origin_target.pop(field)
    origin_neighbor.pop("endpoint")
    for app in (target, neighbor):
        for field in ("endpoint", "role", "interface"):
            app.pop(field)

    plan = LockedRunSpec.model_validate(data)

    assert plan.neighbor is not None
    assert plan.target.endpoint is None and plan.target.role is None and plan.target.interface is None
    assert plan.neighbor.endpoint is None and plan.neighbor.role is None and plan.neighbor.interface is None
    assert plan.fulfills(plan.origin)
    serialized = plan.model_dump(mode="json", by_alias=True, exclude_none=True)
    cast(dict[str, object], serialized["target"])["downgrade_revision"] = None
    assert LockedRunSpec.model_validate(serialized) == plan


def test_locked_single_model_neighbor_cannot_add_unpinned_integration() -> None:
    data = _plan()
    origin = cast(dict[str, object], data["origin"])
    for spec in (cast(dict[str, object], origin["target"]), cast(dict[str, object], origin["neighbor"])):
        spec.pop("endpoint")
    target = cast(dict[str, object], origin["target"])
    target.pop("role")
    target.pop("interface")

    with pytest.raises(ValidationError, match="endpoint metadata must be absent"):
        LockedRunSpec.model_validate(data)


def test_locked_cross_model_still_requires_endpoint_metadata() -> None:
    data = _plan()
    data["topology"] = "cross-model"
    origin = cast(dict[str, object], data["origin"])
    origin["topology"] = "cross-model"
    neighbor = cast(dict[str, object], data["neighbor"])
    neighbor["k8s-api"] = True
    neighbor["deployment"] = {"applications": {"data-integrator": {"charm": "data-integrator"}}}
    for app in (cast(dict[str, object], data["target"]), neighbor):
        for field in ("endpoint", "role", "interface"):
            app.pop(field)

    with pytest.raises(ValidationError, match="requires target and neighbor endpoints"):
        LockedRunSpec.model_validate(data)


def _write(tmp_path: Path, name: str, content: object) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def test_junit_records_the_spec(tmp_path: Path) -> None:
    spec_path = _write(tmp_path, "spec.yaml", yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8")))
    junit = tmp_path / "junit.xml"

    result = _collect_args(tmp_path, "--spec", str(spec_path), "--junitxml", str(junit))

    assert result.returncode == 0, result.stdout + result.stderr
    properties: dict[str, list[str]] = {}
    for element in ElementTree.parse(junit).iter("property"):
        properties.setdefault(element.get("name", ""), []).append(element.get("value", ""))
    assert from_extras(properties) == RunSpec.from_file(_EXAMPLE)


def test_junit_records_locked_origin_without_resolved_fields(tmp_path: Path) -> None:
    data = _plan()
    origin = cast(dict[str, object], data["origin"])
    cast(dict[str, object], origin["target"]).pop("s3-api")
    plan = _write(tmp_path, "plan.yaml", data)
    junit = tmp_path / "junit.xml"

    result = _collect_args(tmp_path, "--spec", str(plan), "--locked", "--junitxml", str(junit))

    assert result.returncode == 0, result.stdout + result.stderr
    properties: dict[str, list[str]] = {}
    for element in ElementTree.parse(junit).iter("property"):
        properties.setdefault(element.get("name", ""), []).append(element.get("value", ""))
    assert from_extras(properties) == RunSpec.model_validate(origin)
    assert "charm_qa:spec:target.s3-api" not in properties
    assert "charm_qa:spec:neighbor.revision" not in properties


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


def test_locked_requires_a_spec(tmp_path: Path) -> None:
    result = _collect_args(tmp_path, "--locked")

    assert result.returncode == 4, result.stdout + result.stderr
    assert "--locked requires --spec" in result.stdout + result.stderr


def test_unresolved_spec_is_rejected_as_locked(tmp_path: Path) -> None:
    result = _collect(tmp_path, "--locked")

    assert result.returncode == 4, result.stdout + result.stderr
    assert "Invalid run spec" in result.stdout + result.stderr


def test_environment_must_match_topology(tmp_path: Path) -> None:
    environment = _write(
        tmp_path,
        "environment.yaml",
        {"host": {"arch": "amd64"}, "target": {"arch": "amd64", "k8s-api": True, "s3-api": True}},
    )
    result = _collect(tmp_path, "--environment", str(environment), "--neighbor-cloud", "n", topology="cross-model")

    assert result.returncode == 4, result.stdout + result.stderr
    assert "neighbor must be set only when the topology is not single-model" in result.stdout + result.stderr


@pytest.mark.parametrize(
    "target",
    [
        {"arch": "amd64"},
        {"arch": "amd64", "s3-api": True},
        {"arch": "arm", "k8s-api": True},
        {"arch": "amd64", "k8s-api": True, "unknown-api": True},
    ],
)
def test_invalid_environment_is_rejected(target: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EnvironmentSpec.model_validate({"host": {"arch": "amd64"}, "target": target})


def test_environment_accepts_multi_substrate_slot() -> None:
    hosted_slot = {"arch": "amd64", "k8s-api": True, "lxd-api": True, "s3-api": True}
    environment = EnvironmentSpec.model_validate(
        {"host": {"arch": "amd64"}, "target": hosted_slot, "neighbor": hosted_slot}
    )

    assert environment.target.capabilities == {"k8s-api", "lxd-api", "s3-api"}
    assert environment.neighbor is not None
    assert environment.neighbor.capabilities == {"k8s-api", "lxd-api", "s3-api"}
