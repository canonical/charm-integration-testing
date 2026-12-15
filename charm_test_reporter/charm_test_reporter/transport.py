# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Reporter request boundary and backwards-compatible HTTP client."""

import logging
from typing import Any, Protocol

from urllib3.util.retry import Retry

from .client import TestObserverClient


class Transport(Protocol):
    """Minimal HTTP boundary for the reporter."""

    def request(self, method: str, path: str, body: bytes | None = None, content_type: str = "") -> Any:
        """Send a request and decode its JSON response."""


class HttpTransport(TestObserverClient):
    """Compatibility wrapper around the Test Observer client."""

    def __init__(self, api_url: str, token: str, *, timeout: float = 30, retries: Retry | None = None) -> None:
        super().__init__(logging.getLogger(__name__), api_url, token, timeout=timeout, retries=retries)
