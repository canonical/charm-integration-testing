# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Recipes accepted in both offered and selected provisioning documents."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Architecture = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]*$")]
JujuVersion = Annotated[str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.+-]+)?$")]
PrivateReference = Annotated[
    str,
    StringConstraints(pattern=r"^(env:[A-Za-z_][A-Za-z0-9_]*|file:[^\x00-\x1f\x7f]+)$"),
]
ConfigValue = str | int | float | bool


class _RecipeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, strict=True, hide_input_in_errors=True)


class LocalService(_RecipeModel):
    mode: Literal["local"]


class RemoteService(_RecipeModel):
    mode: Literal["remote"]
    config: PrivateReference


class RemoteKubernetes(_RecipeModel):
    mode: Literal["remote"]
    kubeconfig: PrivateReference


Service = Annotated[LocalService | RemoteService, Field(discriminator="mode")]
KubernetesService = Annotated[LocalService | RemoteKubernetes, Field(discriminator="mode")]


class JujuSettings(_RecipeModel):
    version: JujuVersion | None = None
    bootstrap_config: dict[str, ConfigValue] | PrivateReference = Field(default_factory=dict, alias="bootstrap-config")
    bootstrap_constraints: dict[str, ConfigValue] = Field(default_factory=dict, alias="bootstrap-constraints")
    model_config_values: dict[str, ConfigValue] | PrivateReference = Field(default_factory=dict, alias="model-config")


class HostRecipe(_RecipeModel):
    arch: Architecture


class EnvironmentRecipe(_RecipeModel):
    """One environment's declared services, also embedded in scheduler catalogues."""

    arch: Architecture
    k8s: KubernetesService | None = None
    lxd: Service | None = None
    openstack: RemoteService | None = None
    s3: Service | None = None
    juju: JujuSettings | None = None


class Provisioning(_RecipeModel):
    version: Annotated[int, Field(ge=1, le=1)]
    host: HostRecipe
    target: EnvironmentRecipe
    neighbor: EnvironmentRecipe | None = None
