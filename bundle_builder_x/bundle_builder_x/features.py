# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Validation and interpretation of model capabilities."""

_SUBSTRATES = frozenset({"k8s-api", "lxd-api", "o7k-api"})


def substrate_platform(features: frozenset[str]) -> str:
    """Validate offered capabilities and return their substrate platform."""
    if any(not feature or feature != feature.strip() or "=" in feature or feature == "juju" for feature in features):
        raise ValueError(
            "features must contain only non-empty capability names without surrounding whitespace, excluding juju"
        )
    substrates = features.intersection(_SUBSTRATES)
    if len(substrates) != 1:
        raise ValueError("features must contain exactly one substrate")
    return "kubernetes" if "k8s-api" in features else "machine"
