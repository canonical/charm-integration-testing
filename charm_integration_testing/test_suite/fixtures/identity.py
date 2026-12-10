# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Suite-agnostic identity of a charm test run (ADR 0003/0004).

``CharmTestIdentity`` is meant to move to ``charm_test_reporter`` unchanged, so it
only depends on Pydantic, PyYAML and ``CharmChannel``. The ``python -m`` entry point
converts ``RunSpec`` YAML documents on stdin to identity YAML documents on stdout.
"""

import re
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from bundle_builder_x import CharmChannel

CIT_TEST_SUITE = "charm-integration-testing"
CIT_TEST_PLAN_PREFIX = "integration/"
SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64", "armhf", "i386", "ppc64el", "riscv64", "s390x"})
SUBSTRATE_TO_TO_TOKEN = {"k8s-api": "kubernetes", "lxd-api": "lxd", "o7k-api": "openstack"}
SUBSTRATE_FEATURES = frozenset(SUBSTRATE_TO_TO_TOKEN)
REGISTERED_CAPABILITY_FEATURES = frozenset({*SUBSTRATE_FEATURES, "s3-api"})

# Test Observer limits every stored string to 200 characters.
TO_MAX_LENGTH = 200
_PROPERTY_PREFIX = "charm_qa:identity:"
_EXTRA_PREFIX = f"{_PROPERTY_PREFIX}extra:"
_MAX_EXTRA_KEY_LENGTH = TO_MAX_LENGTH - len(_EXTRA_PREFIX)
_EXTERNAL_PREFIX = "source:external"
_BASE_PATTERN = re.compile(r"^[a-z0-9]+@[0-9]+(\.[0-9]+)*$")
_POSITIVE_INTEGER = re.compile(r"^[1-9][0-9]*$")
_TOPOLOGY_SLOTS = {"single-model": None, "cross-model": "cmr", "cross-controller": "ccr"}
_ROLES = ("provider", "requirer")

_CIT_SINGLE_KEYS = (
    "topology",
    "target.juju",
    "target.base",
    "target.endpoint",
    "target.role",
    "target.interface",
    "neighbor.charm",
    "neighbor.endpoint",
)
_CIT_OPTIONAL_KEYS = ("neighbor.channel", "neighbor.revision")
_CIT_FEATURE_KEYS = ("target.features", "neighbor.features")

Token = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=TO_MAX_LENGTH, pattern=r"^[^\s\x00-\x1f\x7f]+$")
]


def validate_channel(value: str, *, explicit: bool = True) -> str:
    """Validate a ``<track>/<risk>[/<branch>]`` channel, requiring track and risk when ``explicit``."""
    channel = CharmChannel.model_validate(value)
    if explicit and (not channel.track or not channel.risk or "/" not in value):
        raise ValueError(f"channel {value!r} must be <track>/<risk>[/<branch>]")
    return value


ExplicitChannel = Annotated[Token, AfterValidator(validate_channel)]


def validate_features(
    features: Sequence[str], *, require_substrate: bool, allow_multiple_substrates: bool = False
) -> None:
    """Check capability names are registered, unique, and satisfy the substrate cardinality rule."""
    if len(set(features)) != len(features):
        raise ValueError(f"features must not contain duplicates: {list(features)}")
    unknown = sorted(set(features) - REGISTERED_CAPABILITY_FEATURES)
    if unknown:
        raise ValueError(
            f"unknown features {unknown}; expected capabilities from {sorted(REGISTERED_CAPABILITY_FEATURES)}"
        )
    substrates = [feature for feature in features if feature in SUBSTRATE_FEATURES]
    if require_substrate and not substrates:
        cardinality = "at least" if allow_multiple_substrates else "exactly"
        raise ValueError(f"features must name {cardinality} one substrate: {list(features)}")
    if not allow_multiple_substrates and len(substrates) > 1:
        cardinality = "exactly" if require_substrate else "at most"
        raise ValueError(f"features must name {cardinality} one substrate: {list(features)}")


def only_substrate(features: Sequence[str]) -> str:
    """Return the single substrate feature of ``features``."""
    validate_features(features, require_substrate=True)
    return next(feature for feature in features if feature in SUBSTRATE_FEATURES)


def validate_arch(value: str) -> str:
    if value not in SUPPORTED_ARCHITECTURES:
        raise ValueError(f"unsupported architecture {value!r}; expected one of {sorted(SUPPORTED_ARCHITECTURES)}")
    return value


class CharmTestIdentity(BaseModel):
    """What was tested: the charm release plus suite-specific ``extra`` discriminators."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    charm: Token
    channel: ExplicitChannel
    revision: int = Field(strict=True, ge=1)
    arch: Token = "amd64"
    version: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=TO_MAX_LENGTH)] | None = None
    test_suite: Token = CIT_TEST_SUITE
    extra: dict[str, list[StrictStr]] = Field(default_factory=dict)

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str | None) -> str | None:
        if value is not None and value != value.strip():
            raise ValueError("version must not have leading or trailing whitespace")
        return value

    @field_validator("extra")
    @classmethod
    def _normalize_extra(cls, extra: dict[str, list[str]]) -> dict[str, list[str]]:
        normalized: dict[str, list[str]] = {}
        for key in sorted(extra):
            if not key or len(key) > _MAX_EXTRA_KEY_LENGTH or ":" in key or any(ch.isspace() for ch in key):
                raise ValueError(
                    f"extra key {key!r} must be 1-{_MAX_EXTRA_KEY_LENGTH} characters without whitespace or ':'"
                )
            for value in extra[key]:
                if not value or len(value) > TO_MAX_LENGTH or any(ch.isspace() for ch in value):
                    raise ValueError(
                        f"extra[{key!r}] value {value!r} must be 1-{TO_MAX_LENGTH} characters without whitespace"
                    )
            if extra[key]:
                normalized[key] = sorted(set(extra[key]))
        return normalized

    @model_validator(mode="after")
    def _check_suite(self) -> "CharmTestIdentity":
        if self.test_suite != CIT_TEST_SUITE and self.test_suite.startswith(CIT_TEST_PLAN_PREFIX):
            raise ValueError(f"test_suite must not start with {CIT_TEST_PLAN_PREFIX!r}: reserved for {CIT_TEST_SUITE}")
        if self.test_suite == CIT_TEST_SUITE:
            validate_arch(self.arch)
            self._check_cit_extra()
        # Rendering validates the projected Test Observer lengths, using the longest role.
        self.to_test_observer_test_plan()
        self.to_test_observer_environment_name("external")
        return self

    def _single(self, key: str) -> str:
        values = self.extra.get(key, [])
        if len(values) != 1:
            raise ValueError(f"extra[{key!r}] must have exactly one value, got {values}")
        return values[0]

    def _check_cit_extra(self) -> None:
        topology = self._single("topology")
        if topology not in _TOPOLOGY_SLOTS:
            raise ValueError(f"extra['topology'] must be one of {sorted(_TOPOLOGY_SLOTS)}, got {topology!r}")
        for key in _CIT_SINGLE_KEYS:
            self._single(key)
        if self._single("target.role") not in _ROLES:
            raise ValueError(f"extra['target.role'] must be one of {list(_ROLES)}")
        if not _BASE_PATTERN.match(self._single("target.base")):
            raise ValueError("extra['target.base'] must be <os>@<series>")
        validate_channel(self._single("target.juju"))
        validate_features(self.extra.get("target.features", []), require_substrate=True)
        neighbor_features = self.extra.get("neighbor.features")
        if topology == "single-model":
            if neighbor_features is not None:
                raise ValueError("extra['neighbor.features'] is not allowed in single-model topology")
        else:
            validate_features(neighbor_features or [], require_substrate=True)
        if "neighbor.channel" in self.extra:
            validate_channel(self._single("neighbor.channel"), explicit=False)
        if "neighbor.revision" in self.extra and not _POSITIVE_INTEGER.match(self._single("neighbor.revision")):
            raise ValueError("extra['neighbor.revision'] must be a positive integer")
        allowed = {*_CIT_SINGLE_KEYS, *_CIT_OPTIONAL_KEYS, *_CIT_FEATURE_KEYS}
        if unknown := sorted(set(self.extra) - allowed):
            raise ValueError(f"unknown extra keys for {CIT_TEST_SUITE}: {unknown}")

    def to_test_observer_test_plan(self) -> str:
        """The Test Observer test plan name for this identity."""
        if self.test_suite != CIT_TEST_SUITE:
            return self.test_suite
        target = f"{self.charm}:{self._single('target.endpoint')}"
        neighbor = f"{self._single('neighbor.charm')}:{self._single('neighbor.endpoint')}"
        interface = self._single("target.interface")
        provider, requirer = (target, neighbor) if self._single("target.role") == "provider" else (neighbor, target)
        test_plan = f"{CIT_TEST_PLAN_PREFIX}{provider}/{interface}/{requirer}"
        if len(test_plan) > TO_MAX_LENGTH:
            raise ValueError(f"test plan {test_plan!r} exceeds {TO_MAX_LENGTH} characters")
        return test_plan

    def to_test_observer_environment_name(self, role: Literal["sqa", "external"] = "sqa") -> str:
        """The Test Observer environment name; the ``external`` role prefixes ``source:external``."""
        if self.test_suite == CIT_TEST_SUITE:
            os_name, series = self._single("target.base").split("@", 1)
            substrates = [SUBSTRATE_TO_TO_TOKEN[only_substrate(self.extra["target.features"])]]
            if (slot := _TOPOLOGY_SLOTS[self._single("topology")]) is not None:
                substrates = [slot, *substrates, SUBSTRATE_TO_TO_TOKEN[only_substrate(self.extra["neighbor.features"])]]
            tokens = [f"juju:{self._single('target.juju')}", f"{os_name}:{series}", "/".join(substrates)]
            default = ""
        else:
            tokens = [f"{key}:{value}" for key in sorted(self.extra) for value in self.extra[key]]
            default = "default"
        if role == "external":
            name = " ".join([_EXTERNAL_PREFIX, *tokens])
        else:
            name = " ".join(tokens) or default
        if len(name) > TO_MAX_LENGTH:
            raise ValueError(f"environment name {name!r} exceeds {TO_MAX_LENGTH} characters")
        return name

    def to_junit_properties(self) -> list[tuple[str, str]]:
        properties = [
            (f"{_PROPERTY_PREFIX}charm", self.charm),
            (f"{_PROPERTY_PREFIX}channel", self.channel),
            (f"{_PROPERTY_PREFIX}revision", str(self.revision)),
            (f"{_PROPERTY_PREFIX}arch", self.arch),
        ]
        if self.version is not None:
            properties.append((f"{_PROPERTY_PREFIX}version", self.version))
        properties.append((f"{_PROPERTY_PREFIX}test_suite", self.test_suite))
        properties.extend((f"{_EXTRA_PREFIX}{key}", value) for key in sorted(self.extra) for value in self.extra[key])
        return properties

    @classmethod
    def from_junit_properties(cls, properties: Iterable[tuple[str, str]]) -> "CharmTestIdentity":
        """Rebuild an identity from JUnit ``<property>`` pairs, ignoring unrelated properties."""
        core_fields = {"charm", "channel", "revision", "arch", "version", "test_suite"}
        data: dict[str, Any] = {}
        extra: dict[str, list[str]] = {}
        for name, value in properties:
            if not name.startswith(_PROPERTY_PREFIX):
                continue
            if name.startswith(_EXTRA_PREFIX):
                extra.setdefault(name.removeprefix(_EXTRA_PREFIX), []).append(value)
                continue
            field = name.removeprefix(_PROPERTY_PREFIX)
            if field not in core_fields:
                raise ValueError(f"unknown identity property {name!r}")
            if field == "revision":
                if not _POSITIVE_INTEGER.match(value):
                    raise ValueError(f"identity revision must be a positive integer, got {value!r}")
                parsed: str | int = int(value)
            else:
                parsed = value
            if data.setdefault(field, parsed) != parsed:
                raise ValueError(f"conflicting values for identity property {name!r}")
        return cls.model_validate({**data, "extra": extra})

    def to_yaml_dict(self) -> dict[str, Any]:
        data = self.model_dump(exclude_none=True)
        if not data["extra"]:
            del data["extra"]
        return data

    @classmethod
    def from_yaml_file(cls, path: Path) -> "CharmTestIdentity":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def main() -> int:
    """Convert ``RunSpec`` YAML documents on stdin to identity YAML documents on stdout."""
    from test_suite.fixtures.run_spec import RunSpec

    try:
        identities = [
            RunSpec.model_validate(document).to_identity().to_yaml_dict()
            for document in yaml.safe_load_all(sys.stdin)
            if document is not None
        ]
    except (yaml.YAMLError, ValueError) as exc:
        print(f"Invalid run spec: {exc}", file=sys.stderr)
        return 2
    yaml.safe_dump_all(identities, sys.stdout, sort_keys=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
