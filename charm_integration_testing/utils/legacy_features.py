# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from juju import JujuVersion

from bundle_builder_x.features import valued_feature


def legacy_offered_features(platform: str, arch: str, juju_version: JujuVersion) -> frozenset[str]:
    # Explicit offered features will replace this adapter in #1431.
    substrate = {"kubernetes": "k8s-api", "machine": "lxd-api"}[platform]
    return frozenset(
        {substrate, valued_feature("arch", arch), valued_feature("juju", str(juju_version)), "juju", "s3-api"}
    )
