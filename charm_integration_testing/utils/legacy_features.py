# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from juju import JujuVersion


def legacy_offered_features(platform: str, arch: str, juju_version: JujuVersion) -> frozenset[str]:
    # Explicit offered features will replace this adapter in #1431.
    substrate = {"kubernetes": "k8s-api", "machine": "lxd-api"}[platform]
    return frozenset({substrate, f"arch={arch}", f"juju={juju_version}", "juju", "s3-api"})
