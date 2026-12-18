# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Read the suite's command line options as a run spec."""

from typing import Any

import pytest

from test_suite.fixtures.run_spec.schema import ModelTopology, NeighborAppSpec, RunSpec, TargetAppSpec

# TODO(#1386): Remove with the deprecated options, along with spec_from_deprecated_options.
DEPRECATED_OPTIONS = {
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


def deprecated_option(config: pytest.Config, dest: str) -> str | None:
    value = getattr(config.option, dest)
    # The workflow always forwards these options, as "default" or empty when unset.
    return None if value in (None, False, "", "default") else value


def used_deprecated_options(config: pytest.Config) -> list[str]:
    return sorted(option for dest, option in DEPRECATED_OPTIONS.items() if deprecated_option(config, dest) is not None)


def _deprecated_revision(config: pytest.Config, dest: str) -> int | None:
    value = deprecated_option(config, dest)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        pytest.exit(f"{DEPRECATED_OPTIONS[dest]} must be an integer or 'default', got {value!r}.", returncode=4)


def _base_from_series(series: str | None) -> str | None:
    return series if series is None or "@" in series else f"ubuntu@{series}"


def spec_from_deprecated_options(config: pytest.Config) -> RunSpec:
    """Build a spec from the deprecated charm options.

    These options may be partial (for example only an application when starting from a
    deployed model), so the spec is not validated; fixtures fail when a test needs a
    missing field, and controller_spec validates the topology options.
    """
    # Partial values are expected here, so required fields may be None.
    target = TargetAppSpec.model_construct(
        charm=deprecated_option(config, "target_charm"),  # type: ignore[arg-type]
        application=deprecated_option(config, "target_application"),
        endpoint=deprecated_option(config, "target_endpoint"),
        channel=deprecated_option(config, "target_channel"),
        revision=_deprecated_revision(config, "target_revision"),
        base=_base_from_series(deprecated_option(config, "target_series")),
    )
    neighbor_fields = {
        "charm": deprecated_option(config, "neighbor_charm"),
        "application": deprecated_option(config, "neighbor_application"),
        "endpoint": deprecated_option(config, "neighbor_endpoint"),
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
