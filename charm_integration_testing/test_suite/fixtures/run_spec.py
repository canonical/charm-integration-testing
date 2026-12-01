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
    revision: int | None = Field(default=None, ge=0)
    series: str | None = Field(default=None, min_length=1)
    downgrade_revision: int | None = Field(default=None, ge=0)


class RunSpec(BaseModel):
    """Test intent for one run."""

    model_config = _STRICT

    model_topology: Literal["single-model", "cross-model", "cross-controller"] = "single-model"
    target: TargetSpec
    neighbor: CharmSpec | None = None
    tests: list[str] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _check_consistency(self) -> "RunSpec":
        if self.model_topology != "single-model" and self.neighbor is None:
            raise ValueError(f"model_topology {self.model_topology!r} requires a neighbor")
        if self.neighbor is not None and (self.target.endpoint is None or self.neighbor.endpoint is None):
            raise ValueError("target and neighbor endpoints are required when a neighbor is set")
        if self.tests is not None and len(set(self.tests)) != len(self.tests):
            raise ValueError("tests must not contain duplicates")
        return self

    @classmethod
    def from_file(cls, path: Path) -> "RunSpec":
        # YAML scalars such as revisions are already typed, so validate as Python data.
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


_RUN_SPEC_KEY = pytest.StashKey[RunSpec]()


def _spec_options(spec: RunSpec) -> dict[str, object]:
    """Map *spec* to the suite options it replaces, as ``dest -> value``."""
    target = spec.target
    options: dict[str, object] = {
        "target_charm": target.charm,
        "target_application": target.application,
        "target_endpoint": target.endpoint,
        "target_channel": target.channel or "default",
        "target_revision": "default" if target.revision is None else str(target.revision),
        "target_series": target.series or "default",
        "target_downgrade_revision": (
            "default" if target.downgrade_revision is None else str(target.downgrade_revision)
        ),
        "same_controller": spec.model_topology == "cross-model",
    }
    if spec.neighbor is not None:
        options |= {
            "neighbor_charm": spec.neighbor.charm,
            "neighbor_application": spec.neighbor.application,
            "neighbor_endpoint": spec.neighbor.endpoint,
        }
    return options


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-spec",
        type=str,
        default=None,
        help=(
            "Path to a run spec YAML file describing the target, neighbor, model topology and tests. "
            "Replaces the individual charm options and --same-controller."
        ),
    )


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Apply the run spec before other plugins validate the options it sets."""
    raw_path = config.getoption("--run-spec", default=None)
    if raw_path is None:
        return
    path = Path(raw_path)
    try:
        spec = RunSpec.from_file(path)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        pytest.exit(f"Invalid run spec {path}: {exc}", returncode=4)

    options = _spec_options(spec)
    # TODO(#1386): Drop this check once the individual options are removed.
    conflicting = sorted(
        "--" + dest.replace("_", "-")
        for dest in options
        if getattr(config.option, dest) not in (None, False, "default")
    )
    if conflicting:
        pytest.exit(f"--run-spec cannot be combined with {', '.join(conflicting)}.", returncode=4)

    is_cmr = config.getoption("--neighbor-cloud", default=None) is not None
    if is_cmr != (spec.model_topology != "single-model"):
        pytest.exit(
            f"model_topology {spec.model_topology!r} in the run spec requires --neighbor-cloud "
            "to be set only for cross-model and cross-controller topologies.",
            returncode=4,
        )

    for dest, value in options.items():
        setattr(config.option, dest, value)
    config.stash[_RUN_SPEC_KEY] = spec


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only the spec's tests, before the scheduler plans the run."""
    spec = config.stash.get(_RUN_SPEC_KEY, None)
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
