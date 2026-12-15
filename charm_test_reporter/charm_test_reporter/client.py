# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Test Observer API client for querying charm test results and metadata."""

import json
import logging
import re
from collections.abc import Iterator
from types import MappingProxyType
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .models import _url

_MAX_ERROR_BODY_BYTES = 8192
_MAX_ERROR_DETAIL_CHARS = 512
_URL = re.compile(r"(?i)(?:\b[a-z][a-z0-9+.-]*:)?//")
_USERINFO = re.compile(r"[^\s/:@]*:[^\s/@]+@[^\s<>\"']+")
_CREDENTIAL = re.compile(
    r"(?i)\b(?:authorization|proxy-authorization|(?:access[_-]?)?token|"
    r"api[_-]?key|password|passwd|secret|bearer|basic)\b"
)

DEFAULT_RETRY_KWARGS: MappingProxyType[str, Any] = MappingProxyType(
    {
        "total": 3,
        "backoff_factor": 1,
        "status_forcelist": frozenset([500, 502, 503, 504]),
        "allowed_methods": frozenset(["GET"]),
        "raise_on_status": False,
    }
)


def build_default_retries() -> Retry:
    """Builds a fresh `Retry` instance from `DEFAULT_RETRY_KWARGS`.

    Returns a new instance on every call, so no two sessions ever share the same mutable
    `Retry` object.
    """
    kwargs: dict[str, Any] = dict(DEFAULT_RETRY_KWARGS)
    return Retry(**kwargs)


class TestObserverClientError(RuntimeError):
    """Base exception for Test Observer client errors."""

    pass


class TestObserverAPINotConfiguredError(TestObserverClientError, ValueError):
    """Raised when Test Observer API is not configured."""

    pass


class TestObserverQueryError(TestObserverClientError):
    """Raised when querying Test Observer API fails."""

    pass


class TestObserverClient:
    """Client for interacting with Test Observer API.

    This client provides methods for querying charm artefacts, builds, and test results.
    """

    logger: logging.Logger

    def __init__(
        self,
        logger: logging.Logger,
        api_url: str,
        token: str,
        *,
        retries: Retry | None = None,
        timeout: float = 30,
    ) -> None:
        """Initialize the Test Observer client.

        Args:
            logger: Logger instance for logging client operations.
            api_url: Test Observer API base URL.
            token: API token for authentication.
            retries: Retry policy to mount on the underlying HTTP session. Defaults to
                `build_default_retries()` when not provided.

        Raises:
            TestObserverAPINotConfiguredError: If API URL or token is not configured.
        """
        if not api_url or not token:
            raise TestObserverAPINotConfiguredError(
                "api_url and token must both be provided when constructing TestObserverClient."
            )

        self.api_url = _url(api_url.rstrip("/"), "api_url")
        if "?" in self.api_url or "#" in self.api_url:
            raise ValueError("api_url must not contain a query or fragment")
        self.token = token
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(self._build_headers())
        adapter = HTTPAdapter(max_retries=retries if retries is not None else build_default_retries())
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)
        # urllib3 retries connection errors even for methods outside allowed_methods.
        self._write_session = requests.Session()
        self._write_session.headers.update(self._build_headers())
        self.logger = logger

    def close(self) -> None:
        """Close the underlying HTTP session.
        This method should be called when the client is no longer needed to ensure
        that any underlying network resources are released.
        """
        self._session.close()
        self._write_session.close()

    def __enter__(self) -> "TestObserverClient":
        """Enter the runtime context for this client."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any | None,
    ) -> None:
        """Exit the runtime context and close the underlying session."""
        self.close()

    def _build_headers(self) -> dict[str, str]:
        """Build request headers for API calls."""
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        """Decode a JSON response, or return None for 204; only GET requests may be retried."""
        return self._request(method, path, body=body, content_type=content_type)

    def _error_detail(self, response: requests.Response) -> str:
        """Return a bounded, sanitized JSON diagnostic, or nothing if it cannot be read safely."""
        try:
            data = bytearray()
            for chunk in response.iter_content(chunk_size=_MAX_ERROR_BODY_BYTES + 1):
                data.extend(chunk)
                if len(data) > _MAX_ERROR_BODY_BYTES:
                    return ""
            payload = json.loads(data)
        except (requests.RequestException, ValueError, UnicodeError, RecursionError):
            return ""
        if not isinstance(payload, dict):
            return ""
        detail = payload.get("detail")
        if isinstance(detail, list):
            detail = "; ".join(
                item["msg"] for item in detail[:3] if isinstance(item, dict) and isinstance(item.get("msg"), str)
            )
        if not isinstance(detail, str) or not detail:
            return ""

        # Encoded text can hide URLs or credentials; do not guess at its meaning.
        if "%" in detail or "\\" in detail or not detail.isprintable():
            return "[diagnostic withheld]"
        matches = [match for pattern in (_URL, _USERINFO, _CREDENTIAL) if (match := pattern.search(detail))]
        if matches:
            detail = detail[: min(match.start() for match in matches)] + "[credentials redacted]"
        detail = re.sub(re.escape(self.token), "[redacted]", detail, flags=re.IGNORECASE)
        detail = " ".join(detail.split())
        if len(detail) > _MAX_ERROR_DETAIL_CHARS:
            detail = detail[:_MAX_ERROR_DETAIL_CHARS] + "..."
        return detail

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "",
        params: dict[str, Any] | None = None,
    ) -> Any:
        if not path.startswith("/") or path.startswith("//") or any(c in path for c in "\r\n"):
            raise ValueError("path must be an absolute API path")
        method = method.upper()
        display_method = method if method in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"} else "request"
        session = self._session if method == "GET" else self._write_session
        headers = {"Content-Type": content_type} if content_type else {}
        try:
            response = session.request(
                method,
                self.api_url + path,
                params=params,
                data=body,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=False,
                stream=True,
            )
            with response:
                if 300 <= response.status_code < 400:
                    raise TestObserverQueryError(
                        f"Test Observer returned HTTP {response.status_code} for {display_method}"
                    )
                if response.status_code >= 400:
                    detail = self._error_detail(response)
                    suffix = f": {detail}" if detail else ""
                    raise TestObserverQueryError(
                        f"Test Observer returned HTTP {response.status_code} for {display_method}{suffix}"
                    )
                if response.status_code == 204:
                    return None
                return response.json()
        except (requests.RequestException, ValueError):
            raise TestObserverQueryError(f"Test Observer request failed: {display_method}") from None

    def _get_json(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any] | list[dict[str, Any]]:
        """Perform GET request and return JSON response.

        Args:
            endpoint: API endpoint path (e.g., "/v1/artefacts/history").
            params: Optional query parameters.

        Returns:
            Parsed JSON response as dict or list.

        Raises:
            TestObserverQueryError: If the request fails.
        """
        payload = self._request("GET", endpoint, params=params)
        if not isinstance(payload, (dict, list)):
            raise TestObserverQueryError(
                f"Unexpected JSON response type: expected dict or list, got {type(payload).__name__}"
            )
        return payload

    @staticmethod
    def _extract_first_list(payload: dict[str, Any] | list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
        """Extract first matching list from nested payload.

        Args:
            payload: Response payload (dict or list).
            *keys: Possible key names to search for in order.

        Returns:
            List of dict items found in payload.
        """
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        return []

    @staticmethod
    def _extract_id(item: dict[str, Any] | list[dict[str, Any]], *keys: str) -> int | None:
        """Extract ID from item, trying multiple key names.

        Args:
            item: Item dict or list of items.
            *keys: Possible key names for ID field (e.g., "id", "artifact_id", "artefact_id").

        Returns:
            Extracted ID as int, or None if not found.
        """
        if isinstance(item, list):
            for sub_item in item:
                result = TestObserverClient._extract_id(sub_item, *keys)
                if result is not None:
                    return result
            return None

        for key in keys:
            value = item.get(key)
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
        return None

    @staticmethod
    def _has_test_passed(test_results_payload: dict[str, Any] | list[dict[str, Any]], test_name: str) -> bool:
        """Check if a specific test passed in results.

        Args:
            test_results_payload: Test results response payload.
            test_name: Name of the test to check (e.g., "test_deploy").

        Returns:
            True if the test passed, False otherwise.
        """
        test_results = TestObserverClient._extract_first_list(test_results_payload, "test_results", "results", "items")
        for result in test_results:
            if result.get("name") == test_name and str(result.get("status", "")).lower() == "passed":
                return True
        return False

    def query_artefacts_history(
        self, stage: str, name: str, track: str, family: str = "charm", limit: int = 10
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """Query artefacts history.

        Args:
            stage: Stage name (e.g., "stable", "edge").
            name: Charm name.
            track: Track version (e.g., "14").
            family: Artefact family (default: "charm").
            limit: Maximum number of results (default: 10).

        Returns:
            API response containing artefact history.

        Raises:
            TestObserverQueryError: If the query fails.
        """
        params: dict[str, str | int] = {
            "family": family,
            "limit": limit,
            "offset": 0,
            "stage": stage,
            "name": name,
            "track": track,
        }
        return self._get_json("/v1/artefacts/history", params=params)

    def query_artefact_builds(self, artefact_id: int, limit: int = 100) -> dict[str, Any] | list[dict[str, Any]]:
        """Query builds for a specific artefact.

        Args:
            artefact_id: Artefact ID.
            limit: Maximum number of results (default: 100).

        Returns:
            API response containing builds.

        Raises:
            TestObserverQueryError: If the query fails.
        """
        params: dict[str, str | int] = {"limit": limit, "offset": 0}
        return self._get_json(f"/v1/artefacts/{artefact_id}/builds", params=params)

    def query_test_results_for_execution(self, execution_id: int) -> dict[str, Any] | list[dict[str, Any]]:
        """Query test results for a specific test execution.

        Args:
            execution_id: Test execution ID.

        Returns:
            API response containing test results.

        Raises:
            TestObserverQueryError: If all query attempts fail.
        """
        try:
            results = self._get_json(f"/v1/test-executions/{execution_id}/test-results")
        except TestObserverQueryError as exc:
            raise TestObserverQueryError(f"Unable to query test results for execution {execution_id}: {exc}") from exc
        return {"test_results": results}

    def iter_historical_revisions_with_passing_test(
        self, charm_name: str, stage: str, current_revision: int, track: str, test_name: str = "test_deploy"
    ) -> Iterator[int]:
        """Yield historical revisions with a passing test in search order."""
        self.logger.debug(
            f"Searching for historical {charm_name} revision in {track}/{stage} "
            f"with passing {test_name} (excluding revision {current_revision})"
        )

        history_payload = self.query_artefacts_history(stage=stage, name=charm_name, track=track)
        artefacts = self._extract_first_list(history_payload, "artefacts", "items", "results", "data")

        self.logger.debug(f"Found {len(artefacts)} artefacts in history")
        any_result_query_failed = False
        any_result_query_succeeded = False

        for artefact in artefacts:
            artefact_id = self._extract_id(artefact, "id", "artefact_id", "artifact_id")
            if artefact_id is None:
                self.logger.debug("Skipping artefact without ID")
                continue

            self.logger.debug(f"Querying builds for artefact {artefact_id}")
            builds_payload = self.query_artefact_builds(artefact_id=artefact_id)
            builds = self._extract_first_list(builds_payload, "builds", "items", "results", "data")

            self.logger.debug(f"Found {len(builds)} builds for artefact {artefact_id}")

            for build in builds:
                revision = self._extract_id(build, "revision")
                if revision is None or revision == current_revision:
                    if revision == current_revision:
                        self.logger.debug(f"Skipping current revision {revision}")
                    else:
                        self.logger.debug("Skipping build without revision")
                    continue

                executions = build.get("test_executions")
                if not isinstance(executions, list):
                    self.logger.debug(f"No test executions for revision {revision}")
                    continue

                self.logger.debug(f"Found {len(executions)} test executions for revision {revision}")

                for execution in executions:
                    if not isinstance(execution, dict):
                        continue

                    execution_id = self._extract_id(execution, "id", "test_execution_id")
                    if execution_id is None:
                        continue

                    self.logger.debug(f"Querying test results for execution {execution_id}")
                    try:
                        test_results_payload = self.query_test_results_for_execution(execution_id=execution_id)
                        any_result_query_succeeded = True
                        if self._has_test_passed(test_results_payload, test_name):
                            self.logger.info(
                                f"Found historical revision {revision} with passing {test_name} "
                                f"(execution {execution_id})"
                            )
                            yield revision
                            break
                    except TestObserverQueryError as exc:
                        any_result_query_failed = True
                        self.logger.warning(f"Failed to query test results for execution {execution_id}: {exc}")
                        continue

        if any_result_query_failed and not any_result_query_succeeded:
            raise TestObserverQueryError(
                f"Could not determine a historical revision with passing {test_name} for {charm_name}: "
                "all test result queries failed"
            )

        self.logger.info(f"No more historical revisions found with passing {test_name}")

    def choose_historical_revision_with_passing_test(
        self, charm_name: str, stage: str, current_revision: int, track: str, test_name: str = "test_deploy"
    ) -> int | None:
        """Return the first historical revision with a passing test."""
        return next(
            self.iter_historical_revisions_with_passing_test(
                charm_name=charm_name,
                stage=stage,
                current_revision=current_revision,
                track=track,
                test_name=test_name,
            ),
            None,
        )

    def iter_historical_revisions_with_passing_deploy(
        self, charm_name: str, stage: str, current_revision: int, track: str
    ) -> Iterator[int]:
        """Yield historical revisions with a passing test_deploy in search order."""
        yield from self.iter_historical_revisions_with_passing_test(
            charm_name=charm_name,
            stage=stage,
            current_revision=current_revision,
            track=track,
            test_name="test_deploy",
        )

    def choose_historical_revision_with_passing_deploy(
        self, charm_name: str, stage: str, current_revision: int, track: str
    ) -> int | None:
        """Return the first historical revision with a passing test_deploy."""
        return next(
            self.iter_historical_revisions_with_passing_deploy(
                charm_name=charm_name,
                stage=stage,
                current_revision=current_revision,
                track=track,
            ),
            None,
        )
