# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Reporter inputs and results."""

from dataclasses import dataclass
from urllib.parse import urlsplit


def _bounded(value: str, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError(f"{name} must have 1-{limit} characters")
    return value


def _url(value: str, name: str, limit: int | None = None) -> str:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{name} must be an HTTP(S) URL")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError
        _ = parsed.port
    except ValueError:
        raise ValueError(f"{name} must be an HTTP(S) URL") from None
    if limit is not None:
        _bounded(value, name, limit)
    return value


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
