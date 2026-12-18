# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Resolved run plans and the environments against which they are planned."""

from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import AfterValidator, BaseModel, Field, StrictBool, model_validator

from bundle_builder_x import JujuVersion
from test_suite.fixtures.run_spec.schema import (
    STRICT,
    Base,
    Channel,
    ExplicitChannel,
    ModelTopology,
    NeighborAppSpec,
    Revision,
    Role,
    RunSpec,
    TargetAppSpec,
    Token,
    requested_capabilities,
)

SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64", "ppc64el", "riscv64", "s390x"})
SUBSTRATE_CAPABILITIES = ("k8s-api", "lxd-api", "o7k-api")
CAPABILITIES = (*SUBSTRATE_CAPABILITIES, "s3-api")
Deployment = Annotated[dict[str, Any], Field(min_length=1)]


def validate_arch(value: str) -> str:
    if value not in SUPPORTED_ARCHITECTURES:
        raise ValueError(f"architecture must be one of {sorted(SUPPORTED_ARCHITECTURES)}, got {value!r}")
    return value


Arch = Annotated[Token, AfterValidator(validate_arch)]


def capabilities(role: TargetAppSpec | NeighborAppSpec) -> frozenset[str]:
    """Return requested capability names in their serialized form."""
    return frozenset(name.replace("_", "-") for name in requested_capabilities(role))


class HostSpec(BaseModel):
    model_config = STRICT

    arch: Arch
    juju_version: Token
    juju_revision: Revision


class JujuClientSpec(BaseModel):
    model_config = STRICT

    channel: ExplicitChannel


class LockedTargetAppSpec(TargetAppSpec):
    application: Token
    channel: Channel
    revision: Revision
    downgrade_revision: Revision | None
    arch: Arch
    juju: ExplicitChannel
    juju_version: Token
    base: Base
    deployment: Deployment

    @property
    def capabilities(self) -> frozenset[str]:
        return capabilities(self)

    @property
    def substrates(self) -> frozenset[str]:
        return self.capabilities & frozenset(SUBSTRATE_CAPABILITIES)

    @model_validator(mode="after")
    def _check_substrate(self) -> "LockedTargetAppSpec":
        if len(self.substrates) != 1:
            raise ValueError("exactly one substrate capability must be true")
        return self


class LockedNeighborAppSpec(NeighborAppSpec):
    application: Token
    channel: Channel
    revision: Revision
    arch: Arch
    juju: ExplicitChannel
    juju_version: Token
    base: Base
    role: Role | None = None
    interface: Token | None = None
    deployment: Deployment | None = None

    @property
    def capabilities(self) -> frozenset[str]:
        return capabilities(self)

    @property
    def substrates(self) -> frozenset[str]:
        return self.capabilities & frozenset(SUBSTRATE_CAPABILITIES)


class LockedRunSpec(BaseModel):
    """A resolved run plan and the unresolved spec it fulfills."""

    model_config = STRICT

    version: Literal[1] = 1
    topology: ModelTopology = "single-model"
    tests: list[Token] | None = Field(default=None, min_length=1)
    suite_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    origin: RunSpec
    juju: JujuClientSpec
    host: HostSpec
    target: LockedTargetAppSpec
    neighbor: LockedNeighborAppSpec | None = None

    @property
    def target_application(self) -> str:
        return self.target.application

    @property
    def neighbor_application(self) -> str | None:
        return self.neighbor.application if self.neighbor is not None else None

    def _unmet(self, origin: RunSpec) -> list[str]:
        unmet: list[str] = []
        if self.topology != origin.topology:
            unmet.append("topology differs")
        if (origin.tests is None) != (self.tests is None) or (
            origin.tests is not None and set(self.tests or ()) != set(origin.tests)
        ):
            unmet.append("tests differ")
        for field in ("charm", "channel", "revision", "arch", "juju", "base", "endpoint", "role", "interface"):
            pinned = getattr(origin.target, field)
            if pinned is not None and pinned != getattr(self.target, field):
                unmet.append(f"target.{field} differs from the pinned {pinned!r}")
        if self.target.application != origin.target_application:
            unmet.append("target.application differs")
        if not capabilities(origin.target) <= self.target.capabilities:
            unmet.append("target capabilities lack requested capabilities")
        if self.target.arch != self.host.arch:
            unmet.append("host and target architectures must match")
        pinned_neighbor = origin.neighbor
        if pinned_neighbor is None:
            if self.neighbor is not None:
                unmet.append("neighbor must be null when origin omits neighbor")
            return unmet
        if self.neighbor is None:
            return [*unmet, "neighbor is required when origin specifies a neighbor"]
        for field in ("charm", "endpoint", "channel", "revision"):
            pinned = getattr(pinned_neighbor, field)
            if pinned is not None and pinned != getattr(self.neighbor, field):
                unmet.append(f"neighbor.{field} differs from the pinned {pinned!r}")
        if self.neighbor.application != origin.neighbor_application:
            unmet.append("neighbor.application differs")
        if pinned_neighbor.endpoint is None:
            if any(
                (
                    self.target.endpoint,
                    self.target.role,
                    self.target.interface,
                    self.neighbor.endpoint,
                    self.neighbor.role,
                    self.neighbor.interface,
                )
            ):
                unmet.append("endpoint metadata must be absent when origin has no endpoints")
        elif self.neighbor.role == self.target.role:
            unmet.append("neighbor.role must differ from target.role")
        if self.neighbor.interface is not None and self.neighbor.interface != self.target.interface:
            unmet.append("neighbor.interface must equal target.interface")
        if self.neighbor.arch != self.target.arch:
            unmet.append("host, target and neighbor architectures must match")
        if self.topology != "single-model" and not capabilities(pinned_neighbor) <= self.neighbor.capabilities:
            unmet.append("neighbor capabilities lack requested capabilities")
        return unmet

    def fulfills(self, origin: RunSpec) -> bool:
        """Return whether the plan satisfies the origin's constraints."""
        return not self._unmet(origin)

    @model_validator(mode="after")
    def _check_plan(self) -> "LockedRunSpec":
        if self.tests is not None and len(set(self.tests)) != len(self.tests):
            raise ValueError("tests must not contain duplicates")
        versions = [self.host.juju_version, self.target.juju_version]
        if self.neighbor is not None:
            versions.append(self.neighbor.juju_version)
        parsed_versions = [JujuVersion.parse(version) for version in versions]
        if len({(version.major, version.minor) for version in parsed_versions}) != 1:
            raise ValueError("host and model Juju versions must have the same major.minor")
        for name, app in (("target", self.target), ("neighbor", self.neighbor)):
            if app is None:
                continue
            metadata = (app.endpoint, app.role, app.interface)
            if any(value is not None for value in metadata) and not all(value is not None for value in metadata):
                raise ValueError(f"{name}.endpoint, {name}.role and {name}.interface must be set together")
        if self.topology == "single-model":
            if self.neighbor is None and self.target.endpoint is not None:
                raise ValueError("target endpoint requires a neighbor")
            if self.neighbor is not None and (self.neighbor.capabilities or self.neighbor.deployment is not None):
                raise ValueError("neighbor capabilities and neighbor.deployment must be null in single-model topology")
            if self.neighbor is not None and self.target.application == self.neighbor.application:
                raise ValueError("target and neighbor applications must differ in a single model")
            if self.neighbor is not None and (self.target.endpoint is None) != (self.neighbor.endpoint is None):
                raise ValueError("target and neighbor endpoints must be set together")
        else:
            if self.neighbor is None or len(self.neighbor.substrates) != 1 or self.neighbor.deployment is None:
                raise ValueError(
                    f"topology {self.topology!r} requires neighbor, exactly one neighbor substrate capability "
                    "and neighbor.deployment"
                )
            if self.target.endpoint is None or self.neighbor.endpoint is None:
                raise ValueError(f"topology {self.topology!r} requires target and neighbor endpoints")
        if unmet := self._unmet(self.origin):
            raise ValueError(f"plan does not fulfill its origin: {'; '.join(unmet)}")
        return self


class HostEnvironmentSpec(BaseModel):
    model_config = STRICT

    arch: Arch


class RoleEnvironmentSpec(BaseModel):
    model_config = STRICT

    arch: Arch
    k8s_api: StrictBool = Field(default=False, alias="k8s-api")
    lxd_api: StrictBool = Field(default=False, alias="lxd-api")
    o7k_api: StrictBool = Field(default=False, alias="o7k-api")
    s3_api: StrictBool = Field(default=False, alias="s3-api")

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(name for name in CAPABILITIES if getattr(self, name.replace("-", "_")))

    @model_validator(mode="after")
    def _check_substrate(self) -> "RoleEnvironmentSpec":
        if not self.capabilities.intersection(SUBSTRATE_CAPABILITIES):
            raise ValueError("at least one substrate capability must be offered")
        return self


class EnvironmentSpec(BaseModel):
    """The host and role capabilities available to planning."""

    model_config = STRICT

    host: HostEnvironmentSpec
    target: RoleEnvironmentSpec
    neighbor: RoleEnvironmentSpec | None = None

    @classmethod
    def from_file(cls, path: Path) -> "EnvironmentSpec":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
