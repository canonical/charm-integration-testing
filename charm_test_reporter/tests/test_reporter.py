# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for charm reporting and the Test Observer transport boundary."""

import json
from dataclasses import replace
from io import BytesIO
from typing import Any
from urllib.error import HTTPError

import pytest

from charm_test_reporter import Context, Link, Reporter, ReportError
from charm_test_reporter.cli import main
from charm_test_reporter.reporter import HttpTransport


@pytest.fixture
def context() -> Context:
    return Context(
        charm="example-k8s",
        revision=123,
        channel="1/edge",
        architecture="amd64",
        test_plan="integration/example",
        juju="3/stable",
        base="ubuntu@24.04",
        topology="cmr/kubernetes/lxd",
    )


_DEFAULT = object()


class FakeTransport:
    def __init__(self, *, application: Any = _DEFAULT, fail_at: str = "", upload: Any = None) -> None:
        self.application = {"name": "solutions-qa", "api_key": "secret"} if application is _DEFAULT else application
        self.fail_at = fail_at
        self.upload = {"warnings": [], "truncated": 0} if upload is None else upload
        self.calls: list[tuple[str, str, Any, str]] = []

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        payload = json.loads(body) if body is not None and content_type == "application/json" else body
        self.calls.append((method, path, payload, content_type))
        if self.fail_at == path or self.fail_at == f"{method} {path}":
            raise RuntimeError("request failed")
        if path == "/v1/applications/me":
            return self.application
        if path.endswith("/start-test"):
            return {"id": 42}
        if path.endswith("/junit"):
            return self.upload
        if payload and payload.get("status") == "COMPLETED":
            return {"status": "PASSED"}
        return {}


def test_legacy_and_external_environment(context: Context) -> None:
    assert context.request(external=False)["environment"] == "juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd"
    external = replace(context, test_source="github", environment={"zone": "east", "job": "unit"})
    assert external.request(external=True)["environment"] == (
        "source:github juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd job:unit zone:east"
    )
    assert (
        replace(external, juju=None, base=None, topology=None, environment={}).request(external=True)["environment"]
        == "source:github"
    )
    assert replace(context, juju=None, base=None, topology=None).request(external=False)["environment"] == ""


@pytest.mark.parametrize("source", ["", "other source", "a:b", "a\nb", " source", "x=y"])
def test_reject_ambiguous_source(context: Context, source: str) -> None:
    with pytest.raises(ValueError):
        replace(context, test_source=source).request(external=True)


def test_source_and_environment_validation(context: Context) -> None:
    with pytest.raises(ValueError, match="required"):
        context.request(external=True)
    with pytest.raises(ValueError, match="not allowed"):
        replace(context, test_source="ci").request(external=False)
    for key in ("source", "juju", "ubuntu", "invalid key"):
        with pytest.raises(ValueError):
            replace(context, environment={key: "x"}).request(external=False)
    with pytest.raises(ValueError, match="200"):
        replace(context, environment={"key": "x" * 200}).request(external=False)
    with pytest.raises(ValueError):
        replace(context, base="ubuntu:24.04").request(external=False)


def test_report_lifecycle_preserves_payload(context: Context) -> None:
    transport = FakeTransport()
    xml = b'<testsuite><testcase name="a"/></testsuite>'
    metadata = {"caller:key": ["one", "two"], "other": ["x"]}
    execution_id = Reporter(transport).report(
        context, xml, metadata=metadata, links=(Link("CI", "https://ci.example/job/1"), Link("Logs", "https://logs/1"))
    )
    assert execution_id == 42
    assert [(method, path) for method, path, _, _ in transport.calls] == [
        ("GET", "/v1/applications/me"),
        ("PUT", "/v1/test-executions/start-test"),
        ("PATCH", "/v1/test-executions/42"),
        ("PATCH", "/v1/test-executions/42"),
        ("POST", "/v1/test-executions/42/junit"),
        ("POST", "/v1/test-executions/42/links"),
        ("PATCH", "/v1/test-executions/42"),
    ]
    start = transport.calls[1][2]
    assert "ci_link" not in start and "relevant_links" not in start
    assert start["version"] == "123" and start["branch"] == ""
    assert transport.calls[2][2] == {"ci_link": "https://ci.example/job/1"}
    assert transport.calls[3][2] == {"execution_metadata": metadata}
    assert transport.calls[4][2:] == (xml, "application/xml")
    assert transport.calls[5][2] == {"label": "Logs", "url": "https://logs/1"}
    assert transport.calls[6][2] == {"status": "COMPLETED"}


def test_external_application_and_version(context: Context) -> None:
    transport = FakeTransport(application={"name": "charm-team", "api_key": "secret"})
    Reporter(transport).report(replace(context, test_source="team", version="v1", channel="1/edge/pr-1"), b"<x/>")
    start = transport.calls[1][2]
    assert start["environment"].startswith("source:team ")
    assert (start["version"], start["branch"]) == ("v1", "pr-1")


@pytest.mark.parametrize("application", [None, False, {}, {"name": ""}, {"name": None}])
def test_missing_application_fails_closed(context: Context, application: Any) -> None:
    transport = FakeTransport(application=application)
    with pytest.raises(ReportError, match="authenticated application") as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.execution_id is None
    assert len(transport.calls) == 1
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    ("failure", "stage"),
    [
        ("PUT /v1/test-executions/start-test", "start"),
        ("PATCH /v1/test-executions/42", "CI link"),
        ("POST /v1/test-executions/42/junit", "JUnit upload"),
        ("POST /v1/test-executions/42/links", "link"),
    ],
)
def test_partial_failures_do_not_finish(context: Context, failure: str, stage: str) -> None:
    transport = FakeTransport(fail_at=failure)
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci/1"), Link("Logs", "https://logs/1")))
    assert error.value.stage == stage
    assert error.value.execution_id == (None if stage == "start" else 42)
    assert not any(isinstance(body, dict) and body.get("status") == "COMPLETED" for _, _, body, _ in transport.calls)


@pytest.mark.parametrize(
    "upload", [{"warnings": ["skipped property"], "truncated": 0}, {"warnings": [], "truncated": 1}, {}]
)
def test_junit_warnings_do_not_finish(context: Context, upload: Any) -> None:
    transport = FakeTransport(upload=upload)
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.execution_id == 42
    assert error.value.stage == "JUnit upload"
    assert transport.calls[-1][1].endswith("/junit")


def test_ci_collision_never_reuses_existing_execution(context: Context) -> None:
    transport = FakeTransport(fail_at="PATCH /v1/test-executions/42")
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci/already-used"),))
    assert error.value.execution_id == 42
    assert error.value.stage == "CI link"
    assert len(transport.calls) == 3
    assert "ci_link" not in transport.calls[1][2]


def test_metadata_failure_and_finish_failure(context: Context) -> None:
    metadata_failure = FakeTransport(fail_at="PATCH /v1/test-executions/42")
    with pytest.raises(ReportError) as error:
        Reporter(metadata_failure).report(context, b"<x/>", metadata={"key": ["value"]})
    assert error.value.stage == "metadata"
    assert error.value.execution_id == 42
    assert len(metadata_failure.calls) == 3

    finish_failure = FakeTransport(fail_at="PATCH /v1/test-executions/42")
    with pytest.raises(ReportError) as error:
        Reporter(finish_failure).report(context, b"<x/>")
    assert error.value.stage == "finish"
    assert error.value.execution_id == 42


def test_input_validation_before_mutation(context: Context) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        Reporter(transport).report(context, b"<x/>", metadata={"key": ["x" * 201]})
    with pytest.raises(ValueError):
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://one"), Link("CI", "https://two")))
    assert not transport.calls


def test_http_transport_sends_raw_body_and_redacts_errors() -> None:
    class Opener:
        def open(self, request: Any, timeout: float) -> BytesIO:
            assert request.headers["Authorization"] == "Bearer secret"
            assert request.headers["Content-type"] == "application/xml"
            assert request.data == b"<testsuite/>"
            assert timeout == 30
            return BytesIO(b'{"warnings":[],"truncated":0}')

    transport = HttpTransport("https://to.example", "secret")
    transport._opener = Opener()  # type: ignore[assignment]
    assert transport.request("POST", "/v1/test-executions/42/junit", b"<testsuite/>", "application/xml") == {
        "warnings": [],
        "truncated": 0,
    }

    class FailingOpener:
        def open(self, request: Any, timeout: float) -> BytesIO:
            raise HTTPError(request.full_url, 500, "secret", {}, None)

    transport._opener = FailingOpener()  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="HTTP 500") as error:
        transport.request("GET", "/v1/applications/me")
    assert "secret" not in str(error.value)


def test_cli_reports_execution(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, context: Context, capsys: Any) -> None:
    # pytest supplies the isolated path; the reporter reads JUnit without parsing it.
    xml = tmp_path / "junit.xml"
    xml.write_bytes(b"<testsuite/>")
    transport = FakeTransport()
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "secret")
    monkeypatch.setattr(Reporter, "connect", lambda *args, **kwargs: Reporter(transport))
    result = main(
        [
            "report",
            "--api-url",
            "https://to.example",
            "--charm",
            context.charm,
            "--revision",
            "123",
            "--channel",
            "1/edge",
            "--arch",
            "amd64",
            "--test-plan",
            "unit",
            "--junit",
            str(xml),
            "--metadata",
            "x=one",
            "--metadata",
            "x=two",
            "--link",
            "CI=https://ci/1",
        ]
    )
    assert result == 0
    assert capsys.readouterr().out == "42\n"
    assert transport.calls[3][2] == {"execution_metadata": {"x": ["one", "two"]}}
