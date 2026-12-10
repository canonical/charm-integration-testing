# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from collections.abc import Callable

import pytest
from test_suite.scheduler.states import State


@pytest.mark.state(requires=State.NO_CONTROLLER, provides=State.EMPTY_MODEL)
def test_bridge(execution_metadata: Callable[[str, str], None]) -> None:
    execution_metadata("charm", "mysql")
    execution_metadata("charm", "zookeeper")
    execution_metadata("charm", "mysql")
    execution_metadata("", "ignored")
    execution_metadata("charm", " ")


@pytest.mark.state(requires=State.EMPTY_MODEL)
def test_destination(execution_metadata: Callable[[str, str], None]) -> None:
    execution_metadata("charm", "postgresql")
    execution_metadata("special_chars", 'a, "b" ["c"]')
