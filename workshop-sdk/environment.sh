#!/usr/bin/env bash
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

export CHARM_QA_HOME="$HOME/.local/share/charm-qa"
export CHARM_QA_ROOT="$CHARM_QA_HOME/current"
export PROJECT_ROOT="$CHARM_QA_ROOT"
if [ -L "$CHARM_QA_ROOT" ] && [ "$(readlink "$CHARM_QA_ROOT")" = /project ]; then
    export UV_PROJECT_ENVIRONMENT="$CHARM_QA_HOME/development-venv"
else
    export UV_PROJECT_ENVIRONMENT="$CHARM_QA_ROOT/.venv"
fi
export MISE_DATA_DIR="$CHARM_QA_HOME/mise"
export MISE_CACHE_DIR="$CHARM_QA_HOME/cache/mise"
export MISE_CONFIG_DIR="$CHARM_QA_HOME/config/mise"
export MISE_TRUSTED_CONFIG_PATHS="${MISE_TRUSTED_CONFIG_PATHS:+$MISE_TRUSTED_CONFIG_PATHS:}$CHARM_QA_ROOT"
export UV_CACHE_DIR="$CHARM_QA_HOME/cache/uv"
export PATH="$PATH:/snap/bin"
