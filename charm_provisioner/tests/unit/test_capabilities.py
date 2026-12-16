# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest

from charm_provisioner.capabilities import project_capabilities
from charm_provisioner.models import EnvironmentRecipe, Provisioning


@pytest.mark.parametrize(
    ("services", "expected"),
    [
        ({}, set()),
        ({"k8s": {"mode": "local"}}, {"k8s-api"}),
        ({"lxd": {"mode": "remote", "config": "env:UNSET_LXD"}}, {"lxd-api"}),
        ({"openstack": {"mode": "remote", "config": "file:/not-mounted/clouds.yaml"}}, {"o7k-api"}),
        ({"s3": {"mode": "local"}}, {"s3-api"}),
        (
            {"k8s": {"mode": "remote", "kubeconfig": "env:UNSET_KUBECONFIG"}, "s3": {"mode": "local"}},
            {"k8s-api", "s3-api"},
        ),
    ],
)
def test_projection_reports_only_declared_services(services: dict[str, object], expected: set[str]) -> None:
    recipe = EnvironmentRecipe.model_validate({"arch": "arm64", **services})
    before = recipe.model_dump()

    projected = project_capabilities(recipe)

    assert projected.arch == "arm64"
    assert projected.features == expected
    assert recipe.model_dump() == before


def test_roles_are_projected_separately_and_features_serialize_in_stable_order() -> None:
    provisioning = Provisioning.model_validate(
        {
            "version": 1,
            "host": {"arch": "amd64"},
            "target": {
                "arch": "amd64",
                "k8s": {"mode": "local"},
                "lxd": {"mode": "local"},
                "s3": {"mode": "local"},
            },
            "neighbor": {"arch": "arm64", "openstack": {"mode": "remote", "config": "env:NEIGHBOR_OPENSTACK"}},
        }
    )
    assert provisioning.neighbor is not None

    target = project_capabilities(provisioning.target)
    neighbor = project_capabilities(provisioning.neighbor)

    assert target.model_dump(mode="json") == {"arch": "amd64", "features": ["k8s-api", "lxd-api", "s3-api"]}
    assert neighbor.model_dump(mode="json") == {"arch": "arm64", "features": ["o7k-api"]}
