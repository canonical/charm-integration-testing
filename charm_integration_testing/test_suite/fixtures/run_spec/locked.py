# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Validate a resolved run spec before locked execution."""

from pydantic import BaseModel

from bundle_builder_x import JujuVersion
from test_suite.fixtures.run_spec.schema import RunSpec, requested_substrates

SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64", "ppc64el", "riscv64", "s390x"})


def _check_pins(actual: BaseModel, requested: BaseModel, path: str) -> None:
    for field in requested.model_fields_set:
        if field in {"origin", "tests"}:
            continue
        pinned = getattr(requested, field)
        value = getattr(actual, field)
        name = f"{path}.{field}" if path else field
        if isinstance(pinned, BaseModel):
            if value is None:
                raise ValueError(f"{name} is missing")
            _check_pins(value, pinned, name)
        elif pinned is not None or (name == "target.downgrade_revision" and field in requested.model_fields_set):
            if value != pinned:
                raise ValueError(f"{name} differs from the requested value")


def validate_resolved(spec: RunSpec) -> None:
    """Reject an incomplete or inconsistent spec without resolving anything."""
    if spec.origin is not None:
        if (
            spec.topology != spec.origin.topology
            or (spec.tests is None) != (spec.origin.tests is None)
            or (spec.tests is not None and set(spec.tests) != set(spec.origin.tests or ()))
        ):
            raise ValueError("topology or tests differ from origin")
        if (spec.neighbor is None) != (spec.origin.neighbor is None):
            raise ValueError("neighbor differs from origin")
        _check_pins(spec, spec.origin, "")

    required = ("application", "channel", "revision", "arch", "juju", "juju_version", "base", "deployment")
    for name in ("suite_commit", "host", "juju"):
        if getattr(spec, name) is None:
            raise ValueError(f"{name} is required")
    assert spec.host is not None and spec.juju is not None
    for name in ("arch", "juju_version", "juju_revision"):
        if getattr(spec.host, name) is None:
            raise ValueError(f"host.{name} is required")
    if spec.juju.channel is None:
        raise ValueError("juju.channel is required")
    if "downgrade_revision" not in spec.target.model_fields_set:
        raise ValueError("target.downgrade_revision must be specified, including null")
    if len(requested_substrates(spec.target)) != 1:
        raise ValueError("target requires exactly one substrate")
    if spec.origin is not None:
        if spec.target.application != spec.origin.target_application:
            raise ValueError("target application differs from origin")
        if spec.neighbor is not None and spec.neighbor.application != spec.origin.neighbor_application:
            raise ValueError("neighbor application differs from origin")

    versions = [spec.host.juju_version]
    for name, app in (("target", spec.target), ("neighbor", spec.neighbor)):
        if app is None:
            continue
        fields = required if name == "target" or spec.topology != "single-model" else required[:-1]
        for field in fields:
            if getattr(app, field) is None:
                raise ValueError(f"{name}.{field} is required")
        if app.arch not in SUPPORTED_ARCHITECTURES:
            raise ValueError(f"unsupported {name} architecture: {app.arch}")
        if app.arch != spec.host.arch:
            raise ValueError("host, target and neighbor architectures must match")
        if any(value is not None for value in (app.endpoint, app.role, app.interface)) and not all(
            value is not None for value in (app.endpoint, app.role, app.interface)
        ):
            raise ValueError(f"{name} endpoint, role and interface must be set together")
        versions.append(app.juju_version)
    if spec.topology == "single-model":
        if spec.neighbor is not None and spec.neighbor.deployment is not None:
            raise ValueError("neighbor deployment must be omitted in a single model")
    elif spec.neighbor is None or len(requested_substrates(spec.neighbor)) != 1:
        raise ValueError("cross-model topology requires one neighbor substrate")
    if spec.neighbor is not None:
        if (spec.target.endpoint is None) != (spec.neighbor.endpoint is None):
            raise ValueError("target and neighbor endpoints must be set together")
        if spec.topology != "single-model" and spec.target.endpoint is None:
            raise ValueError("cross-model topology requires both endpoints")
    if spec.neighbor is not None and spec.target.endpoint is not None:
        if spec.neighbor.role == spec.target.role or spec.neighbor.interface != spec.target.interface:
            raise ValueError("neighbor endpoint role and interface are incompatible with target")
    parsed = [JujuVersion.parse(version) for version in versions if version is not None]
    if len({(version.major, version.minor) for version in parsed}) != 1:
        raise ValueError("host and model Juju versions must have the same major.minor")
