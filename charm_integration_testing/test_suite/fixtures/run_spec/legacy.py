# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Adapt run specs to the legacy platform-based execution and builder interfaces.

Remove this boundary with the platform options and legacy builder interface.
"""

from juju import JujuVersion

from test_suite.fixtures.run_spec.schema import NeighborAppSpec, TargetAppSpec


def legacy_platform(role: TargetAppSpec | NeighborAppSpec | None) -> str | None:
    if role is None:
        return None
    if role.k8s_api:
        return "kubernetes"
    if role.lxd_api or role.o7k_api:
        return "machine"
    return None


def legacy_model_features(platform: str, role: TargetAppSpec | NeighborAppSpec | None) -> frozenset[str]:
    if role is not None and role.k8s_api:
        substrate = "k8s-api"
    elif role is not None and role.lxd_api:
        substrate = "lxd-api"
    elif role is not None and role.o7k_api:
        substrate = "o7k-api"
    else:
        substrate = {"kubernetes": "k8s-api", "machine": "lxd-api"}[platform]
    return frozenset({substrate, "juju", "s3-api"})


def legacy_offered_features(
    platform: str, arch: str, juju_version: JujuVersion, role: TargetAppSpec | NeighborAppSpec | None = None
) -> frozenset[str]:
    return legacy_model_features(platform, role) | {f"arch={arch}", f"juju={juju_version}"}
