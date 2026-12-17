# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
import yaml
from test_suite.composer import CompositionRejectedError, compose
from test_suite.environment import Environment, EnvironmentContext, bind_environments
from test_suite.plan import Plan
from test_suite.spec import Spec

from bundle_builder_x import (
    Application,
    ApplicationEndpoint,
    Bundle,
    Charm,
    CharmChannel,
    CrossModelIntegration,
    JujuVersion,
    Solution,
    SpecFile,
)
from environment_provisioner.models import Provisioning


class _Solver:
    def __init__(self, *, with_offer: bool = False, selected_optional: set[str] | None = None) -> None:
        self.spec: SpecFile | None = None
        self.with_offer = with_offer
        self.selected_optional = selected_optional or set()

    def build(self, spec: SpecFile) -> Solution:
        self.spec = spec
        models = getattr(spec, "models")
        bundles = []
        for model in models:
            applications = {
                name: Application(
                    charm=Charm(
                        name=app.charm,
                        channel=CharmChannel.model_validate(app.channel or "latest/stable"),
                        revision=app.revision or 1,
                        ubuntu_version=app.base or "22.04",
                        ubuntu_arch=model.arch,
                        endpoints={},
                    )
                )
                for name, app in model.applications.items()
            }

            def selected(name: str) -> bool:
                return getattr(model, name) == "required" or (
                    getattr(model, name) == "optional" and name in self.selected_optional
                )

            k8s = selected("k8s")
            cross_model_integrations = []
            if self.with_offer and model.name == "target":
                app_name = next(iter(applications))
                cross_model_integrations.append(
                    CrossModelIntegration(
                        local=ApplicationEndpoint(application=app_name, endpoint="database"),
                        local_role="provides",
                        remote_model="neighbor",
                        remote_application="client",
                        remote_endpoint="database",
                        offer_name="database-offer",
                    )
                )
            bundles.append(
                Bundle(
                    model=model.name,
                    controller=model.controller,
                    applications=applications,
                    integrations=set(),
                    cross_model_integrations=cross_model_integrations,
                    platform="kubernetes" if k8s else "machine",
                    arch=model.arch,
                    juju_version=JujuVersion.parse(model.juju),
                    k8s=k8s,
                    lxd=selected("lxd"),
                    openstack=selected("openstack"),
                    s3=selected("s3"),
                )
            )
        return Solution(bundles=bundles)


def _provisioning() -> Provisioning:
    return Provisioning.model_validate(
        {
            "version": 1,
            "host": {"arch": "amd64"},
            "target": {
                "arch": "amd64",
                "k8s": {"mode": "local"},
                "lxd": {"mode": "local"},
                "openstack": {"mode": "remote", "config": "env:OPENSTACK"},
                "s3": {"mode": "local"},
            },
            "neighbor": {
                "arch": "arm64",
                "lxd": {"mode": "local"},
                "openstack": {"mode": "remote", "config": "env:NEIGHBOR_OPENSTACK"},
                "s3": {"mode": "local"},
            },
        }
    )


def test_compose_uses_shared_model_requirements_and_selected_capabilities() -> None:
    spec = Spec.model_validate(
        {
            "topology": "single-model",
            "tests": ["test_deploy"],
            "target": {"charm": "application", "requires": ["k8s"], "downgrade_revision": 9},
            "neighbor": {"charm": "database", "requires": ["openstack"]},
        }
    )
    solver = _Solver()

    result = compose(
        spec,
        _provisioning(),
        solver,
        juju_versions={"target": "3.6.4"},
        prerequisites={"target": ["s3"]},
    )

    assert solver.spec is not None
    model = solver.spec.models[0]
    assert model.k8s == "required"
    assert model.lxd == "optional"
    assert model.openstack == "required"
    assert model.s3 == "required"
    assert model.integration_mode == "none"
    assert set(model.applications) == {"application", "database"}
    assert result.plan.tests == ["test_deploy"]
    assert result.plan.target.downgrade_revision == 9
    assert set(result.plan.bundles) == {"target"}
    assert result.provisioning.target.k8s is not None
    assert result.provisioning.target.lxd is None
    assert result.provisioning.target.openstack is not None
    assert result.provisioning.target.s3 is not None
    assert result.provisioning.neighbor is None
    assert _provisioning().target.lxd is not None


def test_compose_keeps_cross_model_offers_and_projects_selected_recipe() -> None:
    spec = Spec.model_validate(
        {
            "topology": "cross-controller",
            "target": {"charm": "application", "endpoint": "database", "requires": ["k8s"]},
            "neighbor": {"charm": "database", "application": "client", "endpoint": "database"},
        }
    )
    solver = _Solver()

    result = compose(
        spec,
        _provisioning(),
        solver,
        juju_versions={"target": "3.6.4", "neighbor": "3.6.4"},
        prerequisites={"target": ["s3"], "neighbor": ["openstack"]},
    )

    assert solver.spec is not None
    target, neighbor = solver.spec.models
    assert target.k8s == "required" and target.s3 == "required"
    assert target.lxd == "optional" and target.openstack == "optional"
    assert neighbor.openstack == "required"
    assert neighbor.k8s is None and neighbor.lxd == "optional"
    integration = target.integrations[0]
    assert integration.remote_model == "neighbor"
    assert integration.remote_controller == "neighbor-controller"
    assert result.provisioning.target.lxd is None
    assert result.provisioning.target.openstack is None
    assert result.provisioning.neighbor is not None
    assert result.provisioning.neighbor.openstack is not None
    assert result.provisioning.neighbor.lxd is None


def test_compose_rejects_required_capability_not_offered_before_building() -> None:
    spec = Spec.model_validate({"target": {"charm": "application", "requires": ["s3"]}})
    offered = _provisioning().model_copy(update={"target": _provisioning().target.model_copy(update={"s3": None})})
    solver = _Solver()

    with pytest.raises(CompositionRejectedError, match="not offered"):
        compose(spec, offered, solver, juju_versions={"target": "3.6.4"})

    assert solver.spec is None


def test_compose_retains_an_offered_optional_capability_selected_by_builder() -> None:
    spec = Spec.model_validate({"target": {"charm": "application"}})
    offered = _provisioning()

    result = compose(
        spec,
        offered,
        _Solver(selected_optional={"lxd"}),
        juju_versions={"target": "3.6.4"},
    )

    assert result.provisioning.target.lxd == offered.target.lxd


def test_compose_preserves_verified_bundle_overlays() -> None:
    spec = Spec.model_validate(
        {
            "topology": "cross-model",
            "target": {"charm": "application", "endpoint": "database"},
            "neighbor": {"charm": "database", "application": "client", "endpoint": "database"},
        }
    )
    solver = _Solver(with_offer=True)
    offered = _provisioning()
    initial = compose(
        spec,
        offered,
        solver,
        juju_versions={"target": "3.6.4", "neighbor": "3.6.4"},
    )
    target_bundle = initial.plan.bundles["target"]
    assert len(list(yaml.safe_load_all(target_bundle))) == 2
    selected_spec = spec.model_copy(update={"bundles": {"target": "selected-target.yaml"}})

    result = compose(
        selected_spec,
        offered,
        _Solver(with_offer=True),
        juju_versions={"target": "3.6.4", "neighbor": "3.6.4"},
        selected_bundles={"target": target_bundle},
    )

    assert result.plan.bundles["target"] == target_bundle


def test_compose_rejects_selected_bundle_with_unverified_changes() -> None:
    spec = Spec.model_validate({"target": {"charm": "application"}})
    offered = _provisioning()
    original = compose(spec, offered, _Solver(), juju_versions={"target": "3.6.4"}).plan.bundles["target"]
    documents = list(yaml.safe_load_all(original))
    documents[0]["applications"]["application"]["options"] = {"unverified": True}
    changed = yaml.safe_dump(documents[0], sort_keys=True)
    selected_spec = spec.model_copy(update={"bundles": {"target": "selected.yaml"}})

    with pytest.raises(CompositionRejectedError, match="cannot verify selected"):
        compose(
            selected_spec,
            offered,
            _Solver(),
            juju_versions={"target": "3.6.4"},
            selected_bundles={"target": changed},
        )


def test_bind_environments_allows_same_context_for_cross_model_roles() -> None:
    plan = Plan(
        topology="cross-model",
        target={"application": "application"},
        neighbor={"application": "database"},
        bundles={
            "target": "applications: {application: {charm: application}}",
            "neighbor": "applications: {database: {charm: database}}",
        },
    )
    environment = Environment(environments={"shared": EnvironmentContext(cloud="local", juju_data="env:JUJU_DATA")})

    assert bind_environments(
        plan,
        environment,
        target_environment="shared",
        neighbor_environment="shared",
    ) == {"target": environment.environments["shared"], "neighbor": environment.environments["shared"]}


def test_suite_spec_rejects_duplicate_test_selection() -> None:
    with pytest.raises(ValueError, match="tests must not contain duplicates"):
        Spec.model_validate({"tests": ["test_one", "test_one"], "target": {"charm": "application"}})


def test_plan_accepts_participant_application_in_an_overlay() -> None:
    plan = Plan(
        topology="cross-model",
        target={"application": "application"},
        neighbor={"application": "database"},
        bundles={
            "target": "applications: {application: {charm: application}}",
            "neighbor": "applications: {}\n---\napplications: {database: {charm: database}}",
        },
    )

    assert plan.neighbor is not None
    assert plan.neighbor.application == "database"


def test_provisioning_rejects_unscoped_remote_credentials() -> None:
    with pytest.raises(ValueError):
        Provisioning.model_validate(
            {
                "version": 1,
                "host": {"arch": "amd64"},
                "target": {
                    "arch": "amd64",
                    "openstack": {"mode": "remote", "config": "secret-value"},
                },
            }
        )


def test_cross_model_environment_binding_requires_both_roles() -> None:
    plan = Plan(
        topology="cross-model",
        target={"application": "application"},
        neighbor={"application": "database"},
        bundles={
            "target": "applications: {application: {charm: application}}",
            "neighbor": "applications: {database: {charm: database}}",
        },
    )
    environment = Environment(environments={"target": {"cloud": "local"}})

    with pytest.raises(ValueError, match="requires a neighbor environment binding"):
        bind_environments(plan, environment, target_environment="target")
