# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Versioned caller-owned context, without reporting or infrastructure dependencies."""

from __future__ import annotations

import re
from collections.abc import Hashable
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_TO_NAME_LIMIT = 200

_Name = Annotated[str, StringConstraints(min_length=1, max_length=_TO_NAME_LIMIT)]
_Token = Annotated[str, StringConstraints(pattern=_TOKEN)]
_Key = Annotated[str, StringConstraints(pattern=_KEY)]


class _ContextLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, object]:
        # SafeLoader otherwise silently overwrites duplicate context fields.
        self.flatten_mapping(node)
        mapping: dict[Hashable, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ConstructorError(None, None, "context mapping keys must be unique strings", key_node.start_mark)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


class ReportContext(BaseModel):
    """Strict v1 context; authenticated origin policy belongs to the reporting client."""

    model_config = ConfigDict(strict=True, extra="forbid")

    schema_version: Literal[1]
    charm: Annotated[_Name, StringConstraints(pattern=_TOKEN)]
    revision: Annotated[int, Field(ge=0)]
    channel: str
    architecture: Annotated[_Token, StringConstraints(max_length=100)]
    test_plan: _Name
    version: _Name | None = None
    origin: _Token | None = None
    juju: _Token | None = None
    base: str | None = None
    environment: dict[_Key, _Token] = Field(default_factory=dict)
    metadata: dict[_Name, list[_Name]] = Field(default_factory=dict)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _strict_schema_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    @field_validator("channel")
    @classmethod
    def _valid_channel(cls, value: str) -> str:
        parts = value.split("/")
        if len(parts) not in (2, 3) or any(not _KEY.fullmatch(part) for part in parts):
            raise ValueError("channel must be track/risk or track/risk/branch")
        for name, part, limit in zip(("track", "risk", "branch"), parts, (200, 100, 200)):
            if len(part) > limit:
                raise ValueError(f"{name} must have at most {limit} characters")
        return value

    @field_validator("version")
    @classmethod
    def _valid_version(cls, value: str | None) -> str | None:
        if value == "null":
            raise ValueError('version must not be the string "null"')
        return value

    @field_validator("base")
    @classmethod
    def _valid_base(cls, value: str | None) -> str | None:
        if value is not None:
            parts = value.split("@")
            if len(parts) != 2 or not _KEY.fullmatch(parts[0]) or not _TOKEN.fullmatch(parts[1]):
                raise ValueError("base must be os@series with token components")
            if parts[0] in {"source", "juju"}:
                raise ValueError("base OS conflicts with a reserved environment key")
        return value

    @model_validator(mode="after")
    def _valid_environment(self) -> ReportContext:
        reserved = {"source", "juju"}
        if self.base is not None:
            reserved.add(self.base.split("@")[0])
        if reserved.intersection(self.environment):
            raise ValueError("environment keys must not duplicate source, juju or the base OS")
        if len(self.environment_name) > _TO_NAME_LIMIT:
            raise ValueError(f"environment name must have at most {_TO_NAME_LIMIT} characters")
        if len(self.effective_version) > _TO_NAME_LIMIT:
            raise ValueError(f"effective version must have at most {_TO_NAME_LIMIT} characters")
        return self

    @classmethod
    def from_yaml(cls, document: str) -> ReportContext:
        """Load exactly one safe YAML document, then apply Python's strict validation."""
        # Bandit cannot resolve our SafeLoader subclass.
        raw = yaml.load(document, Loader=_ContextLoader)  # nosec B506
        return cls.model_validate(raw)

    @property
    def effective_version(self) -> str:
        """Artefact version, defaulting to the revision string."""
        return str(self.revision) if self.version is None else self.version

    @property
    def track(self) -> str:
        return self.channel.split("/")[0]

    @property
    def execution_stage(self) -> str:
        return self.channel.split("/")[1]

    @property
    def branch(self) -> str:
        parts = self.channel.split("/")
        return parts[2] if len(parts) == 3 else ""

    @property
    def environment_name(self) -> str:
        """Render v1 grouping, including CIT's explicit bare-topology compatibility policy."""
        tokens = []
        if self.origin is not None:
            tokens.append(f"source:{self.origin}")
        if self.juju is not None:
            tokens.append(f"juju:{self.juju}")
        if self.base is not None:
            tokens.append(self.base.replace("@", ":"))
        if "topology" in self.environment:
            tokens.append(self.environment["topology"])
        tokens.extend(f"{key}:{value}" for key, value in sorted(self.environment.items()) if key != "topology")
        return " ".join(tokens)
