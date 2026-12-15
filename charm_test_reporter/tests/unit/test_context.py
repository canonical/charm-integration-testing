# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Public Python and YAML context contract."""

from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, ValidationError

from charm_test_reporter import ReportContext


@pytest.fixture
def identity() -> dict[str, object]:
    return {
        "schema_version": 1,
        "charm": "postgresql-k8s",
        "revision": 495,
        "channel": "16/edge",
        "architecture": "amd64",
        "test_plan": "unit",
    }


@dataclass(frozen=True)
class RenderingParams:
    topology: str
    origin: str | None
    extra: dict[str, str]
    expected: str


@pytest.mark.parametrize(
    "params",
    [
        RenderingParams("cmr/kubernetes/lxd", None, {}, "juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd"),
        RenderingParams("k8s-to-lxd", None, {}, "juju:3/stable ubuntu:24.04 k8s-to-lxd"),
        RenderingParams(
            "cmr/kubernetes/lxd",
            "my-ci",
            {"zone": "east", "python": "3.12", "Job": "smoke"},
            "source:my-ci juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd Job:smoke python:3.12 zone:east",
        ),
    ],
)
def test_legacy_and_external_names(identity: dict[str, object], params: RenderingParams) -> None:
    # GIVEN caller-owned context, including metadata that must not affect grouping
    raw = identity | {
        "origin": params.origin,
        "juju": "3/stable",
        "base": "ubuntu@24.04",
        "environment": params.extra | {"topology": params.topology},
        "metadata": {"suite": ["unit", "smoke", "unit"], "diagnostics": []},
    }

    # WHEN loading through either supported boundary
    context = ReportContext.model_validate(raw)
    loaded = ReportContext.from_yaml(yaml.safe_dump(raw))
    reordered = ReportContext.model_validate(raw | {"environment": dict(reversed(list(context.environment.items())))})

    # THEN legacy bytes, metadata and channel projection are preserved
    assert isinstance(context, BaseModel)
    assert loaded == context
    assert context.environment_name == loaded.environment_name == reordered.environment_name == params.expected
    assert context.metadata == {"suite": ["unit", "smoke", "unit"], "diagnostics": []}
    assert (context.track, context.execution_stage, context.branch, context.effective_version) == (
        "16",
        "edge",
        "",
        "495",
    )


def test_defaults_and_explicit_nulls(identity: dict[str, object]) -> None:
    # GIVEN only required identity, or explicit optional nulls
    raw = identity | dict.fromkeys(("origin", "juju", "base", "version"))

    # WHEN validating Python and YAML
    context = ReportContext.model_validate(identity)
    loaded = ReportContext.from_yaml(yaml.safe_dump(raw))

    # THEN absence adds no suffixes, and map defaults are independent
    assert context == loaded
    assert context.environment_name == ""
    assert context.effective_version == "495"
    assert context.environment == {}
    assert context.metadata == {}
    context.environment["job"] = "unit"
    assert loaded.environment == {}


def test_verbatim_identity_and_metadata(identity: dict[str, object]) -> None:
    # GIVEN caller-owned plan and diagnostics, not a CIT RunSpec
    raw = identity | {
        "channel": "latest/candidate/pr-12",
        "version": "release 1",
        "test_plan": "Maintainer unit / smoke",
        "origin": "github/team",
        "metadata": {"caller:key": ["line one\nline two", "one", "one"]},
    }

    # WHEN constructing directly through the public Pydantic API
    context = ReportContext(
        schema_version=1,
        charm="postgresql-k8s",
        revision=495,
        channel="latest/candidate/pr-12",
        architecture="amd64",
        test_plan="Maintainer unit / smoke",
        version="release 1",
        origin="github/team",
        metadata={"caller:key": ["line one\nline two", "one", "one"]},
    )

    # THEN no trimming, deduplication or metadata-derived grouping occurs
    assert context == ReportContext.from_yaml(yaml.safe_dump(raw))
    assert context.model_dump() == raw | {"juju": None, "base": None, "environment": {}}
    assert context.environment_name == "source:github/team"
    assert (context.track, context.execution_stage, context.branch) == ("latest", "candidate", "pr-12")
    assert context.effective_version == "release 1"


@dataclass(frozen=True)
class InvalidParams:
    name: str
    changes: dict[str, object]


@pytest.mark.parametrize(
    "params",
    [
        InvalidParams("unsupported-version", {"schema_version": 2}),
        InvalidParams("string-schema", {"schema_version": "1"}),
        InvalidParams("boolean-schema", {"schema_version": True}),
        InvalidParams("float-schema", {"schema_version": 1.0}),
        InvalidParams("unknown-field", {"test_source": "ci"}),
        InvalidParams("untrusted-role", {"external": False}),
        InvalidParams("negative-revision", {"revision": -1}),
        InvalidParams("boolean-revision", {"revision": True}),
        InvalidParams("string-revision", {"revision": "495"}),
        InvalidParams("float-revision", {"revision": 495.0}),
        InvalidParams("oversize-default-version", {"revision": 10**200}),
        InvalidParams("nonstring-charm", {"charm": 123}),
        InvalidParams("empty-charm", {"charm": ""}),
        InvalidParams("invalid-charm-token", {"charm": "a:b"}),
        InvalidParams("oversize-charm", {"charm": "a" * 201}),
        InvalidParams("empty-plan", {"test_plan": ""}),
        InvalidParams("oversize-plan", {"test_plan": "x" * 201}),
        InvalidParams("empty-architecture", {"architecture": ""}),
        InvalidParams("invalid-architecture", {"architecture": "arm 64"}),
        InvalidParams("oversize-architecture", {"architecture": "a" * 101}),
        InvalidParams("empty-version", {"version": ""}),
        InvalidParams("null-string-version", {"version": "null"}),
        InvalidParams("numeric-version", {"version": 495}),
        InvalidParams("oversize-version", {"version": "v" * 201}),
        InvalidParams("channel-no-track", {"channel": "edge"}),
        InvalidParams("channel-empty-track", {"channel": "/edge"}),
        InvalidParams("channel-empty-risk", {"channel": "16/"}),
        InvalidParams("channel-empty-branch", {"channel": "16/edge/"}),
        InvalidParams("channel-extra-segment", {"channel": "16/edge/pr/12"}),
        InvalidParams("invalid-channel-token", {"channel": "16/edge/a:b"}),
        InvalidParams("oversize-track", {"channel": "t" * 201 + "/edge"}),
        InvalidParams("oversize-risk", {"channel": "16/" + "r" * 101}),
        InvalidParams("oversize-branch", {"channel": "16/edge/" + "b" * 201}),
        InvalidParams("empty-origin", {"origin": ""}),
        InvalidParams("origin-whitespace", {"origin": "my ci"}),
        InvalidParams("origin-colon", {"origin": "ci:job"}),
        InvalidParams("origin-unicode", {"origin": "café"}),
        InvalidParams("origin-nonalphanumeric-first", {"origin": "-ci"}),
        InvalidParams("empty-juju", {"juju": ""}),
        InvalidParams("juju-newline", {"juju": "3/stable\n"}),
        InvalidParams("base-separator", {"base": "ubuntu:24.04"}),
        InvalidParams("base-multiple-separators", {"base": "ubuntu@24.04@x"}),
        InvalidParams("base-empty-os", {"base": "@24.04"}),
        InvalidParams("base-empty-series", {"base": "ubuntu@"}),
        InvalidParams("base-invalid-os", {"base": "ub/untu@24.04"}),
        InvalidParams("base-invalid-series", {"base": "ubuntu@24 04"}),
        InvalidParams("base-source", {"base": "source@ci"}),
        InvalidParams("base-juju", {"base": "juju@3"}),
        InvalidParams("null-environment", {"environment": None}),
        InvalidParams("nonmap-environment", {"environment": []}),
        InvalidParams("environment-source", {"environment": {"source": "ci"}}),
        InvalidParams("environment-juju", {"environment": {"juju": "3"}}),
        InvalidParams("environment-base-os", {"base": "ubuntu@24.04", "environment": {"ubuntu": "22.04"}}),
        InvalidParams("environment-numeric-value", {"environment": {"python": 3.12}}),
        InvalidParams("environment-boolean-value", {"environment": {"debug": True}}),
        InvalidParams("environment-numeric-key", {"environment": {1: "x"}}),
        InvalidParams("environment-invalid-key", {"environment": {"a/b": "x"}}),
        InvalidParams("environment-empty-value", {"environment": {"job": ""}}),
        InvalidParams("environment-injected-token", {"environment": {"topology": "k8s source:ci"}}),
        InvalidParams("oversize-environment", {"environment": {"job": "x" * 197}}),
        InvalidParams("null-metadata", {"metadata": None}),
        InvalidParams("nonmap-metadata", {"metadata": []}),
        InvalidParams("empty-category", {"metadata": {"": ["x"]}}),
        InvalidParams("oversize-category", {"metadata": {"c" * 201: ["x"]}}),
        InvalidParams("metadata-nonlist", {"metadata": {"suite": "unit"}}),
        InvalidParams("metadata-nonstring", {"metadata": {"suite": [1]}}),
        InvalidParams("metadata-empty-value", {"metadata": {"suite": [""]}}),
        InvalidParams("metadata-oversize-value", {"metadata": {"suite": ["x" * 201]}}),
    ],
    ids=lambda params: params.name,
)
def test_invalid_python_and_yaml(identity: dict[str, object], params: InvalidParams) -> None:
    # GIVEN invalid caller input
    raw = identity | params.changes

    # WHEN parsing Python
    # THEN validation fails rather than coercing input
    with pytest.raises(ValidationError):
        ReportContext.model_validate(raw)

    with pytest.raises((ValidationError, yaml.YAMLError)):
        ReportContext.from_yaml(yaml.safe_dump(raw))


def test_python_metadata_requires_lists(identity: dict[str, object]) -> None:
    # GIVEN a Python tuple, which has no distinct YAML sequence representation
    raw = identity | {"metadata": {"suite": ("unit",)}}

    # WHEN validating Python input
    # THEN strict parsing rejects conversion to a list
    with pytest.raises(ValidationError):
        ReportContext.model_validate(raw)


@pytest.mark.parametrize("field", ["schema_version", "charm", "revision", "channel", "architecture", "test_plan"])
def test_required_fields(identity: dict[str, object], field: str) -> None:
    # GIVEN an omitted required field
    del identity[field]

    # WHEN parsing either representation
    # THEN neither boundary supplies hidden defaults
    with pytest.raises(ValidationError):
        ReportContext.model_validate(identity)
    with pytest.raises(ValidationError):
        ReportContext.from_yaml(yaml.safe_dump(identity))


def test_to_field_limits(identity: dict[str, object]) -> None:
    # GIVEN all bounded fields at their accepted limit and revision zero
    raw = identity | {
        "revision": 0,
        "charm": "c" * 200,
        "architecture": "a" * 100,
        "test_plan": "p" * 200,
        "channel": f"{'t' * 200}/{'r' * 100}/{'b' * 200}",
        "environment": {"job": "x" * 196},
        "metadata": {"c" * 200: ["v" * 200]},
    }

    # WHEN validating either representation
    context = ReportContext.model_validate(raw)

    # THEN limits are inclusive and no field is truncated
    assert context == ReportContext.from_yaml(yaml.safe_dump(raw))
    assert context.effective_version == "0"
    assert len(context.environment_name) == 200
    assert ReportContext.model_validate(raw | {"version": "v" * 200}).effective_version == "v" * 200


def test_complete_environment_limit(identity: dict[str, object]) -> None:
    # GIVEN individually valid tokens whose joined name is too long
    raw = identity | {"origin": "o" * 95, "juju": "j" * 95}

    # WHEN validating the complete name
    # THEN separators and prefixes count towards the TO limit
    with pytest.raises(ValidationError, match="environment name"):
        ReportContext.model_validate(raw)


@pytest.mark.parametrize(
    "document",
    [
        "",
        "null",
        "[]",
        "schema_version: [",
    ],
)
def test_malformed_yaml(document: str) -> None:
    # GIVEN malformed, ambiguous or non-context YAML
    # WHEN loading it
    # THEN parsing or validation fails explicitly
    with pytest.raises((ValidationError, yaml.YAMLError)):
        ReportContext.from_yaml(document)


def test_multiple_yaml_documents(identity: dict[str, object]) -> None:
    # GIVEN individually valid contexts in a document stream
    document = yaml.safe_dump(identity) + "---\n" + yaml.safe_dump(identity)

    # WHEN loading YAML
    # THEN the loader must not silently select one context
    with pytest.raises(yaml.composer.ComposerError):
        ReportContext.from_yaml(document)


def test_unsafe_yaml_tag() -> None:
    # GIVEN a tag that could instantiate a Python object with an unsafe loader
    # WHEN loading YAML
    # THEN the tag itself is rejected, before schema validation
    with pytest.raises(yaml.constructor.ConstructorError):
        ReportContext.from_yaml("!!python/object:builtins.object {}")


@pytest.mark.parametrize(
    "suffix",
    [
        "schema_version: 1\n",
        "environment:\n  job: unit\n  job: smoke\n",
        "metadata:\n  suite: [unit]\n  suite: [smoke]\n",
        "environment:\n  <<: {job: unit}\n  job: smoke\n",
    ],
)
def test_duplicate_yaml_keys(identity: dict[str, object], suffix: str) -> None:
    # GIVEN an otherwise valid document with conflicting keys
    document = yaml.safe_dump(identity) + suffix

    # WHEN loading YAML
    # THEN a constructor error prevents last-value-wins grouping changes
    with pytest.raises(yaml.constructor.ConstructorError, match="unique strings"):
        ReportContext.from_yaml(document)


def test_multiline_yaml(identity: dict[str, object]) -> None:
    # GIVEN standard YAML block scalars, without custom string parsing
    document = yaml.safe_dump(identity) + "metadata:\n  notes:\n    - |\n      first\n      second\n"

    # WHEN loading metadata and environment values
    context = ReportContext.from_yaml(document)

    # THEN metadata preserves newlines, but grouping tokens reject them
    assert context.metadata == {"notes": ["first\nsecond\n"]}
    with pytest.raises(ValidationError):
        ReportContext.from_yaml(yaml.safe_dump(identity) + "origin: |\n  ci\n")


@pytest.mark.parametrize("suffix", ["version: 495\n", "origin: on\n", "environment:\n  python: 3.12\n"])
def test_yaml_scalar_types(identity: dict[str, object], suffix: str) -> None:
    # GIVEN unquoted YAML 1.1 scalars that do not represent strings
    document = yaml.safe_dump(identity) + suffix

    # WHEN loading YAML
    # THEN scalar resolution does not bypass the strict model
    with pytest.raises(ValidationError):
        ReportContext.from_yaml(document)
    assert ReportContext.from_yaml(yaml.safe_dump(identity) + "origin: 'on'\n").origin == "on"


def test_reference_example() -> None:
    # GIVEN the actual reference example, not a second hand-maintained copy
    reference = Path(__file__).resolve().parents[3] / "docs/reference/report-context.rst"
    example = reference.read_text().split(".. code-block:: yaml\n\n", 1)[1].split("\nFields\n", 1)[0]

    # WHEN loading the documented context
    context = ReportContext.from_yaml(example)

    # THEN the published external and SQA names match exactly
    assert context.environment_name == "source:my-ci juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd python:3.12"
    raw = context.model_dump() | {"origin": None, "environment": {"topology": "cmr/kubernetes/lxd"}}
    assert ReportContext.model_validate(raw).environment_name == "juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd"
