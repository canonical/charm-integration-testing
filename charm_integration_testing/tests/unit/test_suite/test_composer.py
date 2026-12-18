# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
import yaml
from test_suite.composer import CompositionRejectedError, compose
from test_suite.spec import ModelRole, Spec

from bundle_builder_x import (
    Application,
    ApplicationEndpoint,
    Bundle,
    Charm,
    CharmChannel,
    CharmEndpoint,
    CrossModelIntegration,
    EndpointType,
    JujuVersion,
    Solution,
    SpecFile,
)
from environment_provisioner.models import Provisioning


class _Solver:
    def __init__(
        self,
        *,
        with_offer: bool = False,
        selected_optional: set[str] | None = None,
        endpoint_definitions: dict[str, dict[str, CharmEndpoint]] | None = None,
    ) -> None:
        self.spec: SpecFile | None = None
        self.specs: list[SpecFile] = []
        self.with_offer = with_offer
        self.selected_optional = selected_optional or set()
        self.endpoint_definitions = endpoint_definitions or {}

    def build(self, spec: SpecFile) -> Solution:
        self.spec = spec
        self.specs.append(spec)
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
                        endpoints=self.endpoint_definitions.get(app.charm, {}),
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
                    juju_version=(
                        JujuVersion.parse("3.6.4") if "/" in model.juju else JujuVersion.parse_concrete(model.juju)
                    ),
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
            "target": {
                "charm": "application",
                "requires": ["k8s"],
                "downgrade_revision": 9,
                "juju": "3/stable",
            },
            "neighbor": {"charm": "database", "requires": ["openstack"], "downgrade_revision": 8},
        }
    )
    solver = _Solver()

    result = compose(
        spec,
        _provisioning(),
        solver,
        prerequisites={"target": ["s3"]},
    )

    assert solver.spec is not None
    model = solver.spec.models[0]
    assert model.k8s == "required"
    assert model.juju == "3/stable"
    assert model.lxd == "optional"
    assert model.openstack == "required"
    assert model.s3 == "required"
    assert model.integration_mode == "none"
    assert set(model.applications) == {"application", "database"}
    assert result.plan.tests == ["test_deploy"]
    assert result.plan.target.downgrade_revision == 9
    assert result.plan.neighbor is not None
    assert result.plan.neighbor.downgrade_revision == 8
    assert set(result.plan.bundles) == {"target"}
    assert result.provisioning.target.k8s is not None
    assert result.provisioning.target.lxd is None
    assert result.provisioning.target.openstack is not None
    assert result.provisioning.target.s3 is not None
    assert result.provisioning.target.juju is not None
    assert result.provisioning.target.juju.version == "3.6.4"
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
    solver = _Solver(
        endpoint_definitions={
            "application": {"database": CharmEndpoint(type=EndpointType.PROVIDES, interface="database")},
            "database": {"database": CharmEndpoint(type=EndpointType.REQUIRES, interface="database")},
        }
    )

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


def test_compose_rejects_a_mismatched_explicit_juju_version() -> None:
    spec = Spec.model_validate({"target": {"charm": "application", "juju": "3.6.4"}})

    with pytest.raises(CompositionRejectedError, match="version selectors conflict"):
        compose(
            spec,
            _provisioning(),
            _Solver(),
            juju_versions={"target": "3.6.5"},
        )


def test_compose_uses_and_records_an_explicit_juju_version_without_normalizing_suffix() -> None:
    spec = Spec.model_validate({"target": {"charm": "application", "juju": "3.6.4-beta1"}})

    result = compose(spec, _provisioning(), _Solver())

    assert result.builder_spec.models[0].juju == "3.6.4-beta1"
    assert result.provisioning.target.juju is not None
    assert result.provisioning.target.juju.version == "3.6.4-beta1"


def test_compose_retains_an_offered_optional_capability_selected_by_builder() -> None:
    spec = Spec.model_validate({"target": {"charm": "application"}})
    offered = _provisioning()

    result = compose(
        spec,
        offered,
        _Solver(selected_optional={"lxd"}),
    )

    assert result.builder_spec.models[0].juju == "3/stable"
    assert result.provisioning.target.juju is not None
    assert result.provisioning.target.juju.version == "3.6.4"
    assert result.provisioning.target.lxd == offered.target.lxd


@pytest.mark.parametrize(
    ("topology", "target_endpoint"),
    [("cross-model", None), ("single-model", "database")],
)
def test_compose_resolves_unspecified_endpoints_before_final_build(topology: str, target_endpoint: str | None) -> None:
    spec = Spec.model_validate(
        {
            "topology": topology,
            "target": {"charm": "application", "endpoint": target_endpoint},
            "neighbor": {"charm": "database"},
        }
    )
    solver = _Solver(
        endpoint_definitions={
            "application": {"database": CharmEndpoint(type=EndpointType.PROVIDES, interface="sql")},
            "database": {"postgresql": CharmEndpoint(type=EndpointType.REQUIRES, interface="sql")},
        }
    )
    juju_versions: dict[ModelRole, str] = {"target": "3.6.4"}
    if topology != "single-model":
        juju_versions["neighbor"] = "3.6.4"

    result = compose(spec, _provisioning(), solver, juju_versions=juju_versions)

    assert len(solver.specs) == 2
    target_model = solver.specs[-1].models[0]
    assert target_model.integrations[0].endpoint == "database"
    assert target_model.integrations[0].remote_endpoint == "postgresql"
    assert result.plan.target.endpoint == "database"
    assert result.plan.neighbor is not None
    assert result.plan.neighbor.endpoint == "postgresql"


def test_compose_rejects_ambiguous_endpoint_resolution() -> None:
    spec = Spec.model_validate(
        {
            "topology": "cross-model",
            "target": {"charm": "application"},
            "neighbor": {"charm": "database"},
        }
    )
    solver = _Solver(
        endpoint_definitions={
            "application": {
                "db": CharmEndpoint(type=EndpointType.PROVIDES, interface="sql"),
                "sql": CharmEndpoint(type=EndpointType.PROVIDES, interface="sql"),
            },
            "database": {"postgresql": CharmEndpoint(type=EndpointType.REQUIRES, interface="sql")},
        }
    )

    with pytest.raises(CompositionRejectedError, match="2 matching pairs"):
        compose(
            spec,
            _provisioning(),
            solver,
            juju_versions={"target": "3.6.4", "neighbor": "3.6.4"},
        )

    assert len(solver.specs) == 1


def test_compose_preserves_verified_bundle_overlays() -> None:
    spec = Spec.model_validate(
        {
            "topology": "cross-model",
            "target": {"charm": "application", "endpoint": "database"},
            "neighbor": {"charm": "database", "application": "client", "endpoint": "database"},
        }
    )
    solver = _Solver(
        with_offer=True,
        endpoint_definitions={
            "application": {"database": CharmEndpoint(type=EndpointType.PROVIDES, interface="database")},
            "database": {"database": CharmEndpoint(type=EndpointType.REQUIRES, interface="database")},
        },
    )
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
        _Solver(
            with_offer=True,
            endpoint_definitions={
                "application": {"database": CharmEndpoint(type=EndpointType.PROVIDES, interface="database")},
                "database": {"database": CharmEndpoint(type=EndpointType.REQUIRES, interface="database")},
            },
        ),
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
