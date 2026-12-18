# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import functools
import re

from pydantic import BaseModel, ConfigDict, Field

# Matches a Juju version string of the form major[.minor[.patch]][{-|+}suffix].
# Examples: "4", "3.6", "3.6.21", "3.6-beta2", "4.0.6-d20c9e8", "4.1-beta1-c7c73d7",
# "3.6.21-genericlinux-amd64". Rejects channel strings like "3/stable".
_VERSION_RE = re.compile(r"(\d+)(?:\.(\d+)(?:\.(\d+))?)?([-+][a-zA-Z0-9.+\-]+)?", re.ASCII)


@functools.total_ordering
class JujuVersion(BaseModel):
    model_config = ConfigDict(frozen=True)

    major: int
    minor: int
    patch: int = 0
    suffix: str = Field(default="", exclude_if=lambda value: not value)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, JujuVersion):
            return NotImplemented
        return (self.major, self.minor, self.patch) < (other.major, other.minor, other.patch)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, JujuVersion):
            return NotImplemented
        # Charm assumptions compare numeric components; exact release identity uses str().
        return (self.major, self.minor, self.patch) == (other.major, other.minor, other.patch)

    def __hash__(self) -> int:
        return hash((self.major, self.minor, self.patch))

    @classmethod
    def parse(cls, version: str) -> "JujuVersion":
        match = _VERSION_RE.fullmatch(version)
        if not match:
            raise ValueError(
                f"Cannot parse Juju version from string: {version!r}. "
                "Expected a version starting with digits (e.g. '3.6', '3.6.21', '3.6.21-genericlinux-amd64')."
            )
        return cls(
            major=int(match.group(1)),
            minor=int(match.group(2)) if match.group(2) is not None else 0,
            patch=int(match.group(3)) if match.group(3) is not None else 0,
        )

    @classmethod
    def parse_concrete(cls, version: str) -> "JujuVersion":
        match = _VERSION_RE.fullmatch(version)
        if match is None or match.group(3) is None:
            raise ValueError(f"Expected a concrete Juju version including patch: {version!r}")
        parsed = cls(
            major=int(match.group(1)),
            minor=int(match.group(2)),
            patch=int(match.group(3)),
            suffix=match.group(4) or "",
        )
        if str(parsed) != version:
            raise ValueError(f"Cannot preserve exact Juju version: {version!r}")
        return parsed

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}{self.suffix}"
