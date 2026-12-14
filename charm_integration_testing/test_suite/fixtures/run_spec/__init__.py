# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The run spec: what a run covers. Register ``test_suite.fixtures.run_spec.plugin`` for ``--spec``."""

from test_suite.fixtures.run_spec.extras import from_extras, to_extras
from test_suite.fixtures.run_spec.schema import NeighborAppSpec, RunSpec, TargetAppSpec, substrate_platform

__all__ = ["NeighborAppSpec", "RunSpec", "TargetAppSpec", "from_extras", "substrate_platform", "to_extras"]
