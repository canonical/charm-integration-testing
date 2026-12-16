# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Test Observer reporting lifecycle."""

import json
import logging
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

from urllib3.util.retry import Retry

from .client import TestObserverClient
from .context import ReportContext
from .models import Link, ReportError, ReportResult, _bounded, _url
from .transport import HttpTransport, Transport

__all__ = ["HttpTransport", "Link", "ReportError", "ReportResult", "Reporter", "Transport"]

_SQA_APPLICATION = "solutions-qa"
_MAX_JUNIT_BYTES = 32 * 1024 * 1024
_SEARCH_PAGE_SIZE = 50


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


class Reporter:
    """Report one execution using an injected Test Observer transport."""

    def __init__(self, transport: Transport) -> None:
        self.transport = transport
        self._owned_client: TestObserverClient | None = None

    @classmethod
    def connect(cls, api_url: str, token: str, *, timeout: float = 30, retries: Retry | None = None) -> "Reporter":
        """Create a reporter using the HTTP API."""
        client = TestObserverClient(logging.getLogger(__name__), api_url, token, timeout=timeout, retries=retries)
        reporter = cls(client)
        reporter._owned_client = client
        return reporter

    def close(self) -> None:
        """Close the client created by connect, if any."""
        if self._owned_client is not None:
            self._owned_client.close()

    def __enter__(self) -> "Reporter":
        """Enter the reporter context."""
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: Any | None) -> None:
        """Close the owned client."""
        self.close()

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
        if "ci_link" not in execution or execution["ci_link"] != ci_link:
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
        context: ReportContext,
        junit: bytes,
        *,
        links: tuple[Link, ...] = (),
        execution_id: int | None = None,
    ) -> ReportResult:
        """Start or resume an execution, upload its results and complete it."""
        # Pydantic models can be mutated after construction; validate again at the boundary.
        context = ReportContext.model_validate(context.model_dump())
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
            # Like bare topology, omitting source preserves legacy SQA environment names.
            if app["name"] == _SQA_APPLICATION:
                if context.origin is not None:
                    raise ValueError("origin is not allowed for the solutions-qa application")
                if context.environment.keys() - {"topology"}:
                    raise ValueError("only topology is allowed in the solutions-qa environment")
            elif context.origin is None:
                raise ValueError("origin is required for non-SQA applications")
            body: dict[str, Any] = {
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
