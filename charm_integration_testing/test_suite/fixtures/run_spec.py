# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Load a run spec (``--run-spec``): the charms, model topology and tests a run covers.

The spec only describes what to test. Where to test (clouds, setup) and what
already exists (``--current-state``, bundles, controllers, models) stay as
separate options.
"""

from pathlib import Path
from typing import Literal

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ModelTopology = Literal["single-model", "cross-model", "cross-controller"]

_STRICT = ConfigDict(extra="forbid", frozen=True, strict=True)


class CharmSpec(BaseModel):
    """A charm deployed as a named application."""

    model_config = _STRICT

    charm: str = Field(min_length=1)
    application: str = Field(min_length=1)
    endpoint: str | None = Field(default=None, min_length=1)


class TargetSpec(CharmSpec):
    """The charm under test, optionally pinned to a release."""

    channel: str | None = Field(default=None, min_length=1)
    revision: int | None = Field(default=None, ge=1)
    series: str | None = Field(default=None, min_length=1)
    downgrade_revision: int | None = Field(default=None, ge=1)


class RunSpec(BaseModel):
    """Test intent for one run."""

    model_config = _STRICT

    model_topology: ModelTopology = "single-model"
    target: TargetSpec
    neighbor: CharmSpec | None = None
    tests: list[str] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _check_consistency(self) -> "RunSpec":
        if self.model_topology != "single-model" and self.neighbor is None:
            raise ValueError(f"model_topology {self.model_topology!r} requires a neighbor")
        if self.neighbor is not None and (self.target.endpoint is None or self.neighbor.endpoint is None):
            raise ValueError("target and neighbor endpoints are required when a neighbor is set")
        if (
            self.model_topology == "single-model"
            and self.neighbor is not None
            and self.target.application == self.neighbor.application
        ):
            raise ValueError("target and neighbor applications must differ for single-model topology")
        if self.tests is not None and len(set(self.tests)) != len(self.tests):
            raise ValueError("tests must not contain duplicates")
        return self

    @classmethod
    def from_file(cls, path: Path) -> "RunSpec":
        # YAML scalars such as revisions are already typed, so validate as Python data.
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


RUN_SPEC_KEY = pytest.StashKey[RunSpec]()
RUN_SPEC_ERROR_KEY = pytest.StashKey[str]()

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


def _spec_from_options(config: pytest.Config) -> RunSpec:
    """Build a spec from the deprecated charm options.

    These options may be partial (for example only an application when starting from a
    deployed model), so the spec is not validated; fixtures fail when a test needs a
    missing field, and controller_spec validates the topology options.
    """
    # Partial values are expected here, so required fields may be None.
    target = TargetSpec.model_construct(
        charm=_deprecated_option(config, "target_charm"),  # type: ignore[arg-type]
        application=_deprecated_option(config, "target_application"),  # type: ignore[arg-type]
        endpoint=_deprecated_option(config, "target_endpoint"),
        channel=_deprecated_option(config, "target_channel"),
        revision=_deprecated_revision(config, "target_revision"),
        series=_deprecated_option(config, "target_series"),
        downgrade_revision=_deprecated_revision(config, "target_downgrade_revision"),
    )
    neighbor_fields = {
        "charm": _deprecated_option(config, "neighbor_charm"),
        "application": _deprecated_option(config, "neighbor_application"),
        "endpoint": _deprecated_option(config, "neighbor_endpoint"),
    }
    neighbor = None
    if any(neighbor_fields.values()):
        neighbor = CharmSpec.model_construct(**neighbor_fields)  # type: ignore[arg-type]
    model_topology: ModelTopology
    if config.option.same_controller:
        model_topology = "cross-model"
    elif config.getoption("--neighbor-cloud", default=None) is not None:
        model_topology = "cross-controller"
    else:
        model_topology = "single-model"
    return RunSpec.model_construct(model_topology=model_topology, target=target, neighbor=neighbor, tests=None)


def _load_spec(config: pytest.Config, path: Path, *, plan_only: bool = False) -> RunSpec:
    try:
        spec = RunSpec.from_file(path)
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError) as exc:
        pytest.exit(f"Invalid run spec {path}: {exc}", returncode=4)

    conflicting = sorted(
        option for dest, option in _DEPRECATED_OPTIONS.items() if _deprecated_option(config, dest) is not None
    )
    if conflicting:
        pytest.exit(f"--run-spec cannot be combined with {', '.join(conflicting)}.", returncode=4)

    is_cmr = config.getoption("--neighbor-cloud", default=None) is not None
    if not plan_only and is_cmr != (spec.model_topology != "single-model"):
        pytest.exit(
            f"model_topology {spec.model_topology!r} in the run spec requires --neighbor-cloud "
            "to be set only for cross-model and cross-controller topologies.",
            returncode=4,
        )
    return spec


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-spec",
        type=str,
        default=None,
        help=(
            "Path to a run spec YAML file describing the target, neighbor, model topology and tests. "
            "Replaces the deprecated individual charm options and --same-controller."
        ),
    )
    parser.addoption(
        "--plan-only",
        action="store_true",
        help="Build and write a run plan during collection without running tests.",
    )
    parser.addoption(
        "--target-offered-features",
        type=str,
        default=None,
        help="Comma-separated features offered to the target role when using --plan-only.",
    )
    parser.addoption(
        "--neighbor-offered-features",
        type=str,
        default=None,
        help="Comma-separated features offered to the neighbor role when using --plan-only.",
    )
    parser.addoption(
        "--juju-channel",
        type=str,
        default="3/stable",
        help="Juju client snap channel recorded in a run plan (default: 3/stable).",
    )
    parser.addoption(
        "--plan-output",
        type=str,
        default="run-plan.yaml",
        help="Path for the run plan written by --plan-only (default: run-plan.yaml).",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Resolve the run spec before other plugins validate options that depend on it."""
    plan_only = config.getoption("--plan-only")
    raw_path = config.getoption("--run-spec", default=None)
    if plan_only and raw_path is None:
        config.stash[RUN_SPEC_ERROR_KEY] = "--plan-only requires --run-spec."
        return
    if raw_path is not None:
        try:
            config.stash[RUN_SPEC_KEY] = _load_spec(config, Path(raw_path), plan_only=plan_only)
        except pytest.exit.Exception as exc:
            if not plan_only:
                raise
            config.stash[RUN_SPEC_ERROR_KEY] = str(exc)
        return
    if plan_only:
        config.stash[RUN_SPEC_ERROR_KEY] = "--plan-only requires --run-spec."
        return
    used = sorted(
        option for dest, option in _DEPRECATED_OPTIONS.items() if _deprecated_option(config, dest) is not None
    )
    if used:
        config.issue_config_time_warning(
            pytest.PytestDeprecationWarning(f"Deprecated options {', '.join(used)}: use --run-spec instead."),
            stacklevel=2,
        )
    config.stash[RUN_SPEC_KEY] = _spec_from_options(config)


@pytest.fixture(scope="session")
def run_spec(request: pytest.FixtureRequest) -> RunSpec:
    """The charms, model topology and tests for this run."""
    return request.config.stash[RUN_SPEC_KEY]


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only the spec's tests, before the scheduler plans the run."""
    if config.getoption("--plan-only"):
        from .plan_only import (
            PLAN_ERROR_EXIT_CODE,
            PLAN_REJECTED_EXIT_CODE,
            PlanRejectedError,
            _run_plan,
            add_failure_properties,
            clear_collected_items,
        )

        config_error = config.stash.get(RUN_SPEC_ERROR_KEY, None)
        if config_error is not None:
            clear_collected_items(config, items)
            add_failure_properties(config, config_error)
            pytest.exit(config_error, returncode=PLAN_ERROR_EXIT_CODE)

        spec = config.stash.get(RUN_SPEC_KEY, None)
        if spec is None:
            message = "--plan-only could not load a run spec."
            clear_collected_items(config, items)
            add_failure_properties(config, message)
            pytest.exit(message, returncode=PLAN_ERROR_EXIT_CODE)

        try:
            plan_path = _run_plan(config, items, spec)
        except PlanRejectedError as exc:
            clear_collected_items(config, items)
            add_failure_properties(config, str(exc), exc.metadata)
            pytest.exit(str(exc), returncode=PLAN_REJECTED_EXIT_CODE)
        except pytest.exit.Exception as exc:
            clear_collected_items(config, items)
            add_failure_properties(config, str(exc))
            raise
        except Exception as exc:
            clear_collected_items(config, items)
            add_failure_properties(config, str(exc))
            pytest.exit(str(exc), returncode=PLAN_ERROR_EXIT_CODE)

        clear_collected_items(config, items)
        pytest.exit(f"Run plan written to {plan_path}.", returncode=0)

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
