# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Collection-only observer loaded by the selected checkout's pytest runner.

This module deliberately imports no CIT code: option parsing and scheduling
belong to the selected checkout, including when it predates this helper.
"""

import hashlib
import inspect
import json
import os
import platform
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NoReturn

import pytest

_OUTPUTS = pytest.StashKey[dict[str, Any]]()
_COLLECT_ONLY = pytest.StashKey[bool]()


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: _json_value(item) for key, item in value.items()}
    raise TypeError(f"Cannot preview pytest setting of type {type(value).__name__}")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    if not os.environ.get("CIT_REPRODUCTION_PREVIEW"):
        raise pytest.UsageError("The reproduction observer requires a preview output path")
    # Capture the caller's effective setting before enforcing a safe preview.
    # This also catches aliases and options inherited from pytest configuration.
    config.stash[_COLLECT_ONLY] = config.option.collectonly
    config.option.collectonly = True
    # Collection must not overwrite execution logs or JUnit evidence.
    outputs = {}
    for name in ("xmlpath", "log_file"):
        if hasattr(config.option, name):
            outputs[name] = config.getoption(name)
            setattr(config.option, name, None if name == "xmlpath" else os.devnull)
    config.stash[_OUTPUTS] = outputs


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> bool:
    return True


@pytest.hookimpl(tryfirst=True)
def pytest_fixture_setup(fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest) -> NoReturn:
    raise pytest.UsageError("Reproduction preview must not execute fixtures")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_collection_finish(session: pytest.Session) -> Iterator[None]:
    yield
    config = session.config
    options = dict(vars(config.option))
    outputs = config.stash[_OUTPUTS]
    options.update(outputs)
    options["collectonly"] = config.stash[_COLLECT_ONLY]
    options["plugins"] = [
        name for name in options.get("plugins", []) if name not in ("reproduction_pytest", "no:cacheprovider")
    ]
    # Query registered settings, not copied defaults. Unknown historical ini keys
    # are retained separately rather than assigned current-version semantics.
    ini = {}
    unregistered_ini = {}
    for name in sorted(
        set(config.inicfg)
        | {"addopts", "timeout", "timeout_method", "timeout_func_only", "log_cli", "log_cli_level", "log_file"}
    ):
        try:
            ini[name] = config.getini(name)
        except ValueError:
            if name in config.inicfg:
                unregistered_ini[name] = config.inicfg[name]

    hooks = []
    for hook in sorted(config.hook.pytest_collection_modifyitems.get_hookimpls(), key=lambda hook: hook.plugin_name):
        source = inspect.getsourcefile(hook.function)
        hooks.append(
            {
                "plugin": hook.plugin_name,
                "source": source,
                "sha256": hashlib.sha256(Path(source).read_bytes()).hexdigest() if source else None,
            }
        )
    tests = []
    for item in session.items:
        tests.append(
            {
                "nodeid": item.nodeid,
                "injected_marker": item.get_closest_marker("injected") is not None,
                "fixtures_not_evaluated": sorted(item.fixturenames) if isinstance(item, pytest.Function) else [],
            }
        )
    report = {
        "scope": "Collection and parser settings only; fixtures and tests were not executed",
        "python": {"executable": sys.executable, "version": platform.python_version()},
        "pytest_version": pytest.__version__,
        "rootdir": str(config.rootpath),
        "config_file": str(config.inipath) if config.inipath else None,
        "config_sha256": hashlib.sha256(config.inipath.read_bytes()).hexdigest() if config.inipath else None,
        "parsed_options": _json_value(options),
        "ini_settings": _json_value(ini),
        "unregistered_ini": _json_value(unregistered_ini),
        "collection_hooks": hooks,
        "plugin_versions": sorted(
            (
                {"name": dist.project_name, "version": dist.version}
                for _, dist in config.pluginmanager.list_plugin_distinfo()
            ),
            key=lambda dist: dist["name"],
        ),
        "scheduled_tests": tests,
        "runtime_unknown": [
            "Fixture-derived defaults, generated names, configuration contents and live environment state",
            "Charm/resource resolution, deployment extensions and validation availability",
            "Runtime skips, failures and scheduler recovery can change the initial schedule",
        ],
        "preview_controls": [
            "Collection only; fixture setup and the test loop are blocked",
            "Cache provider disabled; cache-dependent selection is unsupported",
            "JUnit and file logging suppressed; collection still imports the selected checkout's code and plugins",
        ],
    }
    Path(os.environ["CIT_REPRODUCTION_PREVIEW"]).write_text(json.dumps(report, indent=2) + "\n")
