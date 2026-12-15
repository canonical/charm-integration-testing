# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The run spec: what a run covers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictStr,
    StringConstraints,
    model_validator,
)

MAX_TOKEN_LENGTH = 200

_RISKS = ("stable", "candidate", "beta", "edge")
_CHANNEL_RE = re.compile(
    rf"^(?:(?P<track>[A-Za-z0-9][A-Za-z0-9._-]*)/)?(?P<risk>{'|'.join(_RISKS)})(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?$"
)

ModelTopology = Literal["single-model", "cross-model", "cross-controller"]
Role = Literal["provider", "requirer"]

STRICT = ConfigDict(
    extra="forbid", frozen=True, strict=True, allow_inf_nan=False, validate_by_name=True, validate_by_alias=True
)

_SUBSTRATES = ("k8s_api", "lxd_api", "o7k_api")
_CAPABILITIES = (*_SUBSTRATES, "s3_api")


def validate_token(value: str) -> str:
    """Reject empty, whitespace-containing, control-character, or overlong strings."""
    if not value or len(value) > MAX_TOKEN_LENGTH:
        raise ValueError(f"must be 1..{MAX_TOKEN_LENGTH} characters")
    if any(ch.isspace() or not ch.isprintable() for ch in value):
        raise ValueError("must not contain whitespace or control characters")
    return value


def _validate_channel(value: str, *, explicit: bool) -> str:
    match = _CHANNEL_RE.match(value)
    if match is None or (explicit and match.group("track") is None):
        form = "<track>/<risk>[/<branch>]" if explicit else "[<track>/]<risk>[/<branch>]"
        raise ValueError(f"channel must match {form}, got {value!r}")
    return value


def _validate_explicit_channel(value: str) -> str:
    return _validate_channel(value, explicit=True)


def _validate_loose_channel(value: str) -> str:
    return _validate_channel(value, explicit=False)


Token = Annotated[StrictStr, AfterValidator(validate_token)]
ExplicitChannel = Annotated[Token, AfterValidator(_validate_explicit_channel)]
Channel = Annotated[Token, AfterValidator(_validate_loose_channel)]
Base = Annotated[StrictStr, StringConstraints(pattern=r"^ubuntu@[0-9]+\.[0-9]+$")]
# A requested capability is either needed (true) or a don't-care (omitted or null); false is not a request.
Requested = Literal[True] | None
Revision = Annotated[int, Field(strict=True, ge=1)]
Deployment = Annotated[dict[str, JsonValue], Field(min_length=1)]


def requested_capabilities(role: AppSpec) -> frozenset[str]:
    """The capability flags a role requests, by field name."""
    return frozenset(name for name in _CAPABILITIES if getattr(role, name) is True)


def requested_substrates(role: AppSpec) -> frozenset[str]:
    return requested_capabilities(role) & frozenset(_SUBSTRATES)


def _check_single_substrate(role: AppSpec) -> None:
    substrates = requested_substrates(role)
    if len(substrates) > 1:
        raise ValueError(f"at most one substrate may be requested, got {sorted(substrates)}")


class AppSpec(BaseModel):
    """A charm and optional constraints on its deployment."""

    model_config = STRICT

    charm: Token
    application: Token | None = None
    channel: Channel | None = None
    revision: Revision | None = None
    arch: Token | None = None
    juju: ExplicitChannel | None = None
    juju_version: Token | None = None
    base: Base | None = None
    deployment: Deployment | None = None
    endpoint: Token | None = None
    role: Role | None = None
    interface: Token | None = None
    k8s_api: Requested = Field(default=None, alias="k8s-api")
    lxd_api: Requested = Field(default=None, alias="lxd-api")
    o7k_api: Requested = Field(default=None, alias="o7k-api")
    s3_api: Requested = Field(default=None, alias="s3-api")

    @model_validator(mode="after")
    def _check_substrates(self) -> AppSpec:
        _check_single_substrate(self)
        return self


class TargetAppSpec(AppSpec):
    """The charm under test."""

    downgrade_revision: Revision | None = None


class NeighborAppSpec(AppSpec):
    """The charm the target is integrated with."""


class HostSpec(BaseModel):
    model_config = STRICT

    arch: Token | None = None
    juju_version: Token | None = None
    juju_revision: Revision | None = None


class JujuClientSpec(BaseModel):
    model_config = STRICT

    channel: ExplicitChannel | None = None


class RunSpec(BaseModel):
    """Test intent and optional resolved details for one run."""

    model_config = STRICT

    version: Literal[1] = 1
    topology: ModelTopology = "single-model"
    tests: list[Token] | None = Field(default=None, min_length=1)
    suite_commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    origin: RunSpec | None = None
    juju: JujuClientSpec | None = None
    host: HostSpec | None = None
    target: TargetAppSpec
    neighbor: NeighborAppSpec | None = None

    @property
    def target_application(self) -> str:
        return self.target.application or self.target.charm

    @property
    def neighbor_application(self) -> str | None:
        neighbor = self.neighbor
        if neighbor is None:
            return None
        if neighbor.application:
            return neighbor.application
        if self.topology == "single-model" and neighbor.charm == self.target.charm == self.target_application:
            return f"{neighbor.charm}-neighbor"
        return neighbor.charm

    @model_validator(mode="after")
    def _check_consistency(self) -> "RunSpec":
        if self.origin is not None and self.origin.origin is not None:
            raise ValueError("origin must not contain another origin")
        if self.tests is not None and len(set(self.tests)) != len(self.tests):
            raise ValueError("tests must not contain duplicates")
        neighbor = self.neighbor
        multi_model = self.topology != "single-model"
        if neighbor is None:
            if multi_model:
                raise ValueError(f"topology {self.topology!r} requires a neighbor")
            if self.target.endpoint is not None:
                raise ValueError("target endpoint requires a neighbor")
            return self
        if not multi_model and requested_capabilities(neighbor):
            raise ValueError("neighbor capabilities are only allowed when topology is not single-model")
        if not multi_model and self.target_application == self.neighbor_application:
            raise ValueError("target and neighbor applications must differ in a single model")
        return self

    @classmethod
    def from_file(cls, path: Path) -> "RunSpec":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
