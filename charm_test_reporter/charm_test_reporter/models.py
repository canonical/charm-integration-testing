# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Caller-owned reporting context and result types."""

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*\Z")
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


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
