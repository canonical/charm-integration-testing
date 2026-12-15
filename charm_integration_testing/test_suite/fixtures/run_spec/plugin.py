# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The ``--spec`` suite option: load the run spec, expose it to fixtures and record it in JUnit.

A spec only describes what to test. Where to test (clouds, setup) and what already exists
(``--current-state``, bundles, controllers, models) stay as separate options.
"""

from pathlib import Path

import pytest
import yaml
from _pytest import junitxml

from test_suite.fixtures.environment import EnvironmentSpec
from test_suite.fixtures.run_spec.extras import to_extras
from test_suite.fixtures.run_spec.options import (
    option_or_none,
    spec_from_deprecated_options,
    used_deprecated_options,
)
from test_suite.fixtures.run_spec.schema import RunSpec

RUN_SPEC_KEY = pytest.StashKey[RunSpec]()
ENVIRONMENT_SPEC_KEY = pytest.StashKey[EnvironmentSpec]()


def _load_spec(config: pytest.Config, spec_path: Path) -> RunSpec:
    try:
        spec = RunSpec.from_file(spec_path)
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        pytest.exit(f"Invalid run spec {spec_path}: {exc}", returncode=4)

    if conflicting := used_deprecated_options(config):
        pytest.exit(f"--spec cannot be combined with {', '.join(conflicting)}.", returncode=4)
    plan_only = config.getoption("--plan-only", default=False)
    if plan_only:
        return spec
    unsupported = []
    for field in ("suite_commit", "origin", "host", "juju"):
        if getattr(spec, field) is not None:
            unsupported.append(field)
    for name, app in (("target", spec.target), ("neighbor", spec.neighbor)):
        if app is None:
            continue
        fields = ["juju", "juju_version", "role", "interface", "deployment", "s3_api"]
        if name == "neighbor":
            fields += ["arch", "base"]
        for field in fields:
            if getattr(app, field) is not None:
                unsupported.append(f"{name}.{field}")
        if name == "target" and "downgrade_revision" in app.model_fields_set:
            unsupported.append("target.downgrade_revision")
    if unsupported:
        pytest.exit(
            "The suite cannot yet honor these run spec constraints: " + ", ".join(unsupported),
            returncode=4,
        )
    if option_or_none(config, "--current-state") not in (None, "no_bundle"):
        if any(getattr(spec.target, field) is not None for field in ("channel", "revision", "arch", "base")):
            pytest.exit("Target release constraints require --current-state=no_bundle.", returncode=4)
        if spec.neighbor and (spec.neighbor.channel or spec.neighbor.revision):
            pytest.exit("Neighbor release pins require --current-state=no_bundle.", returncode=4)
    if spec.neighbor is not None:
        if (spec.target.endpoint is None) != (spec.neighbor.endpoint is None):
            pytest.exit("The suite requires target and neighbor endpoints together.", returncode=4)
        if spec.topology != "single-model" and spec.target.endpoint is None:
            pytest.exit("The suite requires both endpoints for cross-model topologies.", returncode=4)

    is_cmr = option_or_none(config, "--neighbor-cloud") is not None
    if (spec.topology == "single-model") == is_cmr:
        pytest.exit(
            f"topology {spec.topology!r} in the run spec requires --neighbor-cloud "
            "to be set only for cross-model and cross-controller topologies.",
            returncode=4,
        )
    return spec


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
    parser.addoption("--environment", type=Path, default=None, help="Available planning environment YAML.")
    parser.addoption("--locked", action="store_true", default=False, help="Execute a resolved run spec.")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Resolve the run spec before other plugins validate options that depend on it."""
    spec_path: Path | None = config.getoption("--spec", default=None)
    if config.getoption("--locked", default=False):
        pytest.exit("Locked execution is unavailable until recorded bundles can be deployed (#1418).", returncode=4)
    if spec_path is not None:
        spec = _load_spec(config, spec_path)
    else:
        if used := used_deprecated_options(config):
            config.issue_config_time_warning(
                pytest.PytestDeprecationWarning(f"Deprecated options {', '.join(used)}: use --spec instead."),
                stacklevel=2,
            )
        spec = spec_from_deprecated_options(config)
    config.stash[RUN_SPEC_KEY] = spec
    environment_path: Path | None = config.getoption("--environment", default=None)
    if environment_path is not None:
        try:
            config.stash[ENVIRONMENT_SPEC_KEY] = EnvironmentSpec.from_file(environment_path)
        except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
            pytest.exit(f"Invalid environment {environment_path}: {exc}", returncode=4)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Describe a ``--spec`` run in JUnit; the junitxml plugin only exists after pytest_configure."""
    config = session.config
    xml_reporter = config.stash.get(junitxml.xml_key, None)
    if config.getoption("--spec", default=None) is None or xml_reporter is None:
        return
    spec = config.stash[RUN_SPEC_KEY]
    for name, values in to_extras(spec.origin or spec).items():
        for value in values:
            xml_reporter.add_global_property(name, value)


@pytest.fixture(scope="session")
def run_spec(request: pytest.FixtureRequest) -> RunSpec:
    """The charms, topology and tests for this run."""
    return request.config.stash[RUN_SPEC_KEY]


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only the spec's tests, before the scheduler plans the run."""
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
