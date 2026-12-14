# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Translate model capabilities to and from Juju assumption features."""

from typing import TypedDict


class ModelCapabilities(TypedDict):
    k8s_api: bool
    lxd_api: bool
    o7k_api: bool
    s3_api: bool


_FEATURES = {
    "k8s_api": "k8s-api",
    "lxd_api": "lxd-api",
    "o7k_api": "o7k-api",
    "s3_api": "s3-api",
}


def capability_features(
    *, k8s_api: bool | None, lxd_api: bool | None, o7k_api: bool | None, s3_api: bool | None
) -> frozenset[str]:
    """Translate offered capabilities to Juju feature names."""
    offered = {"k8s_api": k8s_api, "lxd_api": lxd_api, "o7k_api": o7k_api, "s3_api": s3_api}
    return frozenset(feature for name, feature in _FEATURES.items() if offered[name])


def required_capabilities(features: frozenset[str]) -> ModelCapabilities:
    """Translate a selected set of Juju assumption features to model requirements."""
    return ModelCapabilities(
        k8s_api=_FEATURES["k8s_api"] in features,
        lxd_api=_FEATURES["lxd_api"] in features,
        o7k_api=_FEATURES["o7k_api"] in features,
        s3_api=_FEATURES["s3_api"] in features,
    )
