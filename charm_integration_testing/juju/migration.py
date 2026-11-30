# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.


class JujuMigrationError(Exception):
    """Waiting for a model migration timed out."""

    def __init__(
        self,
        model: str,
        source_controller: str,
        target_controller: str,
        status: str | None,
        status_error: Exception | None = None,
    ) -> None:
        self.model = model
        self.source_controller = source_controller
        self.target_controller = target_controller
        self.status = status
        self.status_error = status_error
        super().__init__(str(self))

    @property
    def cause(self) -> str | None:
        """Return the innermost status error, or the status lookup error."""
        if self.status:
            return self.status.rsplit(": ", 1)[-1]
        if self.status_error:
            return f"migration status lookup failed: {self.status_error}"
        return None

    def __str__(self) -> str:
        status = self.status or "not reported by source controller"
        if self.status_error:
            status = f"{status}; status lookup failed: {self.status_error}"
        return (
            f"Migration of model {self.model} from controller {self.source_controller} to "
            f"{self.target_controller} did not complete in time (migration status: {status})"
        )
