# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
import yaml
from test_suite.fixtures import plan_only
from test_suite.fixtures.run_spec import RunSpec

from bundle_builder_x import Application, Bundle, Charm, CharmChannel, JujuVersion, Solution

pytest_plugins = ["pytester"]

TEMPLATES = Path(__file__).parent / "plan_only_templates"
_TARGET_FEATURES = "arch=amd64,juju=3.6.4,k8s-api,s3-api"


class _Config:
    def __init__(self, rootpath: Path, **options: str | None) -> None:
        self.rootpath = rootpath
        self._options = options

    def getoption(self, name: str) -> str | None:
        return self._options[name]


class _BundleBuilder:
    def build(self, _spec: object) -> Solution:
        charm = Charm(
            name="postgresql-k8s",
            channel=CharmChannel(track="14", risk="stable", branch=""),
            revision=468,
            ubuntu_version="22.04",
            ubuntu_arch="amd64",
            endpoints={},
        )
        return Solution(
            bundles=[
                Bundle(
                    model="target",
                    applications={"postgresql": Application(charm=charm)},
                    integrations=set(),
                    platform="kubernetes",
                    arch="amd64",
                    juju_version=JujuVersion(major=3, minor=6, patch=4),
                    required_features=frozenset({"arch=amd64", "juju=3.6.4", "k8s-api"}),
                )
            ]
        )


class _GitClient:
    def run(self, *_args: str) -> SimpleNamespace:
        return SimpleNamespace(stdout="1234567890abcdef\n")


def test_parse_offered_features_validates_registry_and_values() -> None:
    features = plan_only.parse_offered_features(_TARGET_FEATURES, "target")

    assert features == frozenset({"arch=amd64", "juju=3.6.4", "k8s-api", "s3-api"})


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (None, "is required"),
        ("arch=amd64,juju=3.6.4,unknown-api", "Unregistered offered feature"),
        ("arch=amd64,juju=3.6.4,k8s-api,juju", "Unregistered offered feature"),
        ("arch=unknown,juju=3.6.4,k8s-api", "Unsupported architecture"),
        ("arch=amd64,juju=3/stable,k8s-api", "Invalid --target-offered-features"),
        ("arch=amd64,juju=3.6.4,lxd-api,k8s-api", "exactly one substrate"),
    ],
)
def test_parse_offered_features_rejects_invalid_values(value: str | None, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        plan_only.parse_offered_features(value, "target")


def test_role_feature_sets_require_matching_juju_versions() -> None:
    config = _Config(
        Path("."),
        **{
            "--target-offered-features": _TARGET_FEATURES,
            "--neighbor-offered-features": "arch=arm64,juju=3.6.5,lxd-api",
        },
    )

    with pytest.raises(ValueError, match="different juju= versions"):
        plan_only.parse_role_features(config, "cross-model")


def test_run_plan_has_adr_fields_and_inline_bundle_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _Config(
        tmp_path,
        **{
            "--target-offered-features": _TARGET_FEATURES,
            "--neighbor-offered-features": None,
            "--juju-channel": "3/stable",
            "--plan-output": "nested/run-plan.yaml",
            "--charm-overrides": "static/charm-overrides",
        },
    )
    run_spec = RunSpec.from_file(TEMPLATES / "run_spec.yaml")
    item = cast(pytest.Item, SimpleNamespace(originalname="test_deploy", name="test_deploy"))
    monkeypatch.setattr(plan_only, "_build_bundle_builder", lambda _config: _BundleBuilder())
    monkeypatch.setattr(plan_only, "GitClient", _GitClient)

    output = plan_only._run_plan(config, [item], run_spec)
    data = yaml.safe_load(output.read_text(encoding="utf-8"))

    assert output == tmp_path / "nested/run-plan.yaml"
    assert data["version"] == 1
    assert data["source"]["suite_commit"] == "1234567890abcdef"
    assert data["source"]["offered_features"] == {"target": sorted(_TARGET_FEATURES.split(","))}
    assert data["juju"] == {"channel": "3/stable"}
    assert data["roles"]["target"]["required_features"] == ["arch=amd64", "juju=3.6.4", "k8s-api"]
    assert data["roles"]["target"]["deployment"]["format"] == "juju-bundle"
    assert data["roles"]["target"]["deployment"]["bundle"]["applications"]["postgresql"]["charm"] == "postgresql-k8s"
    assert data["tests"] == ["test_deploy"]


def test_run_plan_rejects_unknown_tests(tmp_path: Path) -> None:
    config = _Config(
        tmp_path,
        **{
            "--target-offered-features": _TARGET_FEATURES,
            "--neighbor-offered-features": None,
        },
    )
    run_spec = RunSpec.from_file(TEMPLATES / "run_spec.yaml").model_copy(update={"tests": ["not_a_suite_test"]})

    with pytest.raises(ValueError, match="Run spec selects unknown tests"):
        plan_only._run_plan(config, [], run_spec)


def _pytester(
    pytester: pytest.Pytester,
    *args: str,
) -> tuple[pytest.RunResult, ET.Element]:
    pytester.makeconftest((TEMPLATES / "conftest.py.template").read_text(encoding="utf-8"))
    pytester.makepyfile((TEMPLATES / "test_collection.py.template").read_text(encoding="utf-8"))
    spec = pytester.path / "run-spec.yaml"
    spec.write_text((TEMPLATES / "run_spec.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    junit = pytester.path / "junit.xml"
    result = pytester.runpytest(
        "-q",
        "-p",
        "no:cacheprovider",
        "--plan-only",
        "--run-spec",
        str(spec),
        "--target-offered-features",
        _TARGET_FEATURES,
        f"--junitxml={junit}",
        *args,
    )
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    assert suite.findall("./testcase") == []
    return result, suite


def test_planning_exception_writes_junit_failure_properties(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(_config: pytest.Config, _items: list[pytest.Item], _spec: RunSpec) -> Path:
        raise RuntimeError("planning crashed")

    monkeypatch.setattr(plan_only, "_run_plan", fail)

    result, suite = _pytester(pytester)

    assert result.ret == plan_only.PLAN_ERROR_EXIT_CODE
    properties = {prop.get("name"): prop.get("value") for prop in suite.findall("./properties/property")}
    assert properties["charm_qa:planning:failure:message"] == '["planning crashed"]'


def test_planning_rejection_writes_diagnostic_properties_without_testcase(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(_config: pytest.Config, _items: list[pytest.Item], _spec: RunSpec) -> Path:
        raise plan_only.PlanRejectedError(
            "bundle cannot be built",
            [("failure:build_bundle:release_resolution", "channel_not_found")],
        )

    monkeypatch.setattr(plan_only, "_run_plan", reject)

    result, suite = _pytester(pytester)

    assert result.ret == plan_only.PLAN_REJECTED_EXIT_CODE
    properties = {prop.get("name"): prop.get("value") for prop in suite.findall("./properties/property")}
    assert properties["charm_qa:planning:failure:message"] == '["bundle cannot be built"]'
    assert properties["charm_qa:planning:failure:build_bundle:release_resolution"] == '["channel_not_found"]'


def test_planning_pytest_exit_writes_junit_failure_properties(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def exit_plan(_config: pytest.Config, _items: list[pytest.Item], _spec: RunSpec) -> Path:
        pytest.exit("planning exited", returncode=5)

    monkeypatch.setattr(plan_only, "_run_plan", exit_plan)

    result, suite = _pytester(pytester)

    assert result.ret == 5
    properties = {prop.get("name"): prop.get("value") for prop in suite.findall("./properties/property")}
    assert properties["charm_qa:planning:failure:message"] == '["planning exited"]'


def test_planning_rejection_preserves_exit_code_without_junitxml(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(_config: pytest.Config, _items: list[pytest.Item], _spec: RunSpec) -> Path:
        raise plan_only.PlanRejectedError("bundle cannot be built", [])

    monkeypatch.setattr(plan_only, "_run_plan", reject)
    pytester.makeconftest((TEMPLATES / "conftest.py.template").read_text(encoding="utf-8"))
    pytester.makepyfile((TEMPLATES / "test_collection.py.template").read_text(encoding="utf-8"))
    spec = pytester.path / "run-spec.yaml"
    spec.write_text((TEMPLATES / "run_spec.yaml").read_text(encoding="utf-8"), encoding="utf-8")

    result = pytester.runpytest(
        "-q",
        "-p",
        "no:cacheprovider",
        "--plan-only",
        "--run-spec",
        str(spec),
        "--target-offered-features",
        _TARGET_FEATURES,
    )

    assert result.ret == plan_only.PLAN_REJECTED_EXIT_CODE
