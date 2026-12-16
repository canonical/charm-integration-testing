# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Pure capability projection for one model environment."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_serializer

from .models import Architecture, EnvironmentRecipe

Capability = Literal["k8s-api", "lxd-api", "o7k-api", "s3-api"]


class EnvironmentCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    arch: Architecture
    features: frozenset[Capability]

    @field_serializer("features")
    def _serialize_features(self, features: frozenset[Capability]) -> list[Capability]:
        return sorted(features)


def project_capabilities(recipe: EnvironmentRecipe) -> EnvironmentCapabilities:
    """Project declared services without probing them or inferring additional services."""
    features: set[Capability] = set()
    if recipe.k8s is not None:
        features.add("k8s-api")
    if recipe.lxd is not None:
        features.add("lxd-api")
    if recipe.openstack is not None:
        features.add("o7k-api")
    if recipe.s3 is not None:
        features.add("s3-api")
    return EnvironmentCapabilities(arch=recipe.arch, features=frozenset(features))
