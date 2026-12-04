# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from .juju_version import JujuVersion

_SUBSTRATE_PLATFORMS = {"k8s-api": "kubernetes", "lxd-api": "machine", "o7k-api": "machine"}


def valued_feature(key: str, value: str) -> str:
    """Format a feature with a value."""
    return f"{key}={value}"


def feature_value(features: frozenset[str], key: str) -> str:
    """Return the single non-empty value for a feature key."""
    prefix = f"{key}="
    values = [feature.removeprefix(prefix) for feature in features if feature.startswith(prefix)]
    if len(values) != 1 or not values[0]:
        raise ValueError(f"features must contain exactly one non-empty {key}= value")
    return values[0]


def validate_model_features(features: frozenset[str], *, allow_channel: bool = False) -> tuple[str, str, str]:
    """Validate a role's features and return its substrate, architecture and Juju input."""
    substrates = features.intersection(_SUBSTRATE_PLATFORMS)
    if len(substrates) != 1:
        raise ValueError("features must contain exactly one substrate")
    arch = feature_value(features, "arch")
    juju = feature_value(features, "juju")
    if not (allow_channel and "/" in juju):
        JujuVersion.parse(juju)
    return _SUBSTRATE_PLATFORMS[next(iter(substrates))], arch, juju


def model_features(features: frozenset[str]) -> tuple[str, str, JujuVersion]:
    """Return a role's platform, architecture and resolved Juju version."""
    platform, arch, juju = validate_model_features(features)
    return platform, arch, JujuVersion.parse(juju)
