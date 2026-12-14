# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Charm reporting context and Test Observer lifecycle."""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_SQA_APPLICATION = "solutions-qa"
_MAX_JUNIT_BYTES = 32 * 1024 * 1024
_SEARCH_PAGE_SIZE = 50


def _token(value: str, name: str, *, key: bool = False) -> str:
    if not isinstance(value, str) or not (_KEY if key else _TOKEN).fullmatch(value):
        raise ValueError(f"{name} must be a nonempty unambiguous token")
    return value


def _bounded(value: str, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError(f"{name} must have 1-{limit} characters")
    return value


def _url(value: str, name: str, limit: int | None = None) -> str:
    if not isinstance(value, str) or any(c.isspace() for c in value):
        raise ValueError(f"{name} must be an HTTP(S) URL")
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError
        _ = parsed.port
    except ValueError:
        raise ValueError(f"{name} must be an HTTP(S) URL") from None
    if limit is not None:
        _bounded(value, name, limit)
    return value


@dataclass(frozen=True)
class ExecutionContext:
    """Caller-owned charm identity and legacy environment tokens."""

    charm: str
    revision: int
    channel: str
    architecture: str
    test_plan: str
    juju: str | None = None
    base: str | None = None
    topology: str | None = None
    environment: dict[str, str] = field(default_factory=dict)
    test_source: str | None = None
    version: str | None = None
    metadata: dict[str, list[str]] = field(default_factory=dict)

    def request(self, *, external: bool) -> dict[str, Any]:
        """Validate and construct the TO start-test body."""
        for key, values in self.metadata.items():
            _bounded(key, "metadata category", 200)
            if not isinstance(values, list):
                raise ValueError("metadata values must be lists")
            for value in values:
                _bounded(value, "metadata value", 200)
        _bounded(_token(self.charm, "charm"), "charm", 200)
        _bounded(_token(self.architecture, "architecture"), "architecture", 100)
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 0:
            raise ValueError("revision must be a nonnegative integer")
        _bounded(self.test_plan, "test_plan", 200)
        version = str(self.revision) if self.version is None else _bounded(self.version, "version", 200)
        if version == "null":
            raise ValueError("version must not be null")
        channel = self.channel.split("/")
        if len(channel) not in (2, 3) or any(not _TOKEN.fullmatch(part) for part in channel):
            raise ValueError("channel must be track/risk or track/risk/branch")
        _bounded(channel[0], "track", 200)
        _bounded(channel[1], "risk", 100)
        if len(channel) == 3:
            _bounded(channel[2], "branch", 200)

        tokens: list[str] = []
        if external:
            if self.test_source is None:
                raise ValueError("test_source is required for external applications")
            tokens.append(f"source:{_token(self.test_source, 'test_source')}")
        elif self.test_source is not None:
            raise ValueError("test_source is not allowed for the SQA application")
        if self.juju is not None:
            tokens.append(f"juju:{_token(self.juju, 'juju')}")
        reserved = {"source", "juju"}
        if self.base is not None:
            parts = self.base.split("@")
            if len(parts) != 2:
                raise ValueError("base must be os@series")
            os_name = _token(parts[0], "base OS", key=True)
            if os_name in reserved:
                raise ValueError("base OS conflicts with a reserved environment key")
            reserved.add(os_name)
            tokens.append(f"{os_name}:{_token(parts[1], 'base series')}")
        if self.topology is not None:
            tokens.append(_token(self.topology, "topology"))
        for key, value in sorted(self.environment.items()):
            _token(key, "environment key", key=True)
            if key in reserved:
                raise ValueError(f"reserved environment key: {key}")
            tokens.append(f"{key}:{_token(value, 'environment value')}")
        environment = " ".join(tokens)
        if len(environment) > 200:
            raise ValueError("environment must have at most 200 characters")
        return {
            "family": "charm",
            "name": self.charm,
            "version": version,
            "revision": self.revision,
            "track": channel[0],
            "execution_stage": channel[1],
            "branch": channel[2] if len(channel) == 3 else "",
            "arch": self.architecture,
            "environment": environment,
            "test_plan": self.test_plan,
            "initial_status": "IN_PROGRESS",
        }


@dataclass(frozen=True)
class Link:
    """A labelled HTTP(S) link. The label CI selects TO's ci_link."""

    label: str
    url: str


@dataclass(frozen=True)
class ReportResult:
    """Completed execution and warnings returned by Test Observer."""

    execution_id: int
    warnings: tuple[str, ...]
    truncated: int


def _url_key(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.username is not None or parsed.password is not None:
        return url
    host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    if port is not None and (parsed.scheme, port) not in (("http", 80), ("https", 443)):
        host += f":{port}"
    return urlunsplit((parsed.scheme.lower(), host, parsed.path or "/", parsed.query, parsed.fragment))


class Transport(Protocol):
    """Minimal HTTP boundary for the reporter."""

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        """Send a request and decode its JSON response."""


class HttpTransport:
    """HTTP transport without retries for write operations."""

    def __init__(self, api_url: str, token: str, *, timeout: float = 30) -> None:
        self.api_url = _url(api_url.rstrip("/"), "api_url")
        if not token:
            raise ValueError("token is required")
        self.token = token
        self.timeout = timeout
        self._opener = build_opener(_NoRedirect())

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        request = Request(self.api_url + path, data=body, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"Test Observer returned HTTP {exc.code} for {method} {path}") from None
        except (URLError, OSError, ValueError):
            raise RuntimeError(f"Test Observer request failed: {method} {path}") from None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


class ReportError(Exception):
    """A report failed; execution_id is available if start-test returned it."""

    def __init__(
        self, stage: str, execution_id: int | None, detail: str, *, warnings: tuple[str, ...] = (), truncated: int = 0
    ) -> None:
        self.stage = stage
        self.execution_id = execution_id
        self.warnings = warnings
        self.truncated = truncated
        super().__init__(f"{stage} failed (execution ID: {execution_id}): {detail}")


class Reporter:
    """Report one execution using an injected Test Observer transport."""

    def __init__(self, transport: Transport) -> None:
        self.transport = transport

    @classmethod
    def connect(cls, api_url: str, token: str, *, timeout: float = 30) -> "Reporter":
        """Create a reporter using the HTTP API."""
        return cls(HttpTransport(api_url, token, timeout=timeout))

    def _json(self, method: str, path: str, body: dict[str, Any]) -> Any:
        return self.transport.request(method, path, json.dumps(body).encode(), "application/json")

    def _verify(self, execution_id: int, expected: dict[str, Any], ci_link: str | None) -> dict[str, Any]:
        execution = self.transport.request("GET", f"/v1/test-executions/{execution_id}")
        if not isinstance(execution, dict) or execution.get("id") != execution_id:
            raise ValueError("execution lookup returned an invalid response")
        environment = execution.get("environment")
        if (
            not isinstance(environment, dict)
            or environment.get("name") != expected["environment"]
            or environment.get("architecture") != expected["arch"]
            or execution.get("test_plan") != expected["test_plan"]
        ):
            raise ValueError("execution environment, architecture or test plan does not match")
        if ci_link is not None:
            actual_ci = execution.get("ci_link")
            if not isinstance(actual_ci, str) or _url_key(actual_ci) != _url_key(ci_link):
                raise ValueError("execution CI link does not match")

        params = {
            "families": "charm",
            "artefacts": expected["name"],
            "artefact_versions": expected["version"],
            "artefact_tracks": expected["track"],
            "test_plans": expected["test_plan"],
            "environments": expected["environment"],
            "limit": _SEARCH_PAGE_SIZE,
        }
        offset = 0
        initial_count: int | None = None
        while initial_count is None or offset < initial_count:
            query = urlencode({**params, "offset": offset})
            page = self.transport.request("GET", f"/v1/test-executions?{query}")
            if (
                not isinstance(page, dict)
                or type(page.get("count")) is not int
                or page["count"] < 0
                or not isinstance(page.get("test_executions"), list)
            ):
                raise ValueError("invalid contextual execution search response")
            if initial_count is None:
                initial_count = page["count"]
            rows = page["test_executions"]
            for row in rows:
                if isinstance(row, dict) and row.get("id") == execution_id:
                    artefact = row.get("artefact")
                    build = row.get("artefact_build")
                    row_env = row.get("environment")
                    if (
                        not isinstance(artefact, dict)
                        or not isinstance(build, dict)
                        or not isinstance(row_env, dict)
                        or any(
                            artefact.get(field) != expected[key]
                            for field, key in (
                                ("family", "family"),
                                ("name", "name"),
                                ("version", "version"),
                                ("track", "track"),
                                ("branch", "branch"),
                                ("stage", "execution_stage"),
                            )
                        )
                        or build.get("revision") != expected["revision"]
                        or build.get("architecture") != expected["arch"]
                        or row_env.get("name") != expected["environment"]
                        or row_env.get("architecture") != expected["arch"]
                        or row.get("test_plan") != expected["test_plan"]
                    ):
                        raise ValueError("execution artefact, build or context does not match")
                    return execution
            if not rows:
                break
            offset += len(rows)
        raise ValueError(
            "execution not found in contextual search; context may differ or search results may have changed"
        )

    def report(
        self,
        context: ExecutionContext,
        junit: bytes,
        *,
        links: tuple[Link, ...] = (),
        execution_id: int | None = None,
    ) -> ReportResult:
        """Start or resume an execution, upload its results and complete it."""
        if not isinstance(junit, bytes) or not 0 < len(junit) <= _MAX_JUNIT_BYTES:
            raise ValueError("junit must be nonempty bytes of at most 32 MiB")
        if execution_id is not None and (type(execution_id) is not int or execution_id <= 0):
            raise ValueError("execution_id must be a positive integer")
        ci_link = None
        other_links = []
        for link in links:
            _bounded(link.label, "link label", 200)
            _url(link.url, "link URL", 200 if link.label == "CI" else None)
            if link.label == "CI":
                if ci_link is not None:
                    raise ValueError("only one CI link is allowed")
                ci_link = link.url
            else:
                other_links.append(link)
        stage = "application lookup"
        warnings: tuple[str, ...] = ()
        truncated = 0
        try:
            app = self.transport.request("GET", "/v1/applications/me")
            if not isinstance(app, dict) or not isinstance(app.get("name"), str) or not app["name"]:
                raise ValueError("authenticated application is unavailable")
            stage = "validation"
            body = context.request(external=app["name"] != _SQA_APPLICATION)
            if execution_id is None:
                if ci_link is not None:
                    body["ci_link"] = ci_link
                stage = "start"
                started = self._json("PUT", "/v1/test-executions/start-test", body)
                if not isinstance(started, dict) or type(started.get("id")) is not int or started["id"] <= 0:
                    raise ValueError("start-test did not return an execution ID")
                execution_id = int(started["id"])
            path = f"/v1/test-executions/{execution_id}"
            stage = "verify execution"
            execution = self._verify(execution_id, body, ci_link)
            existing_links = execution.get("relevant_links")
            if not isinstance(existing_links, list) or any(
                not isinstance(link, dict)
                or not isinstance(link.get("label"), str)
                or not isinstance(link.get("url"), str)
                for link in existing_links
            ):
                raise ValueError("execution lookup did not include relevant links")
            seen_links = {(link["label"], _url_key(link["url"])) for link in existing_links}
            if context.metadata:
                stage = "metadata"
                self._json("PATCH", path, {"execution_metadata": context.metadata})
            stage = "JUnit upload"
            response = self.transport.request("POST", path + "/junit", junit, "application/xml")
            if (
                not isinstance(response, dict)
                or not isinstance(response.get("warnings"), list)
                or any(not isinstance(warning, str) for warning in response["warnings"])
                or type(response.get("truncated")) is not int
                or response["truncated"] < 0
            ):
                raise ValueError("invalid JUnit upload response")
            warnings = tuple(response["warnings"])
            truncated = response["truncated"]
            for link in other_links:
                key = (link.label, _url_key(link.url))
                if key in seen_links:
                    continue
                stage = "link"
                self._json("POST", path + "/links", {"label": link.label, "url": link.url})
                seen_links.add(key)
            stage = "finish"
            finished = self._json("PATCH", path, {"status": "COMPLETED"})
            if not isinstance(finished, dict) or finished.get("status") not in (
                "PASSED",
                "FAILED",
                "ENDED_PREMATURELY",
            ):
                raise ValueError("unexpected completion response")
            return ReportResult(execution_id, warnings, truncated)
        except Exception as exc:
            raise ReportError(stage, execution_id, str(exc), warnings=warnings, truncated=truncated) from exc
