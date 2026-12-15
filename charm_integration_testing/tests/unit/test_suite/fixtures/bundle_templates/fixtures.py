# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging

import pytest
from test_suite.conftest import (
    bundle_mermaid_output,
    neighbor_application,
    neighbor_arch,
    neighbor_bundle,
    neighbor_charm,
    neighbor_endpoint,
    neighbor_platform,
    pytest_addoption,
    target_application,
    target_arch,
    target_bundle,
    target_channel,
    target_charm,
    target_downgrade_resources,
    target_downgrade_revision,
    target_endpoint,
    target_platform,
    target_revision,
    target_series,
)

__all__ = [
    "pytest_addoption",
    "target_bundle",
    "neighbor_bundle",
    "bundle_mermaid_output",
    "target_application",
    "target_endpoint",
    "neighbor_application",
    "neighbor_endpoint",
    "target_charm",
    "neighbor_charm",
    "target_channel",
    "target_revision",
    "target_series",
    "target_platform",
    "target_arch",
    "neighbor_platform",
    "neighbor_arch",
    "target_downgrade_revision",
    "target_downgrade_resources",
]

pytest_plugins = [
    "test_suite.fixtures.bundle",
    "test_suite.fixtures.controller_spec",
    "test_suite.fixtures.run_spec.plugin",
    "test_suite.scheduler.plugin",
]


@pytest.fixture(scope="session")
def logger() -> logging.Logger:
    return logging.getLogger("bundle-resolution")


@pytest.fixture(scope="session")
def git_client() -> object:
    return object()
