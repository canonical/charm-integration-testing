# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""HTTP transport for the Test Observer API."""

import json
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import _url


class Transport(Protocol):
    """Minimal HTTP boundary for the reporter."""

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        """Send a request and decode its JSON response."""


class HttpTransport:
    """HTTP transport without retries for write operations."""

    def __init__(self, api_url: str, token: str, *, timeout: float = 30) -> None:
        self.api_url = _url(api_url.rstrip("/"), "api_url")
        if "?" in self.api_url or "#" in self.api_url:
            raise ValueError("api_url must not contain a query or fragment")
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
