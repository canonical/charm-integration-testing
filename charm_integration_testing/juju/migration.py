# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from datetime import timedelta

from .backend import JujuBackend, JujuWaitTimeoutError
from .handles import JujuModelHandle


class JujuMigrationError(Exception):
    """A model migration failed."""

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
            f"{self.target_controller} failed (migration status: {status})"
        )


def wait_for_model_migration(
    backend: JujuBackend,
    logger: logging.Logger,
    model_name: str,
    source_controller: str,
    target_controller: str,
    timeout: timedelta | None,
) -> None:
    """Wait for a migrated model and report the source status if the wait times out."""
    try:
        target_model = JujuModelHandle(controller=target_controller, model=model_name)
        backend.wait_for_model_to_exist(model=target_model, timeout=timeout)
    except JujuWaitTimeoutError as error:
        source_model = JujuModelHandle(controller=source_controller, model=model_name)
        try:
            status = backend.model_migration_status(source_model)
        except Exception as status_error:
            logger.warning(f"Failed to retrieve migration status for model {source_model.uri}: {status_error}")
            raise JujuMigrationError(
                model_name, source_controller, target_controller, status=None, status_error=status_error
            ) from error
        raise JujuMigrationError(model_name, source_controller, target_controller, status) from error
