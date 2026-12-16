# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Test Observer HTTP client for the reporter."""

import json
import logging
import re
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
    """Client for interacting with the Test Observer API."""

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
