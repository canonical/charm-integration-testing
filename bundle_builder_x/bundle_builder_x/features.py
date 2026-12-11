# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Validation and interpretation of model capabilities."""

_SUBSTRATE_PLATFORMS = {"k8s-api": "kubernetes", "lxd-api": "machine", "o7k-api": "machine"}


def substrate_platform(features: frozenset[str]) -> str:
    """Validate offered capabilities and return their substrate platform."""
    if any(not feature or feature != feature.strip() or "=" in feature or feature == "juju" for feature in features):
        raise ValueError(
            "features must contain only non-empty capability names without surrounding whitespace, excluding juju"
        )
    substrates = features.intersection(_SUBSTRATE_PLATFORMS)
    if len(substrates) != 1:
        raise ValueError("features must contain exactly one substrate")
    return _SUBSTRATE_PLATFORMS[next(iter(substrates))]
