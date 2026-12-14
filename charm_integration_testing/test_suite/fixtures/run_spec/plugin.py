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

from test_suite.fixtures.run_spec.extras import to_extras
from test_suite.fixtures.run_spec.options import (
    option_or_none,
    spec_from_deprecated_options,
    used_deprecated_options,
)
from test_suite.fixtures.run_spec.schema import RunSpec

RUN_SPEC_KEY = pytest.StashKey[RunSpec]()


def _load_spec(config: pytest.Config, spec_path: Path) -> RunSpec:
    try:
        spec = RunSpec.from_file(spec_path)
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as exc:
        pytest.exit(f"Invalid run spec {spec_path}: {exc}", returncode=4)

    if conflicting := used_deprecated_options(config):
        pytest.exit(f"--spec cannot be combined with {', '.join(conflicting)}.", returncode=4)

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


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Resolve the run spec before other plugins validate options that depend on it."""
    spec_path: Path | None = config.getoption("--spec", default=None)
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


def pytest_sessionstart(session: pytest.Session) -> None:
    """Describe a ``--spec`` run in JUnit; the junitxml plugin only exists after pytest_configure."""
    config = session.config
    xml_reporter = config.stash.get(junitxml.xml_key, None)
    if config.getoption("--spec", default=None) is None or xml_reporter is None:
        return
    for name, values in to_extras(config.stash[RUN_SPEC_KEY]).items():
        for value in values:
            xml_reporter.add_global_property(name, value)


@pytest.fixture(scope="session")
def run_spec(request: pytest.FixtureRequest) -> RunSpec:
    """The charms, topology and tests for this run."""
    return request.config.stash[RUN_SPEC_KEY]


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only the spec's tests, before the scheduler plans the run."""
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
