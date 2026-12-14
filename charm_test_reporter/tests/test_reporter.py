# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for charm reporting and the Test Observer transport boundary."""

import json
from dataclasses import replace
from io import BytesIO
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from charm_test_reporter import ExecutionContext, Link, Reporter, ReportError
from charm_test_reporter.cli import main
from charm_test_reporter.reporter import HttpTransport


@pytest.fixture
def context() -> ExecutionContext:
    return ExecutionContext(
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
    """Model the TO identity and replay behavior used by the reporter."""

    def __init__(
        self,
        *,
        application: Any = _DEFAULT,
        existing: dict[str, Any] | None = None,
        fail_at: str = "",
        upload: Any = None,
    ) -> None:
        self.application = {"name": "solutions-qa", "api_key": "secret"} if application is _DEFAULT else application
        self.body = existing
        self.fail_at = fail_at
        self.upload = {"warnings": [], "truncated": 0} if upload is None else upload
        self.calls: list[tuple[str, str, Any, str]] = []
        self.links: list[dict[str, str]] = []
        self.search_rows_before = 0
        self.force_search_row = False
        self.fail_after_link = False
        self.artefact_stage: str | None = None

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        payload = json.loads(body) if body is not None and content_type == "application/json" else body
        self.calls.append((method, path, payload, content_type))
        if self.fail_at == path or self.fail_at == f"{method} {path}":
            raise RuntimeError("request failed")
        if path == "/v1/applications/me":
            return self.application
        if path.endswith("/start-test"):
            if self.body is None:
                self.body = payload
            return {"id": 42}
        assert self.body is not None
        if path == "/v1/test-executions/42" and method == "GET":
            return {
                "id": 42,
                "environment": {"name": self.body["environment"], "architecture": self.body["arch"]},
                "test_plan": self.body["test_plan"],
                "ci_link": self.body.get("ci_link"),
                "relevant_links": list(self.links),
            }
        if path.startswith("/v1/test-executions?"):
            query = parse_qs(urlsplit(path).query, keep_blank_values=True)
            actual = {
                "families": self.body["family"],
                "artefacts": self.body["name"],
                "artefact_versions": self.body["version"],
                "artefact_tracks": self.body["track"],
                "environments": self.body["environment"],
                "test_plans": self.body["test_plan"],
            }
            matches = all(query[key] == [value] for key, value in actual.items())
            item = {
                "id": 42,
                "artefact": {
                    "family": self.body["family"],
                    "name": self.body["name"],
                    "version": self.body["version"],
                    "track": self.body["track"],
                    "stage": self.artefact_stage or self.body["execution_stage"],
                    "branch": self.body["branch"],
                },
                "artefact_build": {"revision": self.body["revision"], "architecture": self.body["arch"]},
                "environment": {"name": self.body["environment"], "architecture": self.body["arch"]},
                "test_plan": self.body["test_plan"],
            }
            rows = [{"id": number + 100} for number in range(self.search_rows_before)]
            if matches or self.force_search_row:
                rows.append(item)
            offset, limit = int(query["offset"][0]), int(query["limit"][0])
            return {"count": len(rows), "test_executions": rows[offset : offset + limit]}
        if path.endswith("/junit"):
            return self.upload
        if path.endswith("/links"):
            self.links.append(payload)
            if self.fail_after_link:
                raise RuntimeError("response lost after link creation")
        if isinstance(payload, dict) and payload.get("status") == "COMPLETED":
            return {"status": "PASSED"}
        return {}


def test_legacy_and_external_environment(context: ExecutionContext) -> None:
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
def test_reject_ambiguous_source(context: ExecutionContext, source: str) -> None:
    with pytest.raises(ValueError):
        replace(context, test_source=source).request(external=True)


def test_source_and_environment_validation(context: ExecutionContext) -> None:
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


def test_report_lifecycle_preserves_context_metadata(context: ExecutionContext) -> None:
    transport = FakeTransport()
    xml = b'<testsuite><testcase name="a"/></testsuite>'
    metadata = {"caller:key": ["one", "two", "one"], "other": ["x"]}
    result = Reporter(transport).report(
        replace(context, metadata=metadata),
        xml,
        links=(Link("CI", "https://ci.example/job/1"), Link("Logs", "https://logs/1")),
    )
    assert result.execution_id == 42
    assert [(method, path.split("?")[0]) for method, path, _, _ in transport.calls] == [
        ("GET", "/v1/applications/me"),
        ("PUT", "/v1/test-executions/start-test"),
        ("GET", "/v1/test-executions/42"),
        ("GET", "/v1/test-executions"),
        ("PATCH", "/v1/test-executions/42"),
        ("POST", "/v1/test-executions/42/junit"),
        ("POST", "/v1/test-executions/42/links"),
        ("PATCH", "/v1/test-executions/42"),
    ]
    start = transport.calls[1][2]
    assert start["ci_link"] == "https://ci.example/job/1" and "relevant_links" not in start
    assert start["version"] == "123" and start["branch"] == ""
    assert transport.calls[4][2] == {"execution_metadata": metadata}
    assert transport.calls[5][2:] == (xml, "application/xml")
    assert transport.calls[6][2] == {"label": "Logs", "url": "https://logs/1"}
    assert transport.calls[7][2] == {"status": "COMPLETED"}


def test_external_application_and_version(context: ExecutionContext) -> None:
    transport = FakeTransport(application={"name": "charm-team", "api_key": "secret"})
    Reporter(transport).report(replace(context, test_source="team", version="v1", channel="1/edge/pr-1"), b"<x/>")
    start = transport.calls[1][2]
    assert start["environment"].startswith("source:team ")
    assert (start["version"], start["branch"]) == ("v1", "pr-1")


@pytest.mark.parametrize("application", [None, False, {}, {"name": ""}, {"name": None}])
def test_missing_application_fails_closed(context: ExecutionContext, application: Any) -> None:
    transport = FakeTransport(application=application)
    with pytest.raises(ReportError, match="authenticated application") as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.execution_id is None
    assert len(transport.calls) == 1
    assert "secret" not in str(error.value)


def test_same_ci_context_reuses_execution_and_searches_all_pages(context: ExecutionContext) -> None:
    existing = context.request(external=False) | {"ci_link": "https://ci/1"}
    transport = FakeTransport(existing=existing)
    transport.search_rows_before = 52
    result = Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci/1"),))
    assert result.execution_id == 42
    assert transport.calls[1][2]["ci_link"] == "https://ci/1"
    assert len([c for c in transport.calls if c[1].startswith("/v1/test-executions?")]) == 2
    assert transport.calls[-1][2] == {"status": "COMPLETED"}


@pytest.mark.parametrize("operation", ["create", "reuse", "resume"])
def test_shared_artefact_stage_does_not_identify_execution_risk(context: ExecutionContext, operation: str) -> None:
    stable_context = replace(context, channel="1/stable")
    existing = stable_context.request(external=False) | {"ci_link": "https://ci/1"}
    transport = FakeTransport(existing=existing if operation != "create" else None)
    transport.artefact_stage = "edge"
    result = Reporter(transport).report(
        stable_context,
        b"<x/>",
        links=(Link("CI", "https://ci/1"),),
        execution_id=42 if operation == "resume" else None,
    )
    assert result.execution_id == 42
    if operation != "resume":
        assert transport.calls[1][2]["execution_stage"] == "stable"
    assert transport.calls[-1][2] == {"status": "COMPLETED"}


def test_resume_requires_exact_stored_ci_link(context: ExecutionContext) -> None:
    existing = context.request(external=False) | {"ci_link": "https://ci/"}
    transport = FakeTransport(existing=existing)
    with pytest.raises(ReportError, match="CI link does not match"):
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci"),), execution_id=42)
    assert all(method != "PATCH" and not path.endswith("/junit") for method, path, _, _ in transport.calls)


@pytest.mark.parametrize("ci_link", ["https://CI.example", "https://ci.example/a/../b", "https://ci.example/café"])
def test_report_accepts_verbatim_stored_ci_link(context: ExecutionContext, ci_link: str) -> None:
    transport = FakeTransport()
    result = Reporter(transport).report(context, b"<x/>", links=(Link("CI", ci_link),))
    assert result.execution_id == 42
    assert transport.body is not None and transport.body["ci_link"] == ci_link


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "different-charm"),
        ("version", "different-version"),
        ("track", "different-track"),
        ("branch", "different-branch"),
        ("revision", 999),
        ("arch", "arm64"),
        ("environment", "different"),
        ("test_plan", "different"),
    ],
)
def test_ci_collision_never_writes_to_other_context(context: ExecutionContext, field: str, value: Any) -> None:
    existing = context.request(external=False) | {"ci_link": "https://ci/1", field: value}
    transport = FakeTransport(existing=existing)
    transport.force_search_row = True
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(
            replace(context, metadata={"x": ["y"]}), b"<x/>", links=(Link("CI", "https://ci/1"),)
        )
    assert error.value.stage == "verify execution"
    assert error.value.execution_id == 42
    assert all(method != "PATCH" and not path.endswith(("/junit", "/links")) for method, path, _, _ in transport.calls)


@pytest.mark.parametrize(
    ("failure", "stage"),
    [
        ("PUT /v1/test-executions/start-test", "start"),
        ("GET /v1/test-executions/42", "verify execution"),
        ("PATCH /v1/test-executions/42", "metadata"),
        ("POST /v1/test-executions/42/junit", "JUnit upload"),
        ("POST /v1/test-executions/42/links", "link"),
    ],
)
def test_partial_failures_do_not_finish(context: ExecutionContext, failure: str, stage: str) -> None:
    transport = FakeTransport(fail_at=failure)
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(
            replace(context, metadata={"x": ["y"]}),
            b"<x/>",
            links=(Link("CI", "https://ci/1"), Link("Logs", "https://logs/1")),
        )
    assert error.value.stage == stage
    assert error.value.execution_id == (None if stage == "start" else 42)
    assert not any(isinstance(body, dict) and body.get("status") == "COMPLETED" for _, _, body, _ in transport.calls)


def test_resume_by_id_checks_context_and_skips_existing_links(context: ExecutionContext) -> None:
    transport = FakeTransport(fail_at="POST /v1/test-executions/42/junit")
    reporter = Reporter(transport)
    links = (Link("CI", "https://ci/1"), Link("Logs", "https://logs/1"))
    with pytest.raises(ReportError) as error:
        reporter.report(context, b"<x/>", links=links)
    assert error.value.execution_id == 42
    transport.fail_at = ""
    transport.links = [{"label": "Logs", "url": "https://logs/1"}]
    result = reporter.report(context, b"<x/>", links=links, execution_id=error.value.execution_id)
    assert result.execution_id == 42
    assert sum(path.endswith("/start-test") for _, path, _, _ in transport.calls) == 1
    assert not any(path.endswith("/links") for _, path, _, _ in transport.calls)
    assert transport.calls[-1][2] == {"status": "COMPLETED"}


def test_resume_after_ambiguous_link_write(context: ExecutionContext) -> None:
    transport = FakeTransport()
    transport.fail_after_link = True
    reporter = Reporter(transport)
    links = (Link("CI", "https://ci/1"), Link("Logs", "https://logs/1"))
    with pytest.raises(ReportError) as error:
        reporter.report(context, b"<x/>", links=links)
    assert error.value.stage == "link"
    assert transport.links == [{"label": "Logs", "url": "https://logs/1"}]
    transport.fail_after_link = False
    reporter.report(context, b"<x/>", links=links, execution_id=error.value.execution_id)
    assert len(transport.links) == 1
    assert sum(path.endswith("/links") for _, path, _, _ in transport.calls) == 1


def test_changed_search_pages_fail_closed(context: ExecutionContext) -> None:
    class ShiftingSearch(FakeTransport):
        def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
            response = super().request(method, path, body, content_type)
            if path.startswith("/v1/test-executions?") and "offset=50" in path:
                return {"count": 0, "test_executions": []}
            return response

    transport = ShiftingSearch(existing=context.request(external=False) | {"ci_link": "https://ci/1"})
    transport.search_rows_before = 52
    with pytest.raises(ReportError, match="search results may have changed") as error:
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci/1"),))
    assert error.value.execution_id == 42
    assert not any(method == "PATCH" or path.endswith("/junit") for method, path, _, _ in transport.calls)


def test_junit_warnings_are_returned_and_execution_finishes(context: ExecutionContext) -> None:
    transport = FakeTransport(upload={"warnings": ["skipped property"], "truncated": 2})
    result = Reporter(transport).report(context, b"<x/>")
    assert result.warnings == ("skipped property",)
    assert result.truncated == 2
    assert transport.calls[-1][2] == {"status": "COMPLETED"}


def test_warnings_survive_later_write_failure(context: ExecutionContext) -> None:
    transport = FakeTransport(upload={"warnings": ["skipped property"], "truncated": 1})
    transport.fail_at = "POST /v1/test-executions/42/links"
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>", links=(Link("Logs", "https://logs/1"),))
    assert error.value.warnings == ("skipped property",)
    assert error.value.truncated == 1


def test_finish_failure_reports_execution_id(context: ExecutionContext) -> None:
    transport = FakeTransport(fail_at="PATCH /v1/test-executions/42")
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.stage == "finish"
    assert error.value.execution_id == 42


def test_invalid_junit_response_does_not_finish(context: ExecutionContext) -> None:
    transport = FakeTransport(upload={})
    with pytest.raises(ReportError, match="invalid JUnit upload response") as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.execution_id == 42
    assert transport.calls[-1][1].endswith("/junit")


def test_input_validation_before_mutation(context: ExecutionContext) -> None:
    transport = FakeTransport()
    with pytest.raises(ReportError, match="metadata value"):
        Reporter(transport).report(replace(context, metadata={"key": ["x" * 201]}), b"<x/>")
    with pytest.raises(ValueError):
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://one"), Link("CI", "https://two")))
    assert [call[1] for call in transport.calls] == ["/v1/applications/me"]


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


@pytest.mark.parametrize(
    "api_url",
    ["https://to.example/api?x=1", "https://to.example/api#fragment", "https://to.example?", "https://to.example#"],
)
def test_api_url_rejects_query_or_fragment(api_url: str) -> None:
    with pytest.raises(ValueError, match="query or fragment"):
        HttpTransport(api_url, "secret")


def test_link_urls_allow_query_and_fragment(context: ExecutionContext) -> None:
    transport = FakeTransport()
    Reporter(transport).report(context, b"<x/>", links=(Link("Logs", "https://logs.example/run?x=1#results"),))
    assert transport.links == [{"label": "Logs", "url": "https://logs.example/run?x=1#results"}]


def test_cli_resume_displays_warnings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, context: ExecutionContext, capsys: Any
) -> None:
    xml = tmp_path / "junit.xml"
    xml.write_bytes(b"<testsuite/>")
    existing = replace(context, juju=None, base=None, topology=None, test_plan="unit").request(external=False)
    transport = FakeTransport(existing=existing, upload={"warnings": ["some warning"], "truncated": 1})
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
            "--execution-id",
            "42",
        ]
    )
    output = capsys.readouterr()
    assert result == 0
    assert output.out == "42\n"
    assert "some warning" in output.err and "truncated 1" in output.err
    assert next(body for method, _, body, _ in transport.calls if method == "PATCH") == {
        "execution_metadata": {"x": ["one", "two"]}
    }
    assert not any(path.endswith("/start-test") for _, path, _, _ in transport.calls)
