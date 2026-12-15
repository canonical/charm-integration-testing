# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Convert a run spec to and from generic ``dict[str, list[str]]`` extras.

The extras are what the test reporter records for a run: ``charm_qa:test_suite`` plus one
``charm_qa:spec:<field path>`` entry per field the spec sets. A field path follows the spec's
own schema (``target.k8s-api``), so the codec needs no list of fields. Capability flags are
written as ``true`` only; an omitted key is a don't-care, so an explicit ``null`` and an
omitted field are the same spec.
"""

import json
import re
from collections.abc import Mapping, Sequence
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from test_suite.fixtures.run_spec.schema import RunSpec

TEST_SUITE_PROPERTY = "charm_qa:test_suite"
TEST_SUITE_NAME = "charm-integration-testing"
SPEC_PROPERTY_PREFIX = "charm_qa:spec:"

# The schema version is not part of the recorded spec.
_UNRECORDED = frozenset({"version"})
_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")


def to_extras(spec: RunSpec) -> dict[str, list[str]]:
    """Encode ``spec`` as ``charm_qa:test_suite`` and ``charm_qa:spec:*`` extras."""
    extras = {TEST_SUITE_PROPERTY: [TEST_SUITE_NAME]}

    def visit(model: BaseModel, prefix: str = "") -> None:
        for field, info in type(model).model_fields.items():
            if field in _UNRECORDED:
                continue
            value = getattr(model, field)
            path = f"{prefix}.{info.alias or field}" if prefix else info.alias or field
            if isinstance(value, BaseModel):
                visit(value, path)
            elif value is not None:
                extras[f"{SPEC_PROPERTY_PREFIX}{path}"] = _encode(value)
            elif field == "downgrade_revision" and field in model.model_fields_set:
                extras[f"{SPEC_PROPERTY_PREFIX}{path}"] = ["null"]

    visit(spec)
    return extras


def from_extras(extras: Mapping[str, Sequence[str]]) -> RunSpec:
    """Reconstruct the spec written by :func:`to_extras`.

    Repeated identical values are tolerated; conflicting values are rejected.
    """
    grouped: dict[str, list[str]] = {}
    for name, values in extras.items():
        if name == TEST_SUITE_PROPERTY or name.startswith(SPEC_PROPERTY_PREFIX):
            bucket = grouped.setdefault(name, [])
            bucket.extend(value for value in values if value not in bucket)

    suites = grouped.pop(TEST_SUITE_PROPERTY, None)
    if suites != [TEST_SUITE_NAME]:
        raise ValueError(f"{TEST_SUITE_PROPERTY} must equal {TEST_SUITE_NAME!r}, got {suites!r}")
    if f"{SPEC_PROPERTY_PREFIX}topology" not in grouped:
        raise ValueError(f"missing required property {SPEC_PROPERTY_PREFIX}topology")

    data: dict[str, Any] = {}
    unknown: list[str] = []
    for name, values in grouped.items():
        path = name.removeprefix(SPEC_PROPERTY_PREFIX).split(".")
        model: type[BaseModel] = RunSpec
        container = data
        for part in path[:-1]:
            found = _find_field(model, part)
            submodel = _submodel(found[1]) if found else None
            if found is None or submodel is None:
                break
            container = container.setdefault(found[0], {})
            model = submodel
        else:
            found = _find_field(model, path[-1])
            if found is not None and _submodel(found[1]) is None:
                container[found[0]] = _decode(name, found[1], values)
                continue
        unknown.append(name)
    if unknown:
        raise ValueError(f"unknown {SPEC_PROPERTY_PREFIX}* properties: {', '.join(sorted(unknown))}")
    return RunSpec.model_validate(data)


def _encode(value: Any) -> list[str]:
    if isinstance(value, list):
        return sorted(value)
    if isinstance(value, dict):
        return [json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)]
    return ["true" if value is True else str(value)]


def _find_field(model: type[BaseModel], key: str) -> tuple[str, FieldInfo] | None:
    for name, info in model.model_fields.items():
        if name not in _UNRECORDED and key == (info.alias or name):
            return name, info
    return None


def _atoms(annotation: Any) -> list[Any]:
    """The concrete types and literal values a field annotation allows."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _atoms(get_args(annotation)[0])
    if origin in (Union, UnionType):
        return [atom for arg in get_args(annotation) for atom in _atoms(arg)]
    if origin is Literal:
        return list(get_args(annotation))
    if origin is list:
        return [list]
    return [annotation]


def _submodel(info: FieldInfo) -> type[BaseModel] | None:
    for atom in _atoms(info.annotation):
        if isinstance(atom, type) and issubclass(atom, BaseModel):
            return atom
    return None


def _decode(name: str, info: FieldInfo, values: list[str]) -> Any:
    atoms = _atoms(info.annotation)
    if list in atoms:
        return values
    if len(values) != 1:
        raise ValueError(f"property {name} must have a single value, got {values!r}")
    value = values[0]
    if name.endswith(".downgrade_revision") and value == "null":
        return None
    if any(get_origin(atom) is dict for atom in atoms):
        try:
            return json.loads(value)
        except ValueError as exc:
            raise ValueError(f"property {name} must be a JSON object") from exc
    if any(atom is True for atom in atoms):
        if value != "true":
            raise ValueError(f"property {name} must be 'true' (omit it for don't-care), got {value!r}")
        return True
    if int in atoms:
        if not _POSITIVE_INT_RE.match(value):
            raise ValueError(f"property {name} must be a positive integer, got {value!r}")
        return int(value)
    return value
