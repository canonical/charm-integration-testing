# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import pytest
import requests
import yaml
from test_observer_client import TestObserverClientError as ObserverClientError
from test_suite.fixtures import plan_only
from test_suite.fixtures.plan_only import PlanDependencies, SnapRelease, SnapStoreJujuReleases, capabilities
from test_suite.fixtures.run_spec import from_extras
from test_suite.fixtures.run_spec.locked import validate_resolved
from test_suite.fixtures.run_spec.schema import RunSpec

from bundle_builder_x import (
    CharmChannel,
    CharmReleaseNotFoundException,
    EndpointType,
    JujuVersion,
    ReleaseRequest,
    UnexpectedStoreResponseError,
)
from bundle_builder_x.charmhub_http import UnparsableCharmException

pytest_plugins = ["pytester"]

_TEMPLATES = Path(__file__).parent / "plan_only_templates"
_RUN_SPEC_TEMPLATE = (_TEMPLATES / "run_spec.yaml.template").read_text()
_NEIGHBOR_TEMPLATE = (_TEMPLATES / "neighbor.yaml.template").read_text()
_ENVIRONMENT_TEMPLATE = (_TEMPLATES / "environment.yaml.template").read_text()


def _charm(name: str, channel: str, revision: int, endpoint: str, endpoint_type: EndpointType, interface: str) -> Any:
    return SimpleNamespace(
        name=name,
        channel=CharmChannel.model_validate(channel),
        revision=revision,
        ubuntu_version="22.04",
        endpoints={endpoint: SimpleNamespace(type=endpoint_type, interface=interface)},
    )


def _bundle(model: str, applications: dict[str, Any], requirements: frozenset[str]) -> Any:
    return SimpleNamespace(
        model=model,
        applications={name: SimpleNamespace(charm=charm) for name, charm in applications.items()},
        k8s_api="k8s-api" in requirements,
        lxd_api="lxd-api" in requirements,
        o7k_api="o7k-api" in requirements,
        s3_api="s3-api" in requirements,
        export=lambda: yaml.safe_dump(
            {"applications": {name: {"charm": charm.name} for name, charm in applications.items()}}
        ),
    )


class _Solver:
    def __init__(self, target_features: frozenset[str] = frozenset({"k8s-api"}), error: Exception | None = None):
        self.target_features = target_features
        self.error = error

    def build(self, spec: Any) -> Any:
        if self.error is not None:
            raise self.error
        postgresql = _charm("postgresql-k8s", "14/stable", 468, "database", EndpointType.PROVIDES, "postgresql_client")
        applications = {name: app for model in spec.models for name, app in model.applications.items()}
        target_name = next(
            name
            for name, app in applications.items()
            if app.charm == "postgresql-k8s" and not name.endswith("-neighbor")
        )
        neighbor_names = sorted(set(applications) - {target_name})
        if not neighbor_names:
            return SimpleNamespace(bundles=[_bundle("target", {target_name: postgresql}, self.target_features)])
        neighbor = _charm(
            "data-integrator", "latest/stable", 12, "postgresql", EndpointType.REQUIRES, "postgresql_client"
        )
        if len(spec.models) == 1:
            applications = {target_name: postgresql, neighbor_names[0]: neighbor}
            return SimpleNamespace(bundles=[_bundle("target", applications, self.target_features)])
        neighbor_model = next(model for model in spec.models if model.name == "neighbor")
        neighbor_substrates = frozenset(
            name for name in ("k8s-api", "lxd-api", "o7k-api") if getattr(neighbor_model, name.replace("-", "_"))
        )
        return SimpleNamespace(
            bundles=[
                _bundle("target", {target_name: postgresql}, self.target_features),
                _bundle("neighbor", {neighbor_names[0]: neighbor}, neighbor_substrates),
            ]
        )


class _Releases:
    def __init__(self, versions: dict[tuple[str, str], SnapRelease] | None = None, error: Exception | None = None):
        self.versions = versions
        self.error = error

    def resolve(self, channel: str, arch: str) -> SnapRelease:
        if self.error is not None:
            raise self.error
        if self.versions is None:
            return SnapRelease("3.6.4", 100)
        try:
            return self.versions[(channel, arch)]
        except KeyError:
            raise plan_only.PlanRejectedError("incompatible_juju", f"juju {channel} has no {arch} release") from None

    def resolve_pinned(
        self, channel: str, arch: str, version: str | None, revision: int | None, candidates: Sequence[int] = ()
    ) -> SnapRelease:
        raise plan_only.PlanRejectedError("incompatible_juju", f"unverified {channel} {arch} {version} {revision}")


class _CharmStore:
    def __init__(self, incompatible: frozenset[int] = frozenset(), error: Exception | None = None) -> None:
        self.incompatible = incompatible
        self.error = error
        self.offers: list[tuple[JujuVersion, frozenset[str]]] = []

    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion,
        features: frozenset[str],
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
    ) -> Any:
        self.offers.append((juju_version, features))
        if self.error is not None:
            raise self.error
        if charm_revision in self.incompatible:
            raise CharmReleaseNotFoundException("incompatible")
        return SimpleNamespace(name=charm_name)


class _Observer:
    def __init__(self, revisions: tuple[int, ...] = (), error: Exception | None = None) -> None:
        self.revisions = revisions
        self.error = error

    def iter_historical_revisions_with_passing_deploy(
        self, charm_name: str, stage: str, current_revision: int, track: str
    ) -> Iterator[int]:
        if self.error is not None:
            raise self.error
        yield from self.revisions


def _dependencies(
    solver: _Solver | None = None,
    releases: Any = None,
    store: _CharmStore | None = None,
    observer: _Observer | None = None,
) -> PlanDependencies:
    @contextmanager
    def open_observer(_api_url: str, _token: str) -> Iterator[_Observer]:
        yield observer or _Observer()

    return PlanDependencies(
        juju_releases=releases or _Releases(),
        bundle_solver=solver or _Solver(),
        charm_store=store or _CharmStore(),
        open_test_observer=open_observer,
        suite_commit=lambda: "1234567890abcdef",
    )


@pytest.fixture
def project(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    monkeypatch.delenv("TEST_OBSERVER_API", raising=False)
    monkeypatch.delenv("TEST_OBSERVER_TOKEN", raising=False)
    pytester.makeconftest((_TEMPLATES / "conftest.py.template").read_text())
    pytester.makepyfile(test_collection=(_TEMPLATES / "test_collection.py.template").read_text())
    return pytester


def _write_spec(
    pytester: pytest.Pytester,
    topology: str = "single-model",
    neighbor: str | None = "data-integrator",
    neighbor_capability: bool = False,
    endpoints: bool = True,
) -> None:
    neighbor_yaml = ""
    target_endpoints = ""
    if endpoints:
        target_endpoints = "  endpoint: database\n  role: provider\n  interface: postgresql_client"
    if neighbor is not None:
        capability = "  k8s-api: true" if neighbor_capability else ""
        endpoint = "  endpoint: postgresql" if endpoints else ""
        neighbor_yaml = _NEIGHBOR_TEMPLATE.format(charm=neighbor, endpoint=endpoint, capability=capability)
    pytester.makefile(
        ".yaml",
        spec=_RUN_SPEC_TEMPLATE.format(topology=topology, target_endpoints=target_endpoints, neighbor=neighbor_yaml),
    )


def _plan(
    project: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    dependencies: PlanDependencies | None = None,
    *args: str,
    junit: bool = True,
    environment: dict[str, Any] | None = None,
    include_environment: bool = True,
    juju_channel: str = "3/stable",
) -> tuple[pytest.RunResult, Path, ElementTree.Element | None]:
    monkeypatch.setattr(plan_only, "_create_dependencies", lambda _config: dependencies or _dependencies())
    output = project.path / "run-plan.yaml"
    junit_args = ("--junitxml", str(project.path / "junit.xml")) if junit else ()
    spec = yaml.safe_load((project.path / "spec.yaml").read_text())
    environment_text = (
        yaml.safe_dump(environment, sort_keys=False)
        if environment is not None
        else _ENVIRONMENT_TEMPLATE.format(
            neighbor="neighbor:\n  arch: amd64\n  k8s-api: true\n" if spec["topology"] != "single-model" else ""
        )
    )
    if include_environment:
        project.makefile(".yaml", environment=environment_text)
    environment_args = ("--environment", "environment.yaml") if include_environment else ()
    result = project.runpytest_inprocess(
        "--spec",
        "spec.yaml",
        "--plan-only",
        "--plan-output",
        str(output),
        *junit_args,
        *environment_args,
        "--juju-channel",
        juju_channel,
        *args,
    )
    junit_path = project.path / "junit.xml"
    return result, output, ElementTree.parse(junit_path).getroot() if junit and junit_path.exists() else None


def _properties(root: ElementTree.Element | None, prefix: str) -> dict[str, list[str]]:
    assert root is not None
    found: dict[str, list[str]] = {}
    for element in root.iter("property"):
        name = element.attrib["name"]
        if name.startswith(prefix):
            found.setdefault(name, []).append(element.attrib["value"])
    return found


def _load(output: Path) -> RunSpec:
    return RunSpec.model_validate(yaml.safe_load(output.read_text()))


def _update_spec(project: pytest.Pytester, **changes: Any) -> None:
    path = project.path / "spec.yaml"
    spec = yaml.safe_load(path.read_text())
    for key, value in changes.items():
        if isinstance(value, dict) and key in spec:
            spec[key].update(value)
        else:
            spec[key] = value
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")


def test_pinned_releases_and_matching_bundle_are_preserved(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, topology="cross-model", neighbor_capability=True)
    target_deployment = {
        "format": "juju-bundle",
        "bundle": {"applications": {"postgresql": {"charm": "postgresql-k8s"}}},
    }
    _update_spec(
        project,
        host={"arch": "amd64", "juju_version": "3.6.4", "juju_revision": 100},
        target={"revision": 468, "juju_version": "3.6.4", "downgrade_revision": None, "deployment": target_deployment},
        neighbor={"revision": 12, "juju_version": "3.6.4"},
    )

    class Solver(_Solver):
        def build(self, spec: Any) -> Any:
            assert spec.models[0].applications["postgresql"].revision == 468
            assert spec.models[1].applications["data-integrator"].revision == 12
            return super().build(spec)

    result, output, _ = _plan(project, monkeypatch, _dependencies(solver=Solver()))

    assert result.ret == 0
    plan = _load(output)
    assert plan.target.deployment == target_deployment
    assert plan.target.downgrade_revision is None
    assert plan.origin is not None and "downgrade_revision" in plan.origin.target.model_fields_set
    assert plan.neighbor is not None and plan.neighbor.revision == 12
    validate_resolved(plan)


def test_selected_bundles_choose_revisions_and_verified_juju_versions(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, topology="cross-model", neighbor_capability=True)
    target_bundle = {
        "format": "juju-bundle",
        "bundle": {"applications": {"postgresql": {"charm": "postgresql-k8s", "revision": 467}}},
    }
    neighbor_bundle = {
        "format": "juju-bundle",
        "bundle": {
            "applications": {"data-integrator": {"charm": "data-integrator", "channel": "stable", "revision": 11}}
        },
    }
    _update_spec(
        project,
        host={"juju_version": "3.6.3", "juju_revision": 90},
        target={"revision": None, "juju_version": "3.6.3", "deployment": target_bundle},
        neighbor={"channel": "latest/stable", "juju_version": "3.6.3", "deployment": neighbor_bundle},
    )

    class Solver(_Solver):
        def build(self, spec: Any) -> Any:
            assert spec.models[0].applications["postgresql"].revision == 467
            assert spec.models[1].applications["data-integrator"].revision == 11
            assert all(model.juju == "3.6.3" for model in spec.models)
            solution = super().build(spec)
            solution.bundles[0].applications["postgresql"].charm.revision = 467
            solution.bundles[1].applications["data-integrator"].charm.revision = 11
            solution.bundles[0].export = lambda: yaml.safe_dump(target_bundle["bundle"])
            solution.bundles[1].export = lambda: yaml.safe_dump(neighbor_bundle["bundle"])
            return solution

    class Releases(_Releases):
        def resolve_pinned(
            self, channel: str, arch: str, version: str | None, revision: int | None, candidates: Sequence[int] = ()
        ) -> SnapRelease:
            assert channel == "3/stable" and arch == "amd64" and version == "3.6.3"
            assert revision == 90 or (revision is None and 90 in candidates)
            return SnapRelease("3.6.3", 90)

    result, output, _ = _plan(project, monkeypatch, _dependencies(solver=Solver(), releases=Releases()))
    assert result.ret == 0
    plan = _load(output)
    assert plan.target.deployment == target_bundle and plan.target.revision == 467
    assert plan.neighbor is not None and plan.neighbor.deployment == neighbor_bundle and plan.neighbor.revision == 11
    assert plan.host is not None and plan.host.juju_revision == 90
    assert plan.target.juju_version == plan.neighbor.juju_version == "3.6.3"
    validate_resolved(plan)


@pytest.mark.parametrize(
    "changes",
    [
        {"target": {"juju_version": "3.5.0"}},
        {"target": {"revision": 467}},
        {"target": {"downgrade_revision": 468}},
        {"target": {"deployment": {"format": "juju-bundle", "bundle": {"applications": {}}}}},
        {"host": {"juju_revision": 99}},
        {"neighbor": {"role": "provider"}},
        {
            "target": {
                "deployment": {
                    "format": "juju-bundle",
                    "bundle": {"applications": {"postgresql": {"charm": "postgresql-k8s", "revision": 467}}},
                }
            }
        },
    ],
)
def test_conflicting_or_unverifiable_pins_are_not_replaced(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    _write_spec(project)
    _update_spec(project, **changes)
    result, output, _ = _plan(project, monkeypatch)
    assert result.ret == 6
    assert not output.exists()


def test_pinned_downgrade_revision_is_checked_and_preserved(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    _update_spec(project, target={"downgrade_revision": 467})
    store = _CharmStore()
    result, output, _ = _plan(project, monkeypatch, _dependencies(store=store))
    assert result.ret == 0
    assert _load(output).target.downgrade_revision == 467
    assert len(store.offers) == 1


def test_missing_endpoint_is_filled_before_final_solve(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, topology="cross-model", neighbor_capability=True)
    _update_spec(project, neighbor={"endpoint": None})
    result, output, _ = _plan(project, monkeypatch)
    assert result.ret == 0
    plan = _load(output)
    assert plan.neighbor is not None and plan.neighbor.endpoint == "postgresql"
    assert plan.target.endpoint == "database"
    validate_resolved(plan)


def test_selected_neighbor_bundle_conflicting_with_requested_revision_is_rejected(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, topology="cross-model", neighbor_capability=True)
    _update_spec(
        project,
        neighbor={
            "revision": 12,
            "deployment": {
                "format": "juju-bundle",
                "bundle": {"applications": {"data-integrator": {"charm": "data-integrator", "revision": 11}}},
            },
        },
    )
    result, output, _ = _plan(project, monkeypatch)
    assert result.ret == 6
    assert not output.exists()


def test_unknown_selected_bundle_changes_are_not_silently_accepted(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, neighbor=None, endpoints=False)
    _update_spec(
        project,
        target={
            "deployment": {
                "format": "juju-bundle",
                "bundle": {"applications": {"postgresql": {"charm": "postgresql-k8s", "options": {"foo": "bar"}}}},
            }
        },
    )
    result, output, _ = _plan(project, monkeypatch)
    assert result.ret == 6
    assert not output.exists()


def test_selected_bundle_does_not_conflate_boolean_and_integer(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, neighbor=None, endpoints=False)
    application = {"charm": "postgresql-k8s", "options": {"feature": 1}}
    deployment = {"format": "juju-bundle", "bundle": {"applications": {"postgresql": application}}}
    _update_spec(project, target={"deployment": deployment})

    class Solver(_Solver):
        def build(self, spec: Any) -> Any:
            solution = super().build(spec)
            actual = {"applications": {"postgresql": {"charm": "postgresql-k8s", "options": {"feature": True}}}}
            solution.bundles[0].export = lambda: yaml.safe_dump(actual)
            return solution

    result, output, _ = _plan(project, monkeypatch, _dependencies(solver=Solver()))
    assert result.ret == 6
    assert not output.exists()


def test_bundle_export_preserves_overlay_documents() -> None:
    bundle: Any = SimpleNamespace(export=lambda: "---\napplications: {}\n---\napplications: {app: {offers: {}}}\n")
    assert plan_only._deployment(bundle) == {
        "format": "juju-bundle",
        "bundle": {"applications": {}},
        "overlays": [{"applications": {"app": {"offers": {}}}}],
    }


def test_existing_plan_output_is_not_used_or_overwritten(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    output = project.path / "run-plan.yaml"
    output.write_text("old plan", encoding="utf-8")

    result, output, _ = _plan(project, monkeypatch)

    assert result.ret == 4
    assert "--plan-output already exists" in result.stderr.str()
    assert output.read_text(encoding="utf-8") == "old plan"


def test_plan_publication_failure_leaves_no_partial_file(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)

    def fail_link(_source: Path, _destination: Path) -> None:
        raise OSError("publication failed")

    monkeypatch.setattr(os, "link", fail_link)
    result, output, root = _plan(project, monkeypatch)

    assert result.ret == 7
    assert not output.exists()
    messages = _properties(root, "charm_qa:planning:failure:")["charm_qa:planning:failure:message"]
    assert len(messages) == 1 and messages[0].startswith("Cannot write plan")
    assert root is not None and not list(root.iter("testcase"))
    assert not list(project.path.glob("tmp*"))


@pytest.mark.parametrize("neighbor", ["data-integrator", "postgresql-k8s", None])
def test_single_model_plan_round_trips(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, neighbor: str | None
) -> None:
    _write_spec(project, neighbor=neighbor, endpoints=neighbor is not None)

    result, output, root = _plan(project, monkeypatch)

    assert result.ret == 0
    plan = _load(output)
    assert plan.target.downgrade_revision is None
    assert plan.target.juju_version == "3.6.4"
    assert plan.juju is not None and plan.juju.channel == "3/stable"
    assert plan.host is not None and plan.host.juju_revision == 100
    assert plan.suite_commit == "1234567890abcdef"
    deployment = plan.target.deployment
    assert deployment is not None and deployment["format"] == "juju-bundle"
    bundle = deployment["bundle"]
    assert isinstance(bundle, dict)
    applications = bundle["applications"]
    assert isinstance(applications, dict)
    assert applications["postgresql"] == {"charm": "postgresql-k8s"}
    assert plan.neighbor is None or plan.neighbor.deployment is None
    if neighbor is not None:
        assert plan.target.endpoint == "database"
        assert plan.neighbor is not None
        assert plan.neighbor.endpoint == "postgresql"
        assert plan.target.role == "provider"
        assert plan.neighbor.role == "requirer"
        assert plan.target.interface == plan.neighbor.interface == "postgresql_client"
        validate_resolved(plan)
    assert root is not None and not list(root.iter("testcase"))


def test_single_model_neighbor_without_endpoints_is_planned_without_integration(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project, endpoints=False)

    class Solver(_Solver):
        def build(self, spec: Any) -> Any:
            assert len(spec.models) == 1
            model = spec.models[0]
            assert set(model.applications) == {"postgresql", "data-integrator"}
            assert model.integrations == []
            assert model.integration_mode == "none"
            return super().build(spec)

    result, output, _ = _plan(project, monkeypatch, _dependencies(solver=Solver()))

    assert result.ret == 0
    plan = _load(output)
    assert plan.neighbor is not None
    assert plan.target.endpoint is None
    assert plan.target.role is None
    assert plan.target.interface is None
    assert plan.neighbor.endpoint is None
    assert plan.neighbor.role is None
    assert plan.neighbor.interface is None
    validate_resolved(plan)
    serialized = yaml.safe_load(output.read_text())
    assert serialized["target"]["k8s-api"] is True
    assert "k8s_api" not in serialized["target"]
    assert serialized["origin"]["target"]["k8s-api"] is True
    assert not {"endpoint", "role", "interface"} & serialized["target"].keys()
    assert not {"endpoint", "role", "interface"} & serialized["neighbor"].keys()
    bundle = serialized["target"]["deployment"]["bundle"]
    assert set(bundle["applications"]) == {"postgresql", "data-integrator"}
    assert "relations" not in bundle


def test_self_relation_neighbor_is_renamed(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project, neighbor="postgresql-k8s")

    class Solver(_Solver):
        def build(self, spec: Any) -> Any:
            assert set(spec.models[0].applications) == {"postgresql", "postgresql-k8s-neighbor"}
            return super().build(spec)

    _, _, _ = _plan(project, monkeypatch, _dependencies(solver=Solver()))


def test_cross_model_plan_locks_neighbor_deployment(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project, topology="cross-model", neighbor_capability=True)

    result, output, _ = _plan(project, monkeypatch)

    assert result.ret == 0
    plan = _load(output)
    assert plan.neighbor is not None and plan.neighbor.deployment is not None
    assert capabilities(plan.neighbor) == {"k8s-api"}
    assert plan.neighbor.role == "requirer"
    assert plan.target.endpoint == "database"
    assert plan.neighbor.endpoint == "postgresql"
    assert plan.target.role == "provider"
    assert plan.target.interface == plan.neighbor.interface == "postgresql_client"
    validate_resolved(plan)


def test_multi_substrate_slot_passes_only_requested_substrate_per_role(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    neighbor = _NEIGHBOR_TEMPLATE.format(
        charm="data-integrator", endpoint="  endpoint: postgresql", capability="  lxd-api: true"
    )
    project.makefile(
        ".yaml",
        spec=_RUN_SPEC_TEMPLATE.format(
            topology="cross-model",
            target_endpoints="  endpoint: database\n  role: provider\n  interface: postgresql_client",
            neighbor=neighbor,
        ),
    )
    seen_models: dict[str, tuple[str, str, bool | None, bool | None, bool | None, bool | None]] = {}

    class Solver(_Solver):
        def build(self, spec: Any) -> Any:
            for model in spec.models:
                seen_models[model.name] = (
                    model.arch,
                    model.juju,
                    model.k8s_api,
                    model.lxd_api,
                    model.o7k_api,
                    model.s3_api,
                )
            return super().build(spec)

    result, output, _ = _plan(
        project,
        monkeypatch,
        _dependencies(solver=Solver()),
        environment={
            "host": {"arch": "amd64"},
            "target": {"arch": "amd64", "k8s-api": True, "lxd-api": True, "s3-api": True},
            "neighbor": {"arch": "amd64", "k8s-api": True, "lxd-api": True, "s3-api": True},
        },
    )

    assert result.ret == 0
    assert seen_models["target"] == ("amd64", "3.6.4", True, False, False, True)
    assert seen_models["neighbor"] == ("amd64", "3.6.4", False, True, False, True)
    plan = _load(output)
    assert capabilities(plan.target) == {"k8s-api"}
    assert plan.neighbor is not None and capabilities(plan.neighbor) == {"lxd-api"}
    assert plan.neighbor.deployment == {
        "format": "juju-bundle",
        "bundle": {"applications": {"data-integrator": {"charm": "data-integrator"}}},
    }


def test_solved_capability_is_locked_but_not_in_spec_properties(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    dependencies = _dependencies(solver=_Solver(target_features=frozenset({"k8s-api", "s3-api"})))
    result, output, root = _plan(project, monkeypatch, dependencies)

    assert result.ret == 0
    assert root is not None
    plan = _load(output)
    assert capabilities(plan.target) == {"k8s-api", "s3-api"}
    assert plan.origin is not None and capabilities(plan.origin.target) == {"k8s-api"}
    assert _properties(root, "charm_qa:spec:")["charm_qa:spec:target.k8s-api"] == ["true"]
    assert from_extras(_properties(root, "charm_qa:")) == plan.origin


def test_unmet_capability_is_rejected(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    dependencies = _dependencies(solver=_Solver(target_features=frozenset({"k8s-api", "s3-api"})))
    from test_suite.fixtures.run_spec import RunSpec

    result, output, root = _plan(
        project,
        monkeypatch,
        dependencies,
        environment={"host": {"arch": "amd64"}, "target": {"arch": "amd64", "k8s-api": True}},
    )

    assert result.ret == 6
    assert not output.exists()
    assert _properties(root, "charm_qa:planning:failure:") == {
        "charm_qa:planning:failure:message": ["unmet_feature: target requires s3-api, which is not offered"],
        "charm_qa:planning:failure:unmet_feature": ["target requires s3-api, which is not offered"],
    }
    assert root is not None and not list(root.iter("testcase"))
    assert from_extras(_properties(root, "charm_qa:")) == RunSpec.from_file(project.path / "spec.yaml")


def test_rejection_without_junit_keeps_exit_code(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    dependencies = _dependencies(solver=_Solver(error=CharmReleaseNotFoundException("no release")))

    result, output, _ = _plan(project, monkeypatch, dependencies, junit=False)

    assert result.ret == 6
    assert not output.exists()


def test_architecture_mismatch_records_every_reason(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project, topology="cross-model")
    spec = project.path / "spec.yaml"
    spec.write_text(spec.read_text().replace("revision: 468", "revision: 468\n  arch: amd64"))
    result, _, root = _plan(
        project,
        monkeypatch,
        environment={
            "host": {"arch": "amd64"},
            "target": {"arch": "arm64", "k8s-api": True},
            "neighbor": {"arch": "amd64", "k8s-api": True},
        },
    )

    assert result.ret == 6
    reasons = _properties(root, "charm_qa:planning:failure:")["charm_qa:planning:failure:incompatible_constraints"]
    assert len(reasons) == 3


def test_unsatisfiable_endpoint_role_is_rejected(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    spec = project.path / "spec.yaml"
    spec.write_text(spec.read_text().replace("role: provider", "role: requirer"))

    result, _, root = _plan(project, monkeypatch)

    assert result.ret == 6
    assert "charm_qa:planning:failure:incompatible_constraints" in _properties(root, "charm_qa:planning:failure:")


def test_downgrade_revision_is_resolved(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "token")
    store = _CharmStore(incompatible=frozenset({467}))
    dependencies = _dependencies(observer=_Observer((467, 450)), store=store)

    result, output, _ = _plan(
        project,
        monkeypatch,
        dependencies,
        "--test-observer-api",
        "https://to.example",
        environment={
            "host": {"arch": "amd64"},
            "target": {"arch": "amd64", "k8s-api": True, "lxd-api": True, "s3-api": True},
        },
    )

    assert result.ret == 0
    assert _load(output).target.downgrade_revision == 450
    assert store.offers == [(JujuVersion.parse("3.6.4"), frozenset({"juju", "k8s-api", "s3-api"}))] * 2


def test_downgrade_revision_is_null_without_compatible_revision(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "token")
    dependencies = _dependencies(observer=_Observer((467,)), store=_CharmStore(incompatible=frozenset({467})))

    result, output, _ = _plan(project, monkeypatch, dependencies, "--test-observer-api", "https://to.example")

    assert result.ret == 0
    assert "downgrade_revision: null" in output.read_text()
    assert _load(output).target.downgrade_revision is None


def test_branch_channel_has_no_downgrade_revision(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "token")
    monkeypatch.setenv("TEST_OBSERVER_API", "https://to.example")
    solver = _Solver()
    build = solver.build

    def build_branch(spec: Any) -> Any:
        solution = build(spec)
        solution.bundles[0].applications["postgresql"].charm.channel = CharmChannel.model_validate("14/stable/fix")
        return solution

    solver.build = build_branch
    spec = project.path / "spec.yaml"
    spec.write_text(spec.read_text().replace("channel: 14/stable", "channel: 14/stable/fix"))

    result, output, _ = _plan(project, monkeypatch, _dependencies(solver=solver, observer=_Observer((450,))))

    assert result.ret == 0
    assert _load(output).target.downgrade_revision is None


def test_test_observer_failure_is_an_infrastructure_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "token")
    dependencies = _dependencies(observer=_Observer(error=ObserverClientError("down")))

    result, output, root = _plan(project, monkeypatch, dependencies, "--test-observer-api", "https://to.example")

    assert result.ret == 7
    assert not output.exists()
    assert _properties(root, "charm_qa:planning:failure:") == {
        "charm_qa:planning:failure:message": ["Test Observer query failed: down"]
    }
    assert root is not None and not list(root.iter("testcase"))


def test_juju_series_mismatch_is_rejected(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project, topology="cross-model")

    class Releases(_Releases):
        calls = 0

        def resolve(self, channel: str, arch: str) -> SnapRelease:
            Releases.calls += 1
            return SnapRelease("3.6.4" if Releases.calls < 3 else "3.5.1", 1)

    result, _, root = _plan(project, monkeypatch, _dependencies(releases=Releases()))

    assert result.ret == 6
    props = _properties(root, "charm_qa:planning:failure:")
    assert "charm_qa:planning:failure:incompatible_juju" in props
    assert "major.minor versions" in props["charm_qa:planning:failure:message"][0]
    assert root is not None and not list(root.iter("testcase"))


def test_missing_juju_channel_is_rejected(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)

    result, _, root = _plan(project, monkeypatch, _dependencies(releases=_Releases(versions={})))

    assert result.ret == 6
    assert "charm_qa:planning:failure:incompatible_juju" in _properties(root, "charm_qa:planning:failure:")


def test_juju_resolution_failure_is_an_infrastructure_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    error = plan_only.PlanInfrastructureError("Snap Store down")

    result, output, root = _plan(project, monkeypatch, _dependencies(releases=_Releases(error=error)))

    assert result.ret == 7
    assert not output.exists()
    assert _properties(root, "charm_qa:planning:failure:") == {"charm_qa:planning:failure:message": ["Snap Store down"]}
    assert root is not None and not list(root.iter("testcase"))


def test_invalid_juju_version_from_snap_store_is_an_infrastructure_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    releases = _Releases(versions={("3/stable", "amd64"): SnapRelease("not-a-version", 1)})

    result, output, root = _plan(project, monkeypatch, _dependencies(releases=releases))

    assert result.ret == 7
    assert not output.exists()
    properties = _properties(root, "charm_qa:planning:failure:")
    assert list(properties) == ["charm_qa:planning:failure:message"]
    assert "Snap Store returned an invalid Juju version" in properties["charm_qa:planning:failure:message"][0]
    assert root is not None and not list(root.iter("testcase"))


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(UnparsableCharmException("invalid historical metadata"), "Charmhub metadata could not be parsed"),
        pytest.param(
            UnexpectedStoreResponseError(
                request=ReleaseRequest(charm_name="postgresql-k8s"),
                detail="historical revision query failed",
                error_code="internal-error",
            ),
            "Charmhub query failed",
        ),
    ],
)
def test_downgrade_charmhub_failures_are_infrastructure_errors(
    project: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    _write_spec(project)
    monkeypatch.setenv("TEST_OBSERVER_API", "https://test-observer")
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "token")
    store = _CharmStore(error=error)
    observer = _Observer(revisions=(467,))

    result, output, root = _plan(project, monkeypatch, _dependencies(store=store, observer=observer))

    assert result.ret == 7
    assert not output.exists()
    assert _properties(root, "charm_qa:planning:failure:") == {
        "charm_qa:planning:failure:message": [f"{message}: {error}"]
    }
    assert root is not None and not list(root.iter("testcase"))


def test_charmhub_network_failure_is_an_infrastructure_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    solver = _Solver(error=requests.ConnectionError("down"))

    result, _, root = _plan(project, monkeypatch, _dependencies(solver=solver))

    assert result.ret == 7
    assert _properties(root, "charm_qa:planning:failure:") == {
        "charm_qa:planning:failure:message": ["Charmhub query failed: down"]
    }
    assert root is not None and not list(root.iter("testcase"))


def test_unparsable_charm_metadata_is_an_infrastructure_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    solver = _Solver(error=UnparsableCharmException("invalid charm metadata"))

    result, output, root = _plan(project, monkeypatch, _dependencies(solver=solver))

    assert result.ret == 7
    assert not output.exists()
    assert _properties(root, "charm_qa:planning:failure:") == {
        "charm_qa:planning:failure:message": ["Charmhub metadata could not be parsed: invalid charm metadata"]
    }
    assert root is not None and not list(root.iter("testcase"))


def test_unsatisfiable_release_is_rejected(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    solver = _Solver(error=CharmReleaseNotFoundException("no release"))

    result, _, root = _plan(project, monkeypatch, _dependencies(solver=solver))

    assert result.ret == 6
    assert "charm_qa:planning:failure:build_bundle" in _properties(root, "charm_qa:planning:failure:")
    assert root is not None and not list(root.iter("testcase"))


def test_missing_charm_is_rejected(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    error = UnexpectedStoreResponseError(
        request=ReleaseRequest(charm_name="missing-charm"),
        detail="Charmhub could not find the requested charm",
        error_code="name-not-found",
    )

    result, output, root = _plan(project, monkeypatch, _dependencies(solver=_Solver(error=error)))

    assert result.ret == 6
    assert not output.exists()
    assert "charm_qa:planning:failure:build_bundle" in _properties(root, "charm_qa:planning:failure:")
    assert root is not None and not list(root.iter("testcase"))


def test_unexpected_charmhub_response_is_an_infrastructure_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_spec(project)
    error = UnexpectedStoreResponseError(
        request=ReleaseRequest(charm_name="postgresql-k8s"),
        detail="unexpected response",
        error_code="internal-error",
    )

    result, output, root = _plan(project, monkeypatch, _dependencies(solver=_Solver(error=error)))

    assert result.ret == 7
    assert not output.exists()
    assert _properties(root, "charm_qa:planning:failure:") == {
        "charm_qa:planning:failure:message": ["Charmhub query failed: unexpected response"]
    }
    assert root is not None and not list(root.iter("testcase"))


def test_diagnostic_properties_are_namespaced(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    error = plan_only.PlanRejectedError(
        "build_bundle",
        "no release",
        diagnostics=(("failure:build_bundle:release_resolution", "no compatible release"),),
    )

    result, _, root = _plan(project, monkeypatch, _dependencies(solver=_Solver(error=error)))

    assert result.ret == 6
    assert _properties(root, "charm_qa:planning:failure:build_bundle:release_resolution") == {
        "charm_qa:planning:failure:build_bundle:release_resolution": ["no compatible release"]
    }
    assert root is not None and not list(root.iter("testcase"))


@pytest.mark.parametrize(
    "environment",
    [
        {"host": {"arch": "amd64"}, "target": {"arch": "unknown", "k8s-api": True}},
        {"host": {"arch": "amd64"}, "target": {"arch": "amd64", "k8s-api": True, "unknown-api": True}},
        {"host": {"arch": "amd64"}, "target": {"arch": "amd64", "k8s-api": "true"}},
        {"host": {"arch": "amd64"}, "target": {"arch": "amd64", "s3-api": True}},
    ],
)
def test_invalid_environment_is_a_usage_error(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, environment: dict[str, Any]
) -> None:
    _write_spec(project)

    result, output, root = _plan(project, monkeypatch, environment=environment)

    assert result.ret == 4
    assert not output.exists()
    assert root is None or not list(root.iter("testcase"))


def test_environment_is_required_for_planning(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)

    result, output, root = _plan(project, monkeypatch, include_environment=False)

    assert result.ret == 4
    assert not output.exists()
    assert root is None or not list(root.iter("testcase"))


def test_unused_neighbor_environment_is_allowed(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)

    result, output, root = _plan(
        project,
        monkeypatch,
        environment={
            "host": {"arch": "amd64"},
            "target": {"arch": "amd64", "k8s-api": True},
            "neighbor": {"arch": "amd64", "k8s-api": True},
        },
    )

    assert result.ret == 0
    assert output.exists()
    assert root is None or not list(root.iter("testcase"))


def test_old_offered_feature_options_are_not_supported(project: pytest.Pytester) -> None:
    _write_spec(project)

    result = project.runpytest_inprocess(
        "--spec",
        "spec.yaml",
        "--plan-only",
        "--plan-output",
        "run-plan.yaml",
        "--target-offered-features",
        "arch=amd64,k8s-api",
    )

    assert result.ret == 4


def test_juju_client_channel_must_match_role_channel(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)

    class Releases:
        def __init__(self) -> None:
            self.channels: list[str] = []

        def resolve(self, channel: str, arch: str) -> SnapRelease:
            self.channels.append(channel)
            version = "4.0.2" if channel == "4/stable" else "3.6.4"
            return SnapRelease(version, 1)

    releases = Releases()
    result, _, root = _plan(
        project,
        monkeypatch,
        _dependencies(releases=releases),
        juju_channel="4/stable",
    )

    assert result.ret == 6
    assert releases.channels == ["4/stable", "3/stable", "3/stable"]
    assert (
        "major.minor versions"
        in _properties(root, "charm_qa:planning:failure:")["charm_qa:planning:failure:message"][0]
    )


def test_unknown_test_name_is_a_usage_error(project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_spec(project)
    spec = project.path / "spec.yaml"
    spec.write_text(spec.read_text().replace("test_deploy", "test_missing"))

    result, output, _ = _plan(project, monkeypatch)

    assert result.ret == 4
    assert not output.exists()


def test_locked_execution_fails_before_running_tests(project: pytest.Pytester) -> None:
    _write_spec(project)
    result = project.runpytest_inprocess("--spec", "spec.yaml", "--locked")
    assert result.ret == 4
    result.stderr.fnmatch_lines(["*Locked execution is unavailable*"])


@pytest.mark.parametrize(
    "args",
    [
        ("--spec", "spec.yaml", "--plan-only"),
        ("--spec", "spec.yaml", "--plan-output", "plan.yaml"),
        ("--plan-only", "--plan-output", "plan.yaml"),
        ("--spec", "spec.yaml", "--plan-only", "--plan-output", "plan.yaml", "--locked"),
        ("--spec", "spec.yaml", "--plan-only", "--plan-output", "plan.yaml", "--test-observer-api", "https://to"),
    ],
)
def test_invalid_options_are_usage_errors(project: pytest.Pytester, args: tuple[str, ...]) -> None:
    _write_spec(project)

    assert project.runpytest_inprocess(*args).ret == 4


class _Response:
    def __init__(self, status: int = 200, payload: dict[str, Any] | None = None) -> None:
        self.status = status
        self.payload = payload or {}

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status}")

    def json(self) -> dict[str, Any]:
        return self.payload


class _Session:
    def __init__(self, response: _Response | Exception) -> None:
        self.response = response
        self.requests: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, headers: dict[str, str], timeout: float) -> _Response:
        self.requests.append((url, headers))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _channel_map(*entries: tuple[str, str, str, int]) -> dict[str, Any]:
    return {
        "channel-map": [
            {"channel": {"name": name, "architecture": arch}, "version": version, "revision": revision}
            for name, arch, version, revision in entries
        ]
    }


def test_snap_store_resolves_channel_and_architecture() -> None:
    session = _Session(
        _Response(payload=_channel_map(("3/stable", "amd64", "3.6.4", 10), ("3/stable", "arm64", "3.6.4", 11)))
    )
    releases = SnapStoreJujuReleases(session=session)  # type: ignore[arg-type]

    assert releases.resolve("3/stable", "arm64") == SnapRelease("3.6.4", 11)
    assert releases.resolve("3/stable", "amd64") == SnapRelease("3.6.4", 10)
    assert session.requests == [("https://api.snapcraft.io/v2/snaps/info/juju", {"Snap-Device-Series": "16"})]


def test_snap_store_missing_channel_is_rejected() -> None:
    releases = SnapStoreJujuReleases(session=_Session(_Response(payload=_channel_map())))  # type: ignore[arg-type]

    with pytest.raises(plan_only.PlanRejectedError) as excinfo:
        releases.resolve("3/stable", "amd64")

    assert excinfo.value.category == "incompatible_juju"


def test_snap_store_verifies_revision_and_channel() -> None:
    class Session(_Session):
        def __init__(self) -> None:
            super().__init__(
                _Response(
                    payload={
                        **_channel_map(("3/stable", "amd64", "3.6.4", 100), ("3/candidate", "amd64", "3.6.3", 90)),
                        "snap-id": "id",
                    }
                )
            )
            self.actions: list[dict[str, Any]] = []

        def post(self, url: str, headers: dict[str, str], json: dict[str, Any], timeout: float) -> _Response:
            self.actions.append({"url": url, "headers": headers, **json})
            action = json["actions"][0]
            if action["channel"] != "3/stable" or action["revision"] != 90:
                return _Response(payload={"results": [{"result": "error", "error": {"code": "revision-not-found"}}]})
            return _Response(
                payload={
                    "results": [
                        {
                            "result": "download",
                            "effective-channel": "3/stable",
                            "released-at": "2026-01-01T00:00:00Z",
                            "snap": {"name": "juju", "revision": 90, "version": "3.6.3", "architectures": ["amd64"]},
                        }
                    ]
                }
            )

    session = Session()
    releases = SnapStoreJujuReleases(session=session)  # type: ignore[arg-type]
    assert releases.resolve_pinned("3/stable", "amd64", "3.6.3", 90) == SnapRelease("3.6.3", 90)
    assert session.actions[0]["actions"][0]["channel"] == "3/stable"
    assert session.actions[0]["headers"]["Snap-Device-Architecture"] == "amd64"
    assert releases.resolve_pinned("3/stable", "amd64", "3.6.3", None) == SnapRelease("3.6.3", 90)
    with pytest.raises(plan_only.PlanRejectedError):
        releases.resolve_pinned("3/stable", "amd64", "3.6.2", 90)
    with pytest.raises(plan_only.PlanRejectedError):
        releases.resolve_pinned("4/stable", "amd64", "3.6.3", 90)


@pytest.mark.parametrize(
    "metadata",
    [
        {"architectures": ["arm64"], "effective-channel": "3/stable", "released-at": "2026-01-01T00:00:00Z"},
        {"architectures": ["amd64"], "effective-channel": None, "released-at": None},
        {"architectures": ["amd64"], "effective-channel": "4/stable", "released-at": "2026-01-01T00:00:00Z"},
    ],
)
def test_snap_store_rejects_revisions_without_matching_release_evidence(metadata: dict[str, Any]) -> None:
    class Session(_Session):
        def post(self, url: str, headers: dict[str, str], json: dict[str, Any], timeout: float) -> _Response:
            return _Response(
                payload={
                    "results": [
                        {
                            "result": "download",
                            "effective-channel": metadata["effective-channel"],
                            "released-at": metadata["released-at"],
                            "snap": {
                                "name": "juju",
                                "revision": 90,
                                "version": "3.6.3",
                                "architectures": metadata["architectures"],
                            },
                        }
                    ]
                }
            )

    session = Session(_Response(payload={**_channel_map(("3/stable", "amd64", "3.6.4", 100)), "snap-id": "id"}))
    releases = SnapStoreJujuReleases(session=session)  # type: ignore[arg-type]
    with pytest.raises(plan_only.PlanRejectedError):
        releases.resolve_pinned("3/stable", "amd64", "3.6.3", 90)


@pytest.mark.parametrize("response", [_Response(status=429), _Response(status=503), requests.ConnectionError("down")])
def test_snap_store_failures_are_infrastructure_errors(response: _Response | Exception) -> None:
    releases = SnapStoreJujuReleases(session=_Session(response))  # type: ignore[arg-type]

    with pytest.raises(plan_only.PlanInfrastructureError):
        releases.resolve("3/stable", "amd64")
