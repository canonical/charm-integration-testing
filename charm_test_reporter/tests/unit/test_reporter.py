# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for charm reporting and the Test Observer transport boundary."""

import json
import logging
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from urllib3.connection import HTTPConnection
from urllib3.exceptions import NewConnectionError
from urllib3.util.retry import Retry

from charm_test_reporter import Link, ReportContext, Reporter, ReportError, build_default_retries
from charm_test_reporter import TestObserverClient as ObserverClient
from charm_test_reporter import TestObserverQueryError as ObserverQueryError
from charm_test_reporter.cli import main
from charm_test_reporter.reporter import HttpTransport


@pytest.fixture
def context() -> ReportContext:
    return ReportContext(
        schema_version=1,
        charm="example-k8s",
        revision=123,
        channel="1/edge",
        architecture="amd64",
        test_plan="integration/example",
        juju="3/stable",
        base="ubuntu@24.04",
        environment={"topology": "cmr/kubernetes/lxd"},
    )


def replace(context: ReportContext, **updates: Any) -> ReportContext:
    return ReportContext.model_validate(context.model_dump() | updates)


def request(context: ReportContext) -> dict[str, Any]:
    return {
        "family": "charm",
        "name": context.charm,
        "version": context.effective_version,
        "revision": context.revision,
        "track": context.track,
        "execution_stage": context.execution_stage,
        "branch": context.branch,
        "arch": context.architecture,
        "environment": context.environment_name,
        "test_plan": context.test_plan,
        "initial_status": "IN_PROGRESS",
    }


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
        payload: Any = json.loads(body) if body is not None and content_type == "application/json" else body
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


@pytest.mark.parametrize(
    ("application", "origin", "message"),
    [("solutions-qa", "external", "not allowed"), ("charm-team", None, "required")],
)
def test_origin_policy_is_based_on_authenticated_application(
    context: ReportContext, application: str, origin: str | None, message: str
) -> None:
    transport = FakeTransport(application={"name": application})
    with pytest.raises(ReportError, match=message):
        Reporter(transport).report(replace(context, origin=origin), b"<x/>")
    assert [call[1] for call in transport.calls] == ["/v1/applications/me"]


def test_report_lifecycle_preserves_context_metadata(context: ReportContext) -> None:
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


def test_external_application_and_version(context: ReportContext) -> None:
    transport = FakeTransport(application={"name": "charm-team", "api_key": "secret"})
    Reporter(transport).report(replace(context, origin="team", version="v1", channel="1/edge/pr-1"), b"<x/>")
    start = transport.calls[1][2]
    assert start["environment"].startswith("source:team ")
    assert (start["version"], start["branch"]) == ("v1", "pr-1")


@pytest.mark.parametrize("application", [None, False, {}, {"name": ""}, {"name": None}])
def test_missing_application_fails_closed(context: ReportContext, application: Any) -> None:
    transport = FakeTransport(application=application)
    with pytest.raises(ReportError, match="authenticated application") as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.execution_id is None
    assert len(transport.calls) == 1
    assert "secret" not in str(error.value)


def test_same_ci_context_reuses_execution_and_searches_all_pages(context: ReportContext) -> None:
    existing = request(context) | {"ci_link": "https://ci/1"}
    transport = FakeTransport(existing=existing)
    transport.search_rows_before = 52
    result = Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci/1"),))
    assert result.execution_id == 42
    assert transport.calls[1][2]["ci_link"] == "https://ci/1"
    assert len([c for c in transport.calls if c[1].startswith("/v1/test-executions?")]) == 2
    assert transport.calls[-1][2] == {"status": "COMPLETED"}


@pytest.mark.parametrize("operation", ["create", "reuse", "resume"])
def test_shared_artefact_stage_does_not_identify_execution_risk(context: ReportContext, operation: str) -> None:
    stable_context = replace(context, channel="1/stable")
    existing = request(stable_context) | {"ci_link": "https://ci/1"}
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


def test_resume_requires_exact_stored_ci_link(context: ReportContext) -> None:
    existing = request(context) | {"ci_link": "https://ci/"}
    transport = FakeTransport(existing=existing)
    with pytest.raises(ReportError, match="CI link does not match"):
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci"),), execution_id=42)
    assert all(method != "PATCH" and not path.endswith("/junit") for method, path, _, _ in transport.calls)


def test_resume_without_ci_link_rejects_execution_with_link(context: ReportContext) -> None:
    transport = FakeTransport(existing=request(context) | {"ci_link": "https://ci/1"})
    with pytest.raises(ReportError, match="CI link does not match"):
        Reporter(transport).report(context, b"<x/>", execution_id=42)
    assert all(method != "PATCH" and not path.endswith("/junit") for method, path, _, _ in transport.calls)


@pytest.mark.parametrize("ci_link", ["https://CI.example", "https://ci.example/a/../b", "https://ci.example/café"])
def test_report_accepts_verbatim_stored_ci_link(context: ReportContext, ci_link: str) -> None:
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
def test_ci_collision_never_writes_to_other_context(context: ReportContext, field: str, value: Any) -> None:
    existing = request(context) | {"ci_link": "https://ci/1", field: value}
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
def test_partial_failures_do_not_finish(context: ReportContext, failure: str, stage: str) -> None:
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


def test_resume_by_id_checks_context_and_skips_existing_links(context: ReportContext) -> None:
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


def test_resume_after_ambiguous_link_write(context: ReportContext) -> None:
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


def test_changed_search_pages_fail_closed(context: ReportContext) -> None:
    class ShiftingSearch(FakeTransport):
        def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
            response = super().request(method, path, body, content_type)
            if path.startswith("/v1/test-executions?") and "offset=50" in path:
                return {"count": 0, "test_executions": []}
            return response

    transport = ShiftingSearch(existing=request(context) | {"ci_link": "https://ci/1"})
    transport.search_rows_before = 52
    with pytest.raises(ReportError, match="search results may have changed") as error:
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://ci/1"),))
    assert error.value.execution_id == 42
    assert not any(method == "PATCH" or path.endswith("/junit") for method, path, _, _ in transport.calls)


def test_junit_warnings_are_returned_and_execution_finishes(context: ReportContext) -> None:
    transport = FakeTransport(upload={"warnings": ["skipped property"], "truncated": 2})
    result = Reporter(transport).report(context, b"<x/>")
    assert result.warnings == ("skipped property",)
    assert result.truncated == 2
    assert transport.calls[-1][2] == {"status": "COMPLETED"}


def test_warnings_survive_later_write_failure(context: ReportContext) -> None:
    transport = FakeTransport(upload={"warnings": ["skipped property"], "truncated": 1})
    transport.fail_at = "POST /v1/test-executions/42/links"
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>", links=(Link("Logs", "https://logs/1"),))
    assert error.value.warnings == ("skipped property",)
    assert error.value.truncated == 1


def test_finish_failure_reports_execution_id(context: ReportContext) -> None:
    transport = FakeTransport(fail_at="PATCH /v1/test-executions/42")
    with pytest.raises(ReportError) as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.stage == "finish"
    assert error.value.execution_id == 42


def test_invalid_junit_response_does_not_finish(context: ReportContext) -> None:
    transport = FakeTransport(upload={})
    with pytest.raises(ReportError, match="invalid JUnit upload response") as error:
        Reporter(transport).report(context, b"<x/>")
    assert error.value.execution_id == 42
    assert transport.calls[-1][1].endswith("/junit")


def test_input_validation_before_mutation(context: ReportContext) -> None:
    transport = FakeTransport()
    with pytest.raises(ValueError):
        Reporter(transport).report(replace(context, metadata={"key": ["x" * 201]}), b"<x/>")
    with pytest.raises(ValueError):
        Reporter(transport).report(context, b"<x/>", links=(Link("CI", "https://one"), Link("CI", "https://two")))
    assert transport.calls == []


def test_mutated_context_is_revalidated_before_network_access(context: ReportContext) -> None:
    context.environment["source"] = "untrusted"
    transport = FakeTransport()
    with pytest.raises(ValueError):
        Reporter(transport).report(context, b"<x/>")
    assert transport.calls == []


class LocalObserver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bytes, str, str]] = []
        self.responses: dict[tuple[str, str], list[tuple[int, Any]]] = {}
        self.transport: FakeTransport | None = None


@pytest.fixture
def observer() -> Any:
    state = LocalObserver()

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            content_type = self.headers.get("Content-Type", "")
            state.calls.append((self.command, self.path, body, content_type, self.headers.get("Authorization", "")))
            key = (self.command, self.path.split("?")[0])
            if key in state.responses:
                status, payload = state.responses[key].pop(0)
            elif state.transport is not None:
                status, payload = 200, state.transport.request(self.command, self.path, body or None, content_type)
            else:
                status, payload = 404, {}
            if status == 0:
                self.connection.shutdown(2)
                self.connection.close()
                return
            data = b"" if status == 204 else payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/redirect-target")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = handle_request
        do_PUT = handle_request
        do_POST = handle_request
        do_PATCH = handle_request
        do_DELETE = handle_request

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_real_get_retries_and_write_is_not_replayed(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/read")] = [(503, {}), (200, {"ok": True})]
    state.responses[("POST", "/write")] = [(0, None), (200, {})]
    with HttpTransport(url, "secret", retries=Retry(total=2, backoff_factor=0, status_forcelist=[503])) as client:
        assert client.request("GET", "/read") == {"ok": True}
        with pytest.raises(ObserverQueryError):
            client.request("POST", "/write", b"<testsuite/>", "application/xml")
    assert [call[0:2] for call in state.calls] == [("GET", "/read"), ("GET", "/read"), ("POST", "/write")]
    assert state.calls[-1][2:] == (b"<testsuite/>", "application/xml", "Bearer secret")


def test_default_retry_policy_exhausts_transient_gets(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/read")] = [(503, {})] * 4
    with HttpTransport(url, "secret", retries=build_default_retries().new(backoff_factor=0)) as client:
        with pytest.raises(ObserverQueryError, match="HTTP 503"):
            client.request("GET", "/read")
    assert len(state.calls) == 4


@pytest.mark.parametrize("method", ["PUT", "POST", "PATCH", "DELETE"])
def test_write_server_error_is_not_retried(observer: Any, method: str) -> None:
    state, url = observer
    state.responses[(method, "/write")] = [(503, {}), (200, {})]
    with HttpTransport(url, "secret", retries=Retry(total=2, status_forcelist=[503])) as client:
        with pytest.raises(ObserverQueryError, match="HTTP 503"):
            client.request(method, "/write")
    assert len(state.calls) == 1


@pytest.mark.parametrize("method,attempts", [("GET", 3), ("PUT", 1), ("POST", 1), ("PATCH", 1), ("DELETE", 1)])
def test_connect_failures_only_retry_reads(monkeypatch: pytest.MonkeyPatch, method: str, attempts: int) -> None:
    calls = 0

    def fail_connect(connection: HTTPConnection) -> None:
        nonlocal calls
        calls += 1
        raise NewConnectionError(connection, "connection refused")

    monkeypatch.setattr(HTTPConnection, "connect", fail_connect)
    with HttpTransport("http://127.0.0.1:1234", "secret", retries=Retry(total=2, backoff_factor=0)) as client:
        with pytest.raises(ObserverQueryError) as error:
            client.request(method, "/path")
    assert calls == attempts
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_redirect_is_rejected_without_leaking_credentials(observer: Any, method: str) -> None:
    state, url = observer
    state.responses[(method, "/redirect")] = [(302, {})]
    with HttpTransport(url, "secret") as client:
        with pytest.raises(ObserverQueryError, match="HTTP 302") as error:
            client.request(method, "/redirect")
    assert "secret" not in str(error.value)
    assert len(state.calls) == 1


def test_http_error_does_not_expose_response_content(observer: Any) -> None:
    state, url = observer
    state.responses[("POST", "/write")] = [(400, {"detail": "secret"})]
    with HttpTransport(url, "secret") as client:
        with pytest.raises(ObserverQueryError, match="HTTP 400") as error:
            client.request("POST", "/write")
    assert "secret" not in str(error.value)


def test_http_junit_error_exposes_safe_parser_detail_without_retry(observer: Any) -> None:
    state, url = observer
    state.responses[("POST", "/junit")] = [
        (422, {"detail": "Invalid XML: mismatched tag: line 1, column 22"}),
        (200, {}),
    ]
    with HttpTransport(url, "secret", retries=Retry(total=2, status_forcelist=[422])) as client:
        with pytest.raises(ObserverQueryError, match="Invalid XML: mismatched tag: line 1, column 22"):
            client.request("POST", "/junit", b"<testsuite>", "application/xml")
    assert len(state.calls) == 1


def test_report_error_preserves_safe_http_detail_and_execution_id(observer: Any, context: ReportContext) -> None:
    state, url = observer
    state.transport = FakeTransport()
    state.responses[("POST", "/v1/test-executions/42/junit")] = [
        (422, {"detail": "Invalid XML: mismatched tag: line 1, column 22; Bearer private-token"})
    ]
    with Reporter.connect(url, "private-token") as reporter:
        with pytest.raises(ReportError) as error:
            reporter.report(context, b"<testsuite>")
    assert error.value.stage == "JUnit upload"
    assert error.value.execution_id == 42
    assert "Invalid XML: mismatched tag: line 1, column 22" in str(error.value)
    assert "private-token" not in "".join(traceback.format_exception(error.value))
    assert state.calls[-1][1] == "/v1/test-executions/42/junit"


@pytest.mark.parametrize(
    "detail",
    [
        "Invalid XML: secret",
        "Invalid XML: SECRET",
        "Invalid XML: https://user:password@host/path?key=private",
        "Invalid XML: //<user:password>@host/path",
        "Invalid XML: user:password@host/path",
        "Invalid XML: Bearer other-secret",
        "Invalid XML: token=other-secret",
        "Invalid XML: https%3A%2F%2Fuser%3Apassword%40host",
        r"Invalid XML: \u0073ecret",
        "Invalid XML: se\x00cret",
    ],
)
def test_http_error_redacts_sensitive_values_in_traceback(observer: Any, detail: str) -> None:
    state, url = observer
    state.responses[("POST", "/junit")] = [(422, {"detail": detail})]
    with HttpTransport(url, "secret") as client:
        with pytest.raises(ObserverQueryError, match="HTTP 422") as error:
            client.request("POST", "/junit", b"<x/>", "application/xml")
    rendered = "".join(traceback.format_exception(error.value)).lower()
    assert "secret" not in rendered
    assert "password" not in rendered
    assert "private" not in rendered
    assert "user:password" not in rendered


@pytest.mark.parametrize("body", [b"not json", b'{"detail":', b'{"detail": 5}', b'{"detail": "' + b"a" * 9000 + b'"}'])
def test_http_error_ignores_invalid_or_oversized_body(observer: Any, body: bytes) -> None:
    state, url = observer
    state.responses[("POST", "/junit")] = [(422, body)]
    with HttpTransport(url, "secret") as client:
        with pytest.raises(ObserverQueryError) as error:
            client.request("POST", "/junit")
    assert str(error.value) == "Test Observer returned HTTP 422 for POST"


def test_http_error_limits_safe_detail_and_handles_validation_list(observer: Any) -> None:
    state, url = observer
    state.responses[("POST", "/junit")] = [
        (422, {"detail": [{"msg": "invalid value " + "x" * 600, "input": "secret"}]})
    ]
    with HttpTransport(url, "secret") as client:
        with pytest.raises(ObserverQueryError) as error:
            client.request("POST", "/junit")
    assert "invalid value" in str(error.value)
    assert str(error.value).endswith("...")
    assert len(str(error.value)) < 600
    assert "secret" not in str(error.value)


def test_unexpected_json_type_does_not_expose_endpoint(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/read")] = [(200, "unexpected")]
    with HttpTransport(url, "secret") as client:
        with pytest.raises(ObserverQueryError) as error:
            client._get_json("/read?token=secret")
    assert "secret" not in str(error.value)


def test_no_content_response_returns_none(observer: Any) -> None:
    state, url = observer
    state.responses[("DELETE", "/resource")] = [(204, None)]
    with ObserverClient(logging.getLogger(__name__), url, "secret") as client:
        assert client.request("DELETE", "/resource") is None
    assert len(state.calls) == 1


def test_empty_non_204_response_is_not_silently_accepted(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/resource")] = [(200, b"")]
    with ObserverClient(logging.getLogger(__name__), url, "secret") as client:
        with pytest.raises(ObserverQueryError):
            client.request("GET", "/resource")


def test_execution_results_error_retains_safe_http_detail(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/v1/test-executions/20/test-results")] = [(403, {"detail": "secret"})]
    with ObserverClient(logging.getLogger(__name__), url, "secret") as client:
        with pytest.raises(ObserverQueryError, match="execution 20:.*HTTP 403") as error:
            client.query_test_results_for_execution(20)
    assert "secret" not in str(error.value)
    assert "secret" not in "".join(traceback.format_exception(error.value))


def test_historical_lookup_uses_client_http_api(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/v1/artefacts/history")] = [(200, {"artefacts": [{"id": 7}]})]
    state.responses[("GET", "/v1/artefacts/7/builds")] = [
        (
            200,
            {
                "builds": [
                    {"revision": 3, "test_executions": [{"id": 30}]},
                    {"revision": 2, "test_executions": [{"id": 20}]},
                ]
            },
        )
    ]
    state.responses[("GET", "/v1/test-executions/20/test-results")] = [
        (200, [{"name": "test_deploy", "status": "PASSED"}])
    ]
    with ObserverClient(logging.getLogger(__name__), url, "secret") as client:
        assert client.choose_historical_revision_with_passing_deploy("example", "edge", 3, "1") == 2
    query = parse_qs(urlsplit(state.calls[0][1]).query)
    assert query["name"] == ["example"] and query["track"] == ["1"] and query["stage"] == ["edge"]


def test_historical_lookup_reports_total_result_query_failure(observer: Any) -> None:
    state, url = observer
    state.responses[("GET", "/v1/artefacts/history")] = [(200, [{"id": 7}])]
    state.responses[("GET", "/v1/artefacts/7/builds")] = [(200, [{"revision": 2, "test_executions": [{"id": 20}]}])]
    state.responses[("GET", "/v1/test-executions/20/test-results")] = [(500, {})]
    with ObserverClient(logging.getLogger(__name__), url, "secret", retries=Retry(total=0)) as client:
        with pytest.raises(ObserverQueryError, match="all test result queries failed"):
            list(client.iter_historical_revisions_with_passing_deploy("example", "edge", 3, "1"))


def test_connect_reporter_uses_client_for_entire_lifecycle(observer: Any, context: ReportContext) -> None:
    state, url = observer
    state.transport = FakeTransport()
    state.responses[("GET", "/v1/applications/me")] = [
        (503, {}),
        (200, {"name": "solutions-qa"}),
    ]
    with Reporter.connect(url, "secret", retries=Retry(total=1, backoff_factor=0, status_forcelist=[503])) as reporter:
        assert isinstance(reporter.transport, ObserverClient)
        assert reporter.report(context, b"<testsuite/>").execution_id == 42
    assert sum(call[1] == "/v1/applications/me" for call in state.calls) == 2
    junit = next(call for call in state.calls if call[1].endswith("/junit"))
    assert junit[2:] == (b"<testsuite/>", "application/xml", "Bearer secret")
    assert state.calls[-1][0] == "PATCH"


def test_reporter_closes_owned_client_but_not_injected_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[ObserverClient] = []
    monkeypatch.setattr(ObserverClient, "close", lambda client: closed.append(client))
    with Reporter.connect("https://to.example", "secret") as reporter:
        client = reporter.transport
    assert closed == [client]
    with Reporter(client):
        pass
    assert closed == [client]


@pytest.mark.parametrize(
    "api_url",
    ["https://to.example/api?x=1", "https://to.example/api#fragment", "https://to.example?", "https://to.example#"],
)
def test_api_url_rejects_query_or_fragment(api_url: str) -> None:
    with pytest.raises(ValueError, match="query or fragment"):
        HttpTransport(api_url, "secret")


@pytest.mark.parametrize("api_url", ["file:///etc/passwd", "https://@example.com", "https://user:pass@example.com"])
def test_api_url_rejects_invalid_scheme_and_credentials(api_url: str) -> None:
    with pytest.raises(ValueError):
        HttpTransport(api_url, "secret")


def test_link_urls_allow_query_and_fragment(context: ReportContext) -> None:
    transport = FakeTransport()
    Reporter(transport).report(context, b"<x/>", links=(Link("Logs", "https://logs.example/run?x=1#results"),))
    assert transport.links == [{"label": "Logs", "url": "https://logs.example/run?x=1#results"}]


def test_cli_resume_displays_warnings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, context: ReportContext, capsys: Any
) -> None:
    xml = tmp_path / "junit.xml"
    xml.write_bytes(b"<testsuite/>")
    existing = request(replace(context, juju=None, base=None, environment={}, test_plan="unit"))
    transport = FakeTransport(existing=existing, upload={"warnings": ["some warning"], "truncated": 1})
    context_file = tmp_path / "context.yaml"
    context_file.write_text(
        "schema_version: 1\ncharm: example-k8s\nrevision: 123\nchannel: 1/edge\n"
        "architecture: amd64\ntest_plan: unit\nmetadata:\n  x: [one, two]\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "secret")
    monkeypatch.setattr(Reporter, "connect", lambda *args, **kwargs: Reporter(transport))
    result = main(
        [
            "report",
            "--api-url",
            "https://to.example",
            "--context",
            str(context_file),
            "--junit",
            str(xml),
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


@pytest.mark.parametrize(
    "document", ["schema_version: [", "schema_version: 2\n", "schema_version: 1\nschema_version: 1\n"]
)
def test_cli_rejects_bad_context_without_network_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: Any, document: str
) -> None:
    context_file = tmp_path / "context.yaml"
    context_file.write_text(document, encoding="utf-8")
    xml = tmp_path / "junit.xml"
    xml.write_bytes(b"<testsuite/>")
    monkeypatch.setenv("TEST_OBSERVER_TOKEN", "secret")
    calls: list[str] = []
    monkeypatch.setattr(Reporter, "connect", lambda *args, **kwargs: calls.append("connected"))
    assert main(["report", "--api-url", "https://to.example", "--context", str(context_file), "--junit", str(xml)]) == 1
    assert "charm-test-reporter:" in capsys.readouterr().err
    assert calls == []
