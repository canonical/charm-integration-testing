#!/bin/bash
#MISE description="Report charm test results to Test Observer"
#MISE raw_args=true
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

cd "$(dirname "$0")/.."
uv run --no-sync --all-packages python -m charm_test_reporter "$@"
