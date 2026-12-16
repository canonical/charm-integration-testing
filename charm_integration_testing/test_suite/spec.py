# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Unresolved suite intent, independent of provisioning and pytest."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator, model_validator

Token = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"^\S+$")]
Reference = Annotated[str, StringConstraints(strict=True, min_length=1)]
Revision = Annotated[int, Field(strict=True, ge=1)]
Topology = Literal["single-model", "cross-model", "cross-controller"]
ModelRole = Literal["target", "neighbor"]


class CharmSpec(BaseModel):
    """Charm and endpoint selectors for one participant in a run."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    charm: Token
    application: Token | None = None
    channel: Token | None = None
    revision: Revision | None = None
    base: Token | None = None
    endpoint: Token | None = None
    arch: Token | None = None
    juju: Token | None = None
    assumes: list[JsonValue] = Field(default_factory=list)
    local_charm: Reference | None = None
    local_resources: dict[Token, Reference] = Field(default_factory=dict)

    @field_validator("assumes")
    @classmethod
    def _check_assumes(cls, entries: list[JsonValue]) -> list[JsonValue]:
        def check(entry: JsonValue) -> None:
            if isinstance(entry, str) and entry.strip():
                return
            if isinstance(entry, dict) and len(entry) == 1:
                key, children = next(iter(entry.items()))
                if key in ("all-of", "any-of") and isinstance(children, list) and children:
                    for child in children:
                        check(child)
                    return
            raise ValueError(f"Invalid assumes entry: {entry!r}")

        for entry in entries:
            check(entry)
        return entries

    @model_validator(mode="after")
    def _check_local_resources(self) -> "CharmSpec":
        if self.local_resources and self.local_charm is None:
            raise ValueError("local_resources requires local_charm")
        return self


class Spec(BaseModel):
    """A versioned suite request before bundle resolution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = 1
    topology: Topology = "single-model"
    target: CharmSpec
    neighbor: CharmSpec | None = None
    bundles: dict[ModelRole, Reference] = Field(default_factory=dict)

    @field_validator("version", mode="before")
    @classmethod
    def _check_version_type(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("version must be an integer")
        return value

    @model_validator(mode="after")
    def _check_topology(self) -> "Spec":
        if self.topology != "single-model" and self.neighbor is None:
            raise ValueError(f"{self.topology} requires a neighbor")
        if self.topology == "single-model" and "neighbor" in self.bundles:
            raise ValueError("single-model specs cannot have a neighbor bundle")
        return self

    @classmethod
    def from_file(cls, path: Path) -> "Spec":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
