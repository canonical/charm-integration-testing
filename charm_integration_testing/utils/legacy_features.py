# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.


def legacy_offered_features(platform: str) -> frozenset[str]:
    # Explicit offered features will replace this adapter in #1431.
    substrate = {"kubernetes": "k8s-api", "machine": "lxd-api"}[platform]
    return frozenset({substrate, "s3-api"})
