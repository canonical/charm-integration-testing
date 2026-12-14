#!/bin/bash
#MISE description="Run charm test reporter unit tests"
#MISE raw_args=true
#MISE alias="test:charm-test-reporter"
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

cd "$(dirname "$0")/.."
uv run --no-sync --all-packages -- pytest ./charm_test_reporter/tests "$@"
