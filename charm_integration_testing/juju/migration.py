# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.


from .handles import JujuModelHandle


class JujuMigrationError(Exception):
    """Waiting for a model migration timed out."""

    def __init__(
        self,
        source: JujuModelHandle,
        target: JujuModelHandle,
        status: str | None,
        status_error: Exception | None = None,
    ) -> None:
        self.source = source
        self.target = target
        self.status = status
        self.status_error = status_error
        super().__init__(str(self))

    @property
    def causes(self) -> list[str]:
        """Return the source status components and any status lookup error."""
        causes = self.status.split(": ") if self.status else []
        if self.status_error:
            causes.append(f"migration status lookup failed: {self.status_error}")
        return causes

    def __str__(self) -> str:
        status = self.status or "not reported by source controller"
        if self.status_error:
            status = f"{status}; status lookup failed: {self.status_error}"
        return (
            f"Migration of model {self.source.uri} to controller {self.target.controller} "
            f"did not complete in time (migration status: {status})"
        )
