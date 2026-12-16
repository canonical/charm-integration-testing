# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Versioned reporting context and legacy Test Observer projections."""

from __future__ import annotations

import re
from collections.abc import Hashable, Mapping
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_Name = Annotated[str, StringConstraints(min_length=1, max_length=200)]
_Token = Annotated[str, StringConstraints(pattern=_TOKEN)]
_Component = Annotated[str, StringConstraints(pattern=_KEY)]
_INTEGRATION_FIELDS = ("provider.charm", "provider.endpoint", "requirer.charm", "requirer.endpoint", "interface")


class _ContextLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, object]:
        self.flatten_mapping(node)
        mapping: dict[Hashable, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ConstructorError(None, None, "context mapping keys must be unique strings", key_node.start_mark)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def decode_test_plan(test_plan: str) -> dict[str, str]:
    """Decode a legacy TO test plan into reporting dimensions."""
    if not test_plan.startswith("integration/"):
        if not test_plan:
            raise ValueError("test plan must not be empty")
        return {"suite": test_plan}
    parts = test_plan.split("/")
    if len(parts) != 4:
        raise ValueError("invalid legacy integration test plan")
    provider = parts[1].split(":")
    requirer = parts[3].split(":")
    if (
        len(provider) != 2
        or len(requirer) != 2
        or any(not _KEY.fullmatch(part) for part in (*provider, parts[2], *requirer))
    ):
        raise ValueError("invalid legacy integration test plan")
    return dict(zip(("suite", *_INTEGRATION_FIELDS), ("charm-qa", *provider, *requirer, parts[2])))


def decode_environment(environment: str, *, base_os: str | None = None) -> dict[str, str]:
    """Decode the supported legacy environment without inventing omitted values."""
    result: dict[str, str] = {}
    for token in environment.split():
        if ":" not in token:
            key, value = "topology", token
            if not _TOKEN.fullmatch(value):
                raise ValueError("invalid legacy environment token")
        else:
            key, value = token.split(":", 1)
            if not _TOKEN.fullmatch(value):
                raise ValueError("invalid legacy environment token")
            if key not in {"source", "juju"}:
                if "base" in result or key != base_os or not _KEY.fullmatch(key):
                    raise ValueError("ambiguous legacy environment")
                key, value = "base", f"{key}@{value}"
            elif key == "source":
                key = "origin"
        if key in result or not value:
            raise ValueError("ambiguous legacy environment")
        result[key] = value
    return result


class ReportContext(BaseModel):
    """Strict v1 context; application policy belongs to the reporting client."""

    model_config = ConfigDict(strict=True, extra="forbid")

    schema_version: Literal["1"]
    charm: Annotated[_Name, StringConstraints(pattern=_KEY)]
    revision: Annotated[str, StringConstraints(pattern=r"^(0|[1-9][0-9]*)$", max_length=200)]
    channel: str
    architecture: Annotated[_Token, StringConstraints(max_length=100)]
    suite: _Name
    version: _Name | None = None
    origin: _Token | None = None
    juju: _Token | None = None
    base: str | None = None
    topology: _Token | None = None
    provider_charm: _Component | None = Field(default=None, alias="provider.charm")
    provider_endpoint: _Component | None = Field(default=None, alias="provider.endpoint")
    requirer_charm: _Component | None = Field(default=None, alias="requirer.charm")
    requirer_endpoint: _Component | None = Field(default=None, alias="requirer.endpoint")
    interface: _Component | None = None

    @model_validator(mode="before")
    @classmethod
    def _flat_strings(cls, value: object) -> object:
        if isinstance(value, Mapping):
            unknown = set(value) - {field.alias or name for name, field in cls.model_fields.items()}
            if unknown:
                raise ValueError("TO/reporter does not support saving arbitrary report context yet")
            if any(not isinstance(key, str) or not isinstance(item, str) for key, item in value.items()):
                raise ValueError("context keys and values must be strings")
        return value

    @field_validator("channel")
    @classmethod
    def _valid_channel(cls, value: str) -> str:
        parts = value.split("/")
        if len(parts) not in (2, 3) or any(not _KEY.fullmatch(part) for part in parts):
            raise ValueError("channel must be track/risk or track/risk/branch")
        for part, limit in zip(parts, (200, 100, 200)):
            if len(part) > limit:
                raise ValueError(f"channel component must have at most {limit} characters")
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
    def _valid_projection(self) -> ReportContext:
        dimensions = (
            self.provider_charm,
            self.provider_endpoint,
            self.requirer_charm,
            self.requirer_endpoint,
            self.interface,
        )
        if self.suite == "charm-qa" and not all(dimensions):
            raise ValueError("charm-qa requires all integration fields")
        if self.suite != "charm-qa" and any(dimensions):
            raise ValueError("integration fields require suite charm-qa")
        if self.suite != "charm-qa" and self.suite.startswith("integration/"):
            raise ValueError("suite conflicts with the legacy integration test plan")
        if len(self.test_plan) > 200:
            raise ValueError("test plan must have at most 200 characters")
        return self

    @classmethod
    def from_yaml(cls, document: str) -> ReportContext:
        """Load exactly one safe YAML document, then apply strict validation."""
        raw = yaml.load(document, Loader=_ContextLoader)  # nosec B506
        return cls.model_validate(raw)

    @property
    def effective_version(self) -> str:
        return self.version if self.version is not None else self.revision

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
    def test_plan(self) -> str:
        """Render the TO test plan."""
        if self.suite != "charm-qa":
            return self.suite
        return (
            f"integration/{self.provider_charm}:{self.provider_endpoint}/"
            f"{self.interface}/{self.requirer_charm}:{self.requirer_endpoint}"
        )

    def environment_name(self, *, is_sqa: bool) -> str:
        """Render the TO environment for the authenticated application."""
        if not is_sqa and self.origin is None:
            raise ValueError("origin is required for non-SQA applications")
        tokens = []
        if not is_sqa:
            tokens.append(f"source:{self.origin}")
        if self.juju is not None:
            tokens.append(f"juju:{self.juju}")
        if self.base is not None:
            tokens.append(self.base.replace("@", ":"))
        if self.topology is not None:
            tokens.append(self.topology)
        result = " ".join(tokens)
        if len(result) > 200:
            raise ValueError("environment name must have at most 200 characters")
        return result
