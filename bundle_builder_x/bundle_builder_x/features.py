# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import re

from .juju_version import JujuVersion

_SUBSTRATES = frozenset({"k8s-api", "lxd-api", "o7k-api"})


def model_features(features: frozenset[str]) -> tuple[str, str, JujuVersion]:
    """Validate a role's features and return its platform, architecture and Juju version."""
    substrates = features.intersection(_SUBSTRATES)
    if len(substrates) != 1:
        raise ValueError("features must contain exactly one substrate")
    values = {}
    for key in ("arch", "juju"):
        matches = [feature.removeprefix(f"{key}=") for feature in features if feature.startswith(f"{key}=")]
        if len(matches) != 1 or not matches[0]:
            raise ValueError(f"features must contain exactly one non-empty {key}= value")
        values[key] = matches[0]
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.+-]+)?", values["juju"], re.ASCII):
        raise ValueError("juju= must contain a concrete major.minor.patch version")
    return "kubernetes" if "k8s-api" in features else "machine", values["arch"], JujuVersion.parse(values["juju"])
