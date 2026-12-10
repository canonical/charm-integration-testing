# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from test_suite.conftest import execution_metadata

__all__ = ["execution_metadata"]

pytest_plugins = ["test_suite.scheduler.plugin"]
