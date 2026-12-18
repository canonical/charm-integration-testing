# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Offline composition through the real bundle solver and YAML exporter."""

import pytest
import yaml
from test_suite.composer import compose
from test_suite.spec import Spec

from bundle_builder_x import (
    BundleBuilder,
    Charm,
    CharmChannel,
    CharmEndpoint,
    CharmhubClient,
    CharmReleaseNotFoundException,
    EndpointType,
    JujuVersion,
)
from bundle_builder_x.charm import CharmAssumesEntry
from bundle_builder_x.snapstore import SnapstoreClient
from environment_provisioner.models import Provisioning


class _Snapstore(SnapstoreClient):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str, str | None]] = []

    def resolve_snap_version(self, snap: str, channel: str, architecture: str | None = None) -> str:
        self.calls.append((snap, channel, architecture))
        return "3.6.4-beta1" if channel == "3/stable" else "4.1.0+c7c73d7"


class _Catalog(CharmhubClient):
    def __init__(self, neighbor_arch: str) -> None:
        super().__init__()
        self.charms = {
            "database": Charm(
                name="database",
                channel="1/stable",
                revision=20,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                endpoints={
                    "database": CharmEndpoint(type=EndpointType.PROVIDES, interface="sql", optional=True),
                },
                assumes=CharmAssumesEntry(
                    all_of=frozenset({CharmAssumesEntry(feature="k8s-api"), CharmAssumesEntry(feature="s3-api")})
                ),
            ),
            "client": Charm(
                name="client",
                channel="1/stable",
                revision=30,
                ubuntu_version="22.04",
                ubuntu_arch=neighbor_arch,
                endpoints={
                    "sql": CharmEndpoint(type=EndpointType.REQUIRES, interface="sql", optional=True),
                },
                assumes=CharmAssumesEntry(feature="lxd-api"),
            ),
        }

    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion | None = None,
        platform: str | None = None,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
        features: frozenset[str] | None = None,
    ) -> Charm:
        charm = self.charms.get(charm_name)
        if (
            charm is None
            or charm.ubuntu_arch != ubuntu_arch
            or charm_revision not in (None, charm.revision)
            or charm_track not in (None, charm.channel.explicit_track)
            or charm_risk not in (None, charm.channel.risk)
            or charm_branch not in (None, "", charm.channel.branch)
            or ubuntu_version not in (None, charm.ubuntu_version)
        ):
            raise CharmReleaseNotFoundException(f"No matching offline release of {charm_name}")
        return self._ensure_compatibility(charm, juju_version, platform, features)

    def get_charm_channels(self, charm_name: str) -> list[CharmChannel]:
        return [self.charms[charm_name].channel]

    def find_charms(
        self,
        provides: str | None = None,
        requires: str | None = None,
        platform: str | None = None,
    ) -> set[str]:
        return set()


@pytest.mark.parametrize("topology", ["single-model", "cross-model", "cross-controller"])
def test_compose_with_real_builder_selects_capabilities_endpoints_and_recipes(topology: str) -> None:
    # GIVEN offline releases whose assumptions need an offered optional service
    cross_model = topology != "single-model"
    catalog = _Catalog(neighbor_arch="arm64" if cross_model else "amd64")
    spec = Spec.model_validate(
        {
            "topology": topology,
            "target": {
                "charm": "database",
                "requires": ["k8s"],
                "endpoint": None if cross_model else "database",
                "juju": "3/stable",
            },
            "neighbor": {
                "charm": "client",
                "requires": ["lxd"],
                "juju": "4/stable" if cross_model else "3/stable",
            },
        }
    )
    recipe = {
        "arch": "amd64",
        "k8s": {"mode": "local"},
        "lxd": {"mode": "local"},
        "openstack": {"mode": "remote", "config": "env:OPENSTACK"},
        "s3": {"mode": "local"},
        "juju": {"model-config": {"logging-config": "INFO"}},
    }
    offered = Provisioning.model_validate(
        {
            "version": 1,
            "host": {"arch": "amd64"},
            "target": recipe,
            "neighbor": {**recipe, "arch": "arm64", "k8s": None} if cross_model else None,
        }
    )

    # WHEN the composer drives discovery, endpoint inference and the final real solve
    snapstore = _Snapstore()
    result = compose(spec, offered, BundleBuilder(catalog, snapstore))

    # THEN named decisions reach the solver and optional S3 survives its optimization
    target_model = result.builder_spec.models[0]
    assert target_model.k8s == "required"
    assert target_model.lxd == ("optional" if cross_model else "required")
    assert target_model.s3 == target_model.openstack == "optional"
    assert result.provisioning.target.k8s == offered.target.k8s
    assert result.provisioning.target.s3 == offered.target.s3
    assert (result.provisioning.target.lxd is not None) == (not cross_model)
    assert result.provisioning.target.openstack is None
    assert result.provisioning.target.juju is not None
    assert result.provisioning.target.juju.version == "3.6.4-beta1"
    assert result.provisioning.target.juju.model_config_values == {"logging-config": "INFO"}
    selected_recipe = result.provisioning.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert selected_recipe["target"]["juju"]["version"] == "3.6.4-beta1"
    assert offered.target.openstack is not None
    assert result.plan.target.endpoint == "database"
    assert result.plan.neighbor is not None
    assert result.plan.neighbor.endpoint == "sql"

    # AND deployment documents contain the selected relation, including CMR offers/consumes
    documents = list(yaml.safe_load_all(result.plan.bundles["target"]))
    assert documents[0]["applications"]["database"]["scale"] == 1
    assert documents[0]["applications"]["database"]["revision"] == 20
    if cross_model:
        assert result.builder_spec.models[1].k8s is None
        assert result.builder_spec.models[1].lxd == "required"
        assert result.provisioning.neighbor is not None
        assert result.provisioning.neighbor.juju is not None
        assert result.provisioning.neighbor.juju.version == "4.1.0+c7c73d7"
        assert selected_recipe["neighbor"]["juju"]["version"] == "4.1.0+c7c73d7"
        assert ("juju", "3/stable", "amd64") in snapstore.calls
        assert ("juju", "4/stable", "arm64") in snapstore.calls
        assert result.provisioning.neighbor.lxd is not None
        assert result.provisioning.neighbor.k8s is result.provisioning.neighbor.s3 is None
        assert result.provisioning.neighbor.openstack is None
        assert documents[1]["applications"]["database"]["offers"]
        neighbor_bundle = yaml.safe_load(result.plan.bundles["neighbor"])
        assert neighbor_bundle["saas"]
        assert neighbor_bundle["relations"]
        assert neighbor_bundle["applications"]["client"]["num_units"] == 1
        assert neighbor_bundle["applications"]["client"]["revision"] == 30
    else:
        assert set(result.plan.bundles) == {"target"}
        assert result.provisioning.neighbor is None
        assert documents[0]["relations"] == [["client:sql", "database:database"]]

    # AND real exported bundles can be verified without losing their offer overlays
    selected_spec = spec.model_copy(update={"bundles": {role: f"{role}.yaml" for role in result.plan.bundles}})
    restored = compose(
        selected_spec,
        offered,
        BundleBuilder(catalog, _Snapstore()),
        selected_bundles=result.plan.bundles,
    )
    assert restored.plan == result.plan
    assert restored.provisioning == result.provisioning
