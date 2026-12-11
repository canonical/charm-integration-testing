# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Load a run spec (``--spec``): what a run covers.

A spec only describes what to test. Where to test (clouds, setup) and what already
exists (``--current-state``, bundles, controllers, models) stay as separate options.
During planning, slot capabilities come from the role-specific offered-feature options.
"""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn

import pytest
import yaml
from _pytest import junitxml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    StringConstraints,
    model_validator,
)

CIT_TEST_SUITE = "charm-integration-testing"
TEST_SUITE_PROPERTY = "charm_qa:test_suite"
SPEC_PROPERTY_PREFIX = "charm_qa:spec:"
TO_MAX_LENGTH = 200
SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64", "ppc64el", "riscv64", "s390x"})
SUBSTRATE_FEATURES = frozenset({"k8s-api", "lxd-api", "o7k-api"})
REGISTERED_CAPABILITY_FEATURES = frozenset({"s3-api"})

_RISKS = ("stable", "candidate", "beta", "edge")
_CHANNEL_RE = re.compile(
    rf"^(?:(?P<track>[A-Za-z0-9][A-Za-z0-9._-]*)/)?(?P<risk>{'|'.join(_RISKS)})(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?$"
)
_STRICT_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")
_SCALAR_SPEC_KEYS = frozenset(
    {
        "topology",
        "target.charm",
        "target.application",
        "target.channel",
        "target.revision",
        "target.arch",
        "target.juju",
        "target.base",
        "target.endpoint",
        "target.role",
        "target.interface",
        "neighbor.charm",
        "neighbor.application",
        "neighbor.channel",
        "neighbor.revision",
        "neighbor.endpoint",
    }
)
_LIST_SPEC_KEYS = frozenset({"target.features", "neighbor.features", "tests"})

ModelTopology = Literal["single-model", "cross-model", "cross-controller"]
Role = Literal["provider", "requirer"]

_STRICT = ConfigDict(extra="forbid", frozen=True, strict=True)
_PLATFORMS = {"k8s-api": "kubernetes", "lxd-api": "machine", "o7k-api": "machine"}


def validate_token(value: str, *, max_length: int = TO_MAX_LENGTH) -> str:
    """Reject empty, whitespace-containing, control-character, or overlong strings."""
    if not value or len(value) > max_length:
        raise ValueError(f"must be 1..{max_length} characters")
    if any(ch.isspace() or not ch.isprintable() for ch in value):
        raise ValueError("must not contain whitespace or control characters")
    return value


def validate_arch(value: str) -> str:
    if value not in SUPPORTED_ARCHITECTURES:
        raise ValueError(f"architecture must be one of {sorted(SUPPORTED_ARCHITECTURES)}, got {value!r}")
    return value


def validate_channel(value: str, *, explicit: bool = True) -> str:
    match = _CHANNEL_RE.match(value)
    if match is None or (explicit and match.group("track") is None):
        form = "<track>/<risk>[/<branch>]" if explicit else "[<track>/]<risk>[/<branch>]"
        raise ValueError(f"channel must match {form}, got {value!r}")
    return value


def validate_features(
    features: list[str],
    *,
    require_substrate: bool,
    allow_multiple_substrates: bool = False,
) -> list[str]:
    """Check feature names, duplicates, and substrate cardinality."""
    if len(set(features)) != len(features):
        raise ValueError("features must not contain duplicates")
    known = SUBSTRATE_FEATURES | REGISTERED_CAPABILITY_FEATURES
    unknown = sorted(set(features) - known)
    if unknown:
        raise ValueError(f"unregistered features: {', '.join(unknown)}")
    substrates = [feature for feature in features if feature in SUBSTRATE_FEATURES]
    if require_substrate and not substrates:
        raise ValueError(f"features must include a substrate from {sorted(SUBSTRATE_FEATURES)}")
    if not allow_multiple_substrates and len(substrates) > 1:
        raise ValueError(f"features may name at most one substrate, got {substrates}")
    return features


Token = Annotated[StrictStr, AfterValidator(validate_token)]
ExplicitChannel = Annotated[Token, AfterValidator(validate_channel)]


def _loose_channel(value: str) -> str:
    return validate_channel(value, explicit=False)


def _optional_features(value: list[str]) -> list[str]:
    validate_features(value, require_substrate=False)
    return value


def _substrate_features(value: list[str]) -> list[str]:
    validate_features(value, require_substrate=True)
    return value


def _offered_features(value: list[str]) -> list[str]:
    validate_features(value, require_substrate=True, allow_multiple_substrates=True)
    return value


Arch = Annotated[Token, AfterValidator(validate_arch)]
Channel = Annotated[Token, AfterValidator(_loose_channel)]
Base = Annotated[StrictStr, StringConstraints(pattern=r"^ubuntu@[0-9]+\.[0-9]+$")]
Features = Annotated[list[Token], AfterValidator(_optional_features)]
SubstrateFeatures = Annotated[list[Token], AfterValidator(_substrate_features)]
OfferedFeatures = Annotated[list[Token], AfterValidator(_offered_features)]
Revision = Annotated[int, Field(strict=True, ge=1)]
Deployment = Annotated[dict[str, Any], Field(min_length=1)]


class BaseRunSpec(BaseModel):
    """Fields shared by an unresolved spec and a locked plan."""

    model_config = _STRICT

    version: Literal[1] = 1
    topology: ModelTopology = "single-model"
    tests: list[Token] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _check_tests(self) -> "BaseRunSpec":
        if self.tests is not None and len(set(self.tests)) != len(self.tests):
            raise ValueError("tests must not contain duplicates")
        return self


class TargetAppSpec(BaseModel):
    """The charm under test, optionally pinned to a release."""

    model_config = _STRICT

    charm: Token
    application: Token | None = None
    channel: Channel | None = None
    revision: Revision | None = None
    arch: Arch | None = None
    juju: ExplicitChannel | None = None
    base: Base | None = None
    features: Features | None = None
    endpoint: Token | None = None
    role: Role | None = None
    interface: Token | None = None


class NeighborAppSpec(BaseModel):
    """The charm the target is integrated with."""

    model_config = _STRICT

    charm: Token
    application: Token | None = None
    channel: Channel | None = None
    revision: Revision | None = None
    features: Features | None = None
    endpoint: Token | None = None


class RunSpec(BaseRunSpec):
    """Unresolved test intent for one run."""

    target: TargetAppSpec
    neighbor: NeighborAppSpec | None = None

    @property
    def target_application(self) -> str | None:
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
        neighbor = self.neighbor
        multi_model = self.topology != "single-model"
        if neighbor is None:
            if multi_model:
                raise ValueError(f"topology {self.topology!r} requires a neighbor")
            return self
        if (self.target.endpoint is None) != (neighbor.endpoint is None):
            raise ValueError("target and neighbor endpoints must be set together")
        if multi_model and neighbor.endpoint is None:
            raise ValueError(f"topology {self.topology!r} requires target and neighbor endpoints")
        if not multi_model and neighbor.features is not None:
            raise ValueError("neighbor.features is only allowed when topology is not single-model")
        if not multi_model and self.target_application == self.neighbor_application:
            raise ValueError("target and neighbor applications must differ in a single model")
        return self

    @classmethod
    def from_file(cls, path: Path) -> "RunSpec":
        # YAML scalars such as revisions are already typed, so validate as Python data.
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    def to_junit_properties(self) -> list[tuple[str, str]]:
        """Encode this spec as ``charm_qa:test_suite`` and ``charm_qa:spec:*`` JUnit properties."""
        props: list[tuple[str, str]] = [
            (TEST_SUITE_PROPERTY, CIT_TEST_SUITE),
            (f"{SPEC_PROPERTY_PREFIX}topology", self.topology),
            (f"{SPEC_PROPERTY_PREFIX}target.charm", self.target.charm),
        ]
        target = self.target
        if target.application is not None and target.application != target.charm:
            props.append((f"{SPEC_PROPERTY_PREFIX}target.application", target.application))
        for name in ("channel", "revision", "arch", "juju", "base", "endpoint", "role", "interface"):
            value = getattr(target, name)
            if value is not None:
                props.append((f"{SPEC_PROPERTY_PREFIX}target.{name}", str(value)))
        for feature in sorted(target.features or ()):
            props.append((f"{SPEC_PROPERTY_PREFIX}target.features", feature))

        neighbor = self.neighbor
        if neighbor is not None:
            props.append((f"{SPEC_PROPERTY_PREFIX}neighbor.charm", neighbor.charm))
            default_neighbor_app = (
                f"{neighbor.charm}-neighbor"
                if self.topology == "single-model" and neighbor.charm == target.charm == self.target_application
                else neighbor.charm
            )
            if neighbor.application is not None and neighbor.application != default_neighbor_app:
                props.append((f"{SPEC_PROPERTY_PREFIX}neighbor.application", neighbor.application))
            for name in ("channel", "revision", "endpoint"):
                value = getattr(neighbor, name)
                if value is not None:
                    props.append((f"{SPEC_PROPERTY_PREFIX}neighbor.{name}", str(value)))
            for feature in sorted(neighbor.features or ()):
                props.append((f"{SPEC_PROPERTY_PREFIX}neighbor.features", feature))

        for goal in sorted(self.tests or ()):
            props.append((f"{SPEC_PROPERTY_PREFIX}tests", goal))
        return props

    @classmethod
    def from_junit_properties(cls, properties: Iterable[tuple[str, str]]) -> "RunSpec":
        """Reconstruct a ``RunSpec`` from ``charm_qa:test_suite`` and ``charm_qa:spec:*`` properties."""
        grouped: dict[str, list[str]] = {}
        for name, value in properties:
            if name == TEST_SUITE_PROPERTY or name.startswith(SPEC_PROPERTY_PREFIX):
                bucket = grouped.setdefault(name, [])
                if value not in bucket:
                    bucket.append(value)

        suites = grouped.pop(TEST_SUITE_PROPERTY, None)
        if suites != [CIT_TEST_SUITE]:
            raise ValueError(f"{TEST_SUITE_PROPERTY} must equal {CIT_TEST_SUITE!r}, got {suites!r}")

        spec_props = {key.removeprefix(SPEC_PROPERTY_PREFIX): values for key, values in grouped.items()}
        unknown = sorted(set(spec_props) - (_SCALAR_SPEC_KEYS | _LIST_SPEC_KEYS))
        if unknown:
            raise ValueError(f"unknown {SPEC_PROPERTY_PREFIX}* properties: {', '.join(unknown)}")

        def scalar(key: str, *, required: bool = False) -> str | None:
            values = spec_props.get(key)
            if not values:
                if required:
                    raise ValueError(f"missing required property {SPEC_PROPERTY_PREFIX}{key}")
                return None
            if len(values) != 1:
                raise ValueError(f"property {SPEC_PROPERTY_PREFIX}{key} must have a single value, got {values!r}")
            return values[0]

        def revision(key: str) -> int | None:
            raw = scalar(key)
            if raw is None:
                return None
            if not _STRICT_POSITIVE_INT_RE.match(raw):
                raise ValueError(f"property {SPEC_PROPERTY_PREFIX}{key} must be a positive integer, got {raw!r}")
            return int(raw)

        topology = scalar("topology", required=True)
        target_data: dict[str, Any] = {"charm": scalar("target.charm", required=True)}
        for name in ("application", "channel", "arch", "juju", "base", "endpoint", "role", "interface"):
            if (val := scalar(f"target.{name}")) is not None:
                target_data[name] = val
        if (target_rev := revision("target.revision")) is not None:
            target_data["revision"] = target_rev
        if "target.features" in spec_props:
            target_data["features"] = spec_props["target.features"]

        data: dict[str, Any] = {"topology": topology, "target": target_data}
        if any(key.startswith("neighbor.") for key in spec_props):
            neighbor_data: dict[str, Any] = {"charm": scalar("neighbor.charm", required=True)}
            for name in ("application", "channel", "endpoint"):
                if (val := scalar(f"neighbor.{name}")) is not None:
                    neighbor_data[name] = val
            if (neighbor_rev := revision("neighbor.revision")) is not None:
                neighbor_data["revision"] = neighbor_rev
            if "neighbor.features" in spec_props:
                neighbor_data["features"] = spec_props["neighbor.features"]
            data["neighbor"] = neighbor_data
        if "tests" in spec_props:
            data["tests"] = spec_props["tests"]
        return cls.model_validate(data)


class HostSpec(BaseModel):
    """The machine running the suite."""

    model_config = _STRICT

    arch: Arch
    juju: ExplicitChannel
    juju_version: Token
    juju_revision: Revision


class LockedTargetAppSpec(BaseModel):
    """The resolved charm under test."""

    model_config = _STRICT

    charm: Token
    application: Token
    channel: Channel
    revision: Revision
    # Required but nullable: null means no downgrade candidate exists.
    downgrade_revision: Revision | None
    arch: Arch
    juju: ExplicitChannel
    juju_version: Token
    base: Base
    features: SubstrateFeatures
    endpoint: Token | None = None
    role: Role | None = None
    interface: Token | None = None
    deployment: Deployment


class LockedNeighborAppSpec(BaseModel):
    """The resolved neighbor; ``features`` and ``deployment`` are only set across models."""

    model_config = _STRICT

    charm: Token
    application: Token
    channel: Channel
    revision: Revision
    arch: Arch
    juju: ExplicitChannel
    juju_version: Token
    base: Base
    features: SubstrateFeatures | None = None
    endpoint: Token | None = None
    role: Role | None = None
    interface: Token | None = None
    deployment: Deployment | None = None


class LockedRunSpec(BaseRunSpec):
    """A resolved run plan: every resolvable field is populated and ``origin`` is the input spec."""

    suite_commit: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    origin: RunSpec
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
        if origin.tests is not None and set(self.tests or ()) != set(origin.tests):
            unmet.append("tests differ")
        for field in ("charm", "channel", "revision", "arch", "juju", "base", "endpoint", "role", "interface"):
            pinned = getattr(origin.target, field)
            if pinned is not None and pinned != getattr(self.target, field):
                unmet.append(f"target.{field} differs from the pinned {pinned!r}")
        if self.target.application != origin.target_application:
            unmet.append("target.application differs")
        if not set(origin.target.features or ()) <= set(self.target.features):
            unmet.append("target.features lacks requested features")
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
        if self.topology != "single-model" and not set(pinned_neighbor.features or ()) <= set(
            self.neighbor.features or ()
        ):
            unmet.append("neighbor.features lacks requested features")
        return unmet

    def fulfills(self, origin: RunSpec) -> bool:
        """Whether this plan satisfies every constraint ``origin`` pins."""
        return not self._unmet(origin)

    @model_validator(mode="after")
    def _check_plan(self) -> "LockedRunSpec":
        for name, app in (("target", self.target), ("neighbor", self.neighbor)):
            if app is None:
                continue
            endpoint_metadata = (app.endpoint, app.role, app.interface)
            if any(value is not None for value in endpoint_metadata) and not all(
                value is not None for value in endpoint_metadata
            ):
                raise ValueError(f"{name}.endpoint, {name}.role and {name}.interface must be set together")
        if self.topology == "single-model":
            if self.neighbor is not None and (
                self.neighbor.features is not None or self.neighbor.deployment is not None
            ):
                raise ValueError("neighbor.features and neighbor.deployment must be null in single-model topology")
            if self.neighbor is not None and self.target.application == self.neighbor.application:
                raise ValueError("target and neighbor applications must differ in a single model")
            if self.neighbor is not None and (self.target.endpoint is None) != (self.neighbor.endpoint is None):
                raise ValueError("target and neighbor endpoints must be set together")
        else:
            if self.neighbor is None or self.neighbor.features is None or self.neighbor.deployment is None:
                raise ValueError(
                    f"topology {self.topology!r} requires neighbor, neighbor.features and neighbor.deployment"
                )
            if self.target.endpoint is None or self.neighbor.endpoint is None:
                raise ValueError(f"topology {self.topology!r} requires target and neighbor endpoints")
        if unmet := self._unmet(self.origin):
            raise ValueError(f"plan does not fulfill its origin: {'; '.join(unmet)}")
        return self


AnyRunSpec = RunSpec | LockedRunSpec


class HostEnvironmentSpec(BaseModel):
    model_config = _STRICT

    arch: Arch


class RoleEnvironmentSpec(BaseModel):
    """Capabilities of a target or neighbor slot."""

    model_config = _STRICT

    arch: Arch
    features: OfferedFeatures


class EnvironmentSpec(BaseModel):
    """What the slots provide (``--environment``)."""

    model_config = _STRICT

    host: HostEnvironmentSpec
    target: RoleEnvironmentSpec
    neighbor: RoleEnvironmentSpec | None = None

    @classmethod
    def from_file(cls, path: Path) -> "EnvironmentSpec":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


RUN_SPEC_KEY = pytest.StashKey[AnyRunSpec]()
ORIGIN_SPEC_KEY = pytest.StashKey[RunSpec]()
ENVIRONMENT_SPEC_KEY = pytest.StashKey[EnvironmentSpec]()

# TODO(#1386): Remove with the deprecated options, along with _spec_from_options.
_DEPRECATED_OPTIONS = {
    "target_charm": "--target-charm",
    "target_application": "--target-application",
    "target_endpoint": "--target-endpoint",
    "target_channel": "--target-channel",
    "target_revision": "--target-revision",
    "target_series": "--target-series",
    "target_downgrade_revision": "--target-downgrade-revision",
    "neighbor_charm": "--neighbor-charm",
    "neighbor_application": "--neighbor-application",
    "neighbor_endpoint": "--neighbor-endpoint",
    "same_controller": "--same-controller",
}


def option_or_none(config: pytest.Config, name: str) -> Any:
    """Return a CLI option value, treating the empty string the workflow forwards for "unset" as None."""
    return config.getoption(name, default=None) or None


def _deprecated_option(config: pytest.Config, dest: str) -> str | None:
    value = getattr(config.option, dest, None)
    # The workflow always forwards these options, as "default" or empty when unset.
    return None if value in (None, False, "", "default") else value


def _deprecated_revision(config: pytest.Config, dest: str) -> int | None:
    value = _deprecated_option(config, dest)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        pytest.exit(f"{_DEPRECATED_OPTIONS[dest]} must be an integer or 'default', got {value!r}.", returncode=4)


def _base_from_series(series: str | None) -> str | None:
    return series if series is None or "@" in series else f"ubuntu@{series}"


def _spec_from_options(config: pytest.Config) -> RunSpec:
    """Build a spec from the deprecated charm options.

    These options may be partial (for example only an application when starting from a
    deployed model), so the spec is not validated; fixtures fail when a test needs a
    missing field, and controller_spec validates the topology options.
    """
    # Partial values are expected here, so required fields may be None.
    target = TargetAppSpec.model_construct(
        charm=_deprecated_option(config, "target_charm"),  # type: ignore[arg-type]
        application=_deprecated_option(config, "target_application"),
        endpoint=_deprecated_option(config, "target_endpoint"),
        channel=_deprecated_option(config, "target_channel"),
        revision=_deprecated_revision(config, "target_revision"),
        base=_base_from_series(_deprecated_option(config, "target_series")),
    )
    neighbor_fields = {
        "charm": _deprecated_option(config, "neighbor_charm"),
        "application": _deprecated_option(config, "neighbor_application"),
        "endpoint": _deprecated_option(config, "neighbor_endpoint"),
    }
    neighbor = None
    if any(neighbor_fields.values()):
        neighbor = NeighborAppSpec.model_construct(**neighbor_fields)  # type: ignore[arg-type]
    topology: ModelTopology
    if config.option.same_controller:
        topology = "cross-model"
    elif option_or_none(config, "--neighbor-cloud") is not None:
        topology = "cross-controller"
    else:
        topology = "single-model"
    return RunSpec.model_construct(topology=topology, target=target, neighbor=neighbor, tests=None)


def _exit_invalid(what: str, path: Path, exc: Exception) -> NoReturn:
    pytest.exit(f"Invalid {what} {path}: {exc}", returncode=4)


def _load_spec(config: pytest.Config, spec_path: Path, locked: bool) -> AnyRunSpec:
    spec: AnyRunSpec
    try:
        data = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
        spec = LockedRunSpec.model_validate(data) if locked else RunSpec.model_validate(data)
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        _exit_invalid("run spec", spec_path, exc)

    conflicting = sorted(
        option for dest, option in _DEPRECATED_OPTIONS.items() if _deprecated_option(config, dest) is not None
    )
    if conflicting:
        pytest.exit(f"--spec cannot be combined with {', '.join(conflicting)}.", returncode=4)

    is_cmr = option_or_none(config, "--neighbor-cloud") is not None
    plan_only = bool(config.getoption("--plan-only", default=False))
    if (spec.topology == "single-model" and is_cmr) or (
        spec.topology != "single-model" and not is_cmr and not plan_only
    ):
        pytest.exit(
            f"topology {spec.topology!r} in the run spec requires --neighbor-cloud "
            "to be set only for cross-model and cross-controller topologies.",
            returncode=4,
        )
    return spec


def _load_environment(path: Path, topology: ModelTopology) -> EnvironmentSpec:
    try:
        environment = EnvironmentSpec.from_file(path)
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        _exit_invalid("environment", path, exc)
    if (environment.neighbor is None) != (topology == "single-model"):
        pytest.exit(
            f"Invalid environment {path}: neighbor must be set only when the topology is not single-model "
            f"(topology is {topology!r}).",
            returncode=4,
        )
    return environment


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--spec",
        type=Path,
        default=None,
        help=(
            "Path to a run spec YAML file describing the target, neighbor, topology and tests. "
            "Replaces the deprecated individual charm options and --same-controller."
        ),
    )
    parser.addoption(
        "--locked",
        action="store_true",
        default=False,
        help="Treat --spec as a resolved run plan: nothing is resolved at session start.",
    )
    parser.addoption(
        "--environment",
        type=Path,
        default=None,
        help="Path to an environment YAML file with the architecture and features of the host and slots.",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Resolve the run spec before other plugins validate options that depend on it."""
    spec_path: Path | None = config.getoption("--spec", default=None)
    locked: bool = config.getoption("--locked", default=False)
    if locked and spec_path is None:
        raise pytest.UsageError("--locked requires --spec.")

    spec: AnyRunSpec
    if spec_path is not None:
        spec = _load_spec(config, spec_path, locked)
        config.stash[ORIGIN_SPEC_KEY] = spec.origin if isinstance(spec, LockedRunSpec) else spec
    else:
        used = sorted(
            option for dest, option in _DEPRECATED_OPTIONS.items() if _deprecated_option(config, dest) is not None
        )
        if used:
            config.issue_config_time_warning(
                pytest.PytestDeprecationWarning(f"Deprecated options {', '.join(used)}: use --spec instead."),
                stacklevel=2,
            )
        spec = _spec_from_options(config)
    config.stash[RUN_SPEC_KEY] = spec

    environment_path: Path | None = config.getoption("--environment", default=None)
    if environment_path is not None:
        config.stash[ENVIRONMENT_SPEC_KEY] = _load_environment(environment_path, spec.topology)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Describe the unresolved run spec in JUnit; the junitxml plugin only exists after pytest_configure."""
    origin = session.config.stash.get(ORIGIN_SPEC_KEY, None)
    xml_reporter = session.config.stash.get(junitxml.xml_key, None)
    if origin is None or xml_reporter is None:
        return
    for name, value in origin.to_junit_properties():
        xml_reporter.add_global_property(name, value)


@pytest.fixture(scope="session")
def run_spec(request: pytest.FixtureRequest) -> AnyRunSpec:
    """The charms, topology and tests for this run."""
    return request.config.stash[RUN_SPEC_KEY]


@pytest.fixture(scope="session")
def environment_spec(request: pytest.FixtureRequest) -> EnvironmentSpec | None:
    """The slot capabilities from ``--environment``, if given."""
    return request.config.stash.get(ENVIRONMENT_SPEC_KEY, None)


def substrate_platform(features: list[str] | None) -> str | None:
    """The suite platform (``kubernetes`` or ``machine``) of a spec's substrate feature, if it names one."""
    substrates = [feature for feature in features or () if feature in SUBSTRATE_FEATURES]
    return _PLATFORMS[substrates[0]] if len(substrates) == 1 else None


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Restrict execution to the spec's tests before the scheduler plans the run."""
    if config.getoption("--plan-only", default=False):
        return
    spec = config.stash.get(RUN_SPEC_KEY, None)
    if spec is None or spec.tests is None:
        return
    wanted = set(spec.tests)
    unknown = wanted - {getattr(item, "originalname", item.name) for item in items}
    if unknown:
        pytest.exit(f"Run spec selects unknown tests: {', '.join(sorted(unknown))}.", returncode=4)
    selected = [item for item in items if getattr(item, "originalname", item.name) in wanted]
    deselected = [item for item in items if item not in selected]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    items[:] = selected
