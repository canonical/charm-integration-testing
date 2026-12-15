# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Available host and model capabilities for a candidate environment."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64", "ppc64el", "riscv64", "s390x"})
SUBSTRATE_CAPABILITIES = ("k8s-api", "lxd-api", "o7k-api")
CAPABILITIES = (*SUBSTRATE_CAPABILITIES, "s3-api")
_STRICT = ConfigDict(extra="forbid", frozen=True, strict=True, validate_by_name=True, validate_by_alias=True)


def _validate_arch(value: str) -> str:
    if value not in SUPPORTED_ARCHITECTURES:
        raise ValueError(f"architecture must be one of {sorted(SUPPORTED_ARCHITECTURES)}, got {value!r}")
    return value


Arch = Annotated[str, AfterValidator(_validate_arch)]


class HostEnvironmentSpec(BaseModel):
    model_config = _STRICT

    arch: Arch


class RoleEnvironmentSpec(BaseModel):
    model_config = _STRICT

    arch: Arch
    k8s_api: StrictBool = Field(default=False, alias="k8s-api")
    lxd_api: StrictBool = Field(default=False, alias="lxd-api")
    o7k_api: StrictBool = Field(default=False, alias="o7k-api")
    s3_api: StrictBool = Field(default=False, alias="s3-api")

    @property
    def capabilities(self) -> frozenset[str]:
        """Return the capabilities offered by this role."""
        return frozenset(name for name in CAPABILITIES if getattr(self, name.replace("-", "_")))

    @model_validator(mode="after")
    def _check_substrate(self) -> "RoleEnvironmentSpec":
        if not self.capabilities.intersection(SUBSTRATE_CAPABILITIES):
            raise ValueError("at least one substrate capability must be offered")
        return self


class EnvironmentSpec(BaseModel):
    """A versioned description of the capabilities available for planning."""

    model_config = _STRICT

    version: Literal[1] = 1
    host: HostEnvironmentSpec
    target: RoleEnvironmentSpec
    neighbor: RoleEnvironmentSpec | None = None

    @field_validator("version", mode="before")
    @classmethod
    def _check_version_type(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("version must be an integer")
        return value

    @classmethod
    def from_file(cls, path: Path) -> "EnvironmentSpec":
        """Load and validate an environment YAML file."""
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
