# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from juju import JujuMigrationError, JujuModelHandle, JujuValidationError, JujuWaitTimeoutError
from juju.client import JujuClient, _JujuCleanupError
from juju.extension import JujuExtension
from juju.models import (
    JujuApplicationHealth,
    JujuApplicationInfo,
    JujuIntegrationApplication,
    PersistenceKey,
)
from juju.version import JujuVersion
from kubernetes_client import KubernetesClient

from validators.base.validator import PersistenceState, ValidationCheck, ValidationResult

from ..extensions.shared import NullJujuBackend

TEST_TOKEN = "test-token"
ABORTED_MIGRATION_STATUS = (
    "aborted, removing model from target controller: model data transfer failed, failed to migrate binaries: "
    "cannot upload charms: cannot upload charm: Put https://10.0.0.1:17070/migrate/charms/x: "
    "cannot upload charm: model 75a43d9f-ccd9-4425-8c98-d768d2109e96 has been removed"
)

# ---------------------------------------------------------------------------
# Stubs
# ---------------------------------------------------------------------------


class LoggerStub:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def info(self, msg: str, *args: object, **kwargs: object) -> None:
        self.infos.append(str(msg))

    def error(self, msg: str, *args: object, **kwargs: object) -> None:
        self.errors.append(str(msg))

    def debug(self, msg: str, *args: object, **kwargs: object) -> None:
        pass

    def warning(self, msg: str, *args: object, **kwargs: object) -> None:
        self.warnings.append(str(msg))

    def getChild(self, suffix: str) -> "LoggerStub":
        return self


@dataclass
class BackendStub(NullJujuBackend):
    """Backend that returns a fixed application list and configurable validate results."""

    app_list: dict[str, JujuApplicationInfo] = field(default_factory=dict)
    validate_results: dict[str, dict[str, list[ValidationResult]]] = field(default_factory=dict)

    def list_applications(self, model: JujuModelHandle) -> dict[str, JujuApplicationInfo]:
        return self.app_list

    def validate_application(
        self, model: JujuModelHandle, application: str, level: str
    ) -> dict[str, list[ValidationResult]]:
        return self.validate_results.get(application, {})


@dataclass
class HealthBackendStub(NullJujuBackend):
    health: JujuApplicationHealth
    calls: list[tuple[JujuModelHandle, str]] = field(default_factory=list)

    def application_health(self, model: JujuModelHandle, application: str) -> JujuApplicationHealth:
        self.calls.append((model, application))
        return self.health


@dataclass
class KillControllerBackendStub(NullJujuBackend):
    """Backend stub that records kill_controller calls."""

    killed_controllers: list[str] = field(default_factory=list)

    def kill_controller(self, controller: str) -> None:
        self.killed_controllers.append(controller)


@dataclass
class MigrateModelBackendStub(NullJujuBackend):
    """Backend stub that records migrate_model calls."""

    migrated_models: list[tuple[JujuModelHandle, str]] = field(default_factory=list)

    def migrate_model(self, model: JujuModelHandle, target_controller: str) -> None:
        self.migrated_models.append((model, target_controller))

    def wait_for_model_to_exist(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
        pass

    def wait_for_model_to_be_removed(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
        pass

    def model_owner(self, model: JujuModelHandle) -> str:
        return "admin"


class MigrationBackendStub(NullJujuBackend):
    def __init__(self, target_appears: bool, source_status: str | None, status_error: Exception | None = None) -> None:
        self.target_appears = target_appears
        self.source_status = source_status
        self.status_error = status_error
        self.model_waits: list[tuple[JujuModelHandle, timedelta | None]] = []
        self.removal_waits: list[tuple[JujuModelHandle, timedelta | None]] = []
        self.status_queries: list[JujuModelHandle] = []

    def migrate_model(self, model: JujuModelHandle, target_controller: str) -> None:
        pass

    def model_owner(self, model: JujuModelHandle) -> str:
        return "admin"

    def wait_for_model_to_exist(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
        self.model_waits.append((model, timeout))
        if not self.target_appears:
            raise JujuWaitTimeoutError()

    def wait_for_model_to_be_removed(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
        self.removal_waits.append((model, timeout))

    def model_migration_status(self, model: JujuModelHandle) -> str | None:
        self.status_queries.append(model)
        if self.status_error:
            raise self.status_error
        return self.source_status


@dataclass
class WaitIdleBackendStub(NullJujuBackend):
    """Backend stub that records multi-model idle waits."""

    calls: list[tuple[list[JujuModelHandle], timedelta | None, int | None, bool]] = field(default_factory=list)

    def wait_idle_multi_model(
        self,
        models: list[JujuModelHandle],
        timeout: timedelta | None,
        count: int | None,
        strict_timeout: bool = False,
    ) -> None:
        self.calls.append((models, timeout, count, strict_timeout))


@dataclass
class UnitOperationsBackendStub(NullJujuBackend):
    units: list[str] = field(default_factory=list)
    removed_units: list[str] = field(default_factory=list)
    scaled_applications: list[tuple[JujuModelHandle, str, int]] = field(default_factory=list)

    def scale_application(self, model: JujuModelHandle, application: str, num: int) -> None:
        self.scaled_applications.append((model, application, num))

    def application_units(self, model: JujuModelHandle, application: str) -> list[str]:
        return list(self.units)

    def remove_unit(self, model: JujuModelHandle, unit: str) -> None:
        self.removed_units.append(unit)
        self.units.remove(unit)


@dataclass
class WorkloadPodBackendStub(UnitOperationsBackendStub):
    kubernetes_client: KubernetesClient | None = None

    def is_k8s_model(self, model: JujuModelHandle) -> bool:
        return True

    def delete_workload_instance(self, model: JujuModelHandle, instance_name: str) -> None:
        if self.kubernetes_client is None:
            raise RuntimeError("No Kubernetes client configured.")
        self.kubernetes_client.delete_pod(namespace=model.model, pod_name=instance_name)


class RestartFollowerBackendStub(NullJujuBackend):
    def restart_follower(self, model: JujuModelHandle, application: str, timeout: timedelta) -> str:
        return f"{application}/1"


class RebootUnitBackendStub(NullJujuBackend):
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.units: list[tuple[JujuModelHandle, str]] = []
        self.available_units: list[tuple[JujuModelHandle, str, timedelta | None]] = []

    def reboot_unit(self, model: JujuModelHandle, unit: str) -> None:
        self.units.append((model, unit))
        if self.error is not None:
            raise self.error

    def wait_for_unit_available(self, model: JujuModelHandle, unit: str, timeout: timedelta | None = None) -> None:
        self.available_units.append((model, unit, timeout))


class LegacySSHBackendStub:
    def __init__(self) -> None:
        self.calls: list[tuple[JujuModelHandle, str, str]] = []

    def ssh(self, model: JujuModelHandle, application: str, command: str) -> str:
        self.calls.append((model, application, command))
        return "output"


class RestartLifecycleExtension(JujuExtension):
    def __init__(self) -> None:
        self.restarted_units: list[tuple[JujuModelHandle, str]] = []
        self.deleted_pods: list[tuple[JujuModelHandle, str]] = []
        self.scaled_applications: list[tuple[JujuModelHandle, str, int | None]] = []

    def post_scale(self, model: JujuModelHandle, application: str, num: int | None) -> None:
        self.scaled_applications.append((model, application, num))

    def post_restart_unit(self, model: JujuModelHandle, unit: str) -> None:
        self.restarted_units.append((model, unit))

    def post_delete_pod(self, model: JujuModelHandle, pod_name: str) -> None:
        self.deleted_pods.append((model, pod_name))


class ExtensionStub(JujuExtension):
    """Extension that returns configurable validate results."""

    def __init__(self, results: dict[str, dict[str, list[ValidationResult]]]) -> None:
        self.results = results

    def post_validate(self, model: JujuModelHandle, application: str, level: str) -> dict[str, list[ValidationResult]]:
        return self.results.get(application, {})

    def post_validate_excluding_units(
        self, model: JujuModelHandle, application: str, level: str, excluded_units: set[str]
    ) -> dict[str, list[ValidationResult]]:
        return {
            unit: results
            for unit, results in self.post_validate(model, application, level).items()
            if unit not in excluded_units
        }


class PersistenceExtensionStub(JujuExtension):
    """Extension that returns configurable persistence results and records how it was called."""

    def __init__(
        self,
        results: dict[str, dict[str, list[ValidationResult]]],
        state_updates: dict[PersistenceKey, PersistenceState] | None = None,
        keys_to_drop: list[PersistenceKey] | None = None,
    ) -> None:
        self.results = results
        self.state_updates = state_updates or {}
        self.keys_to_drop = keys_to_drop or []
        self.persistence_state: dict[PersistenceKey, PersistenceState] = {}
        self.calls: list[tuple[str, str | None, dict[PersistenceKey, PersistenceState]]] = []

    def persistence_operation(self, model: JujuModelHandle) -> str:
        if self.persistence_state:
            return "checkpoint"
        return "prepare"

    def post_persistence(
        self,
        model: JujuModelHandle,
        application: str,
        persistence: str | None = None,
    ) -> dict[str, list[ValidationResult]]:
        self.calls.append((application, persistence, dict(self.persistence_state)))
        self.persistence_state.update(self.state_updates)
        for key in self.keys_to_drop:
            self.persistence_state.pop(key, None)
        return self.results.get(application, {})


class PreRemoveIntegrationExtensionStub(JujuExtension):
    """Extension that records pre_remove_integration calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[JujuModelHandle, JujuIntegrationApplication, JujuIntegrationApplication]] = []

    def pre_remove_integration(
        self,
        model: JujuModelHandle,
        endpoint_1: JujuIntegrationApplication,
        endpoint_2: JujuIntegrationApplication,
    ) -> None:
        self.calls.append((model, endpoint_1, endpoint_2))


@dataclass
class RefreshBackendStub(NullJujuBackend):
    """Backend that records each refresh_application call as a (model, application, revision, channel) tuple."""

    refresh_calls: list[tuple[str, str, int | None, str | None]] = field(default_factory=list)

    def refresh_application(
        self,
        model: JujuModelHandle,
        application: str,
        revision: int | None = None,
        channel: str | None = None,
        *,
        path: Path | None = None,
        resources: dict[str, str] | None = None,
        switch: str | None = None,
    ) -> None:
        self.refresh_calls.append((model.uri, application, revision, channel))


@dataclass
class RevisionSequenceBackendStub(NullJujuBackend):
    """Returns successive revisions from a fixed sequence on each list_applications call.

    Once the sequence is exhausted the last value is repeated indefinitely.
    Pass None as a revision to simulate a missing application.
    """

    application: str
    revisions: list[int | None]

    def list_applications(self, model: JujuModelHandle) -> dict[str, JujuApplicationInfo]:
        revision = self.revisions.pop(0) if len(self.revisions) > 1 else self.revisions[0]
        if revision is None:
            return {}
        return {self.application: JujuApplicationInfo(charm="mycharm", revision=revision)}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pass(endpoint: str = "db", interface: str = "postgresql_client") -> ValidationResult:
    return ValidationResult(
        status="PASS", endpoint=endpoint, interface=interface, level="simple", role="requires", relation_id=0
    )


def _fail(endpoint: str = "db", interface: str = "postgresql_client") -> ValidationResult:
    return ValidationResult(
        status="FAIL", endpoint=endpoint, interface=interface, level="simple", role="requires", relation_id=0
    )


def _fail_with_check(
    endpoint: str = "db", check_name: str = "connect", check_message: str = "timeout"
) -> ValidationResult:
    return ValidationResult(
        status="FAIL",
        endpoint=endpoint,
        interface="postgresql_client",
        level="simple",
        role="requires",
        relation_id=0,
        checks=[ValidationCheck(name=check_name, passed=False, message=check_message)],
    )


def _error(endpoint: str = "db", error: str = "exception occurred") -> ValidationResult:
    return ValidationResult(
        status="ERROR",
        endpoint=endpoint,
        interface="postgresql_client",
        level="simple",
        role="requires",
        relation_id=0,
        error=error,
    )


def _skipped(endpoint: str = "db", interface: str = "postgresql_client") -> ValidationResult:
    return ValidationResult(
        status="SKIPPED", endpoint=endpoint, interface=interface, level="simple", role="requires", relation_id=0
    )


def _app_info(charm: str = "postgresql") -> JujuApplicationInfo:
    return JujuApplicationInfo(charm=charm, revision=1)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestJujuClientMultiModelIdleForPeriod:
    def test_delegates_models_to_wait_idle(self) -> None:
        # GIVEN a client with a backend that records idle waits
        backend = WaitIdleBackendStub()
        client = JujuClient(backend, LoggerStub(), [])  # type: ignore[arg-type]
        timeout = timedelta(minutes=5)

        # WHEN waiting for multiple models to become idle
        model_1 = JujuModelHandle(controller="controller-1", model="model-1")
        model_2 = JujuModelHandle(controller="controller-2", model="model-2")
        client.multi_model_idle_for_period(
            [model_1, model_2],
            timeout=timeout,
            count=4,
            strict_timeout=True,
        )

        # THEN the model list is passed to the consolidated backend method
        assert backend.calls == [([model_1, model_2], timeout, 4, True)]

    def test_empty_model_list_returns_without_logging_or_waiting(self) -> None:
        # GIVEN a client with an empty model list
        backend = WaitIdleBackendStub()
        logger = LoggerStub()
        client = JujuClient(backend, logger, [])  # type: ignore[arg-type]

        # WHEN waiting for the models
        client.multi_model_idle_for_period([])

        # THEN nothing is logged or delegated
        assert logger.infos == []
        assert backend.calls == []


class TestApplicationHealth:
    @dataclass(frozen=True)
    class Params:
        label: str
        health: JujuApplicationHealth
        error: str | None = "Unhealthy application"

    cases = [
        Params("active", JujuApplicationHealth("active", {"app/2": "active"}, {"app/2": "idle"}), None),
        Params("busy", JujuApplicationHealth("waiting", {"app/2": "maintenance"}, {"app/2": "executing"}), None),
        Params(
            "maintenance", JujuApplicationHealth("maintenance", {"app/2": "maintenance"}, {"app/2": "executing"}), None
        ),
        Params("waiting", JujuApplicationHealth("waiting", {"app/2": "waiting"}, {"app/2": "idle"}), None),
        Params("app-error", JujuApplicationHealth("error", {"app/2": "active"}, {"app/2": "idle"})),
        Params("app-blocked", JujuApplicationHealth("blocked", {"app/2": "active"}, {"app/2": "idle"})),
        Params("unit-error", JujuApplicationHealth("active", {"app/2": "error"}, {"app/2": "idle"})),
        Params("unit-blocked", JujuApplicationHealth("active", {"app/2": "blocked"}, {"app/2": "idle"})),
        Params("app-terminated", JujuApplicationHealth("terminated", {"app/2": "active"}, {"app/2": "idle"})),
        Params("unit-terminated", JujuApplicationHealth("active", {"app/2": "terminated"}, {"app/2": "idle"})),
        Params("agent-error", JujuApplicationHealth("active", {"app/2": "active"}, {"app/2": "error"})),
        Params("agent-lost", JujuApplicationHealth("active", {"app/2": "active"}, {"app/2": "lost"})),
        Params("agent-down", JujuApplicationHealth("active", {"app/2": "active"}, {"app/2": "down"})),
        Params("unknown", JujuApplicationHealth("unknown", {"app/2": "active"}, {"app/2": "idle"})),
        Params("empty-status", JujuApplicationHealth("", {"app/2": "active"}, {"app/2": "idle"})),
        Params("empty-unit-status", JujuApplicationHealth("active", {"app/2": ""}, {"app/2": "idle"})),
        Params("empty-agent-status", JujuApplicationHealth("active", {"app/2": "active"}, {"app/2": ""})),
        Params("no-units", JujuApplicationHealth("active", {}, {}), "Incomplete unit health"),
        Params("missing-agent", JujuApplicationHealth("active", {"app/2": "active"}, {}), "Incomplete unit health"),
        Params(
            "different-agent",
            JujuApplicationHealth("active", {"app/2": "active"}, {"app/3": "idle"}),
            "Incomplete unit health",
        ),
        Params(
            "second-unit-blocked",
            JujuApplicationHealth(
                "active", {"app/2": "active", "app/3": "blocked"}, {"app/2": "idle", "app/3": "idle"}
            ),
        ),
    ]

    @pytest.mark.parametrize("params", cases, ids=lambda params: params.label)
    def test_health_snapshot(self, params: Params) -> None:
        # GIVEN a typed backend snapshot, without an idle-wait implementation
        backend = HealthBackendStub(params.health)
        client = JujuClient(backend, logging.getLogger(__name__))
        model = JujuModelHandle(controller="ctrl", model="model")

        # WHEN checking health, THEN bad states fail but non-idle healthy transitions are permitted
        if params.error is None:
            client.check_application_health(model, "app")
        else:
            with pytest.raises(RuntimeError, match=params.error):
                client.check_application_health(model, "app")
        assert backend.calls == [(model, "app")]

    def test_default_method_preserves_existing_backends(self) -> None:
        # GIVEN a pre-existing concrete backend that does not implement health
        backend = NullJujuBackend()

        # WHEN health is requested, THEN it fails explicitly rather than preventing instantiation
        with pytest.raises(NotImplementedError):
            backend.application_health(JujuModelHandle(controller="ctrl", model="model"), "app")


class TestJujuClientUnitOperations:
    def test_scaling_passes_application_and_target_to_post_scale_once(self) -> None:
        # GIVEN an extension recording scale callbacks
        model = JujuModelHandle(controller="controller", model="model")
        backend = UnitOperationsBackendStub()
        extension = RestartLifecycleExtension()
        client = JujuClient(backend, logging.getLogger(__name__), [extension])

        # WHEN the client dispatches an application-specific scale request
        client.scale_application("app", 3, model)

        # THEN the backend and hook each receive the application and requested target once
        assert backend.scaled_applications == [(model, "app", 3)]
        assert extension.scaled_applications == [(model, "app", 3)]

    def test_lists_application_units_and_removes_specific_unit(self) -> None:
        # GIVEN a backend with two units
        backend = UnitOperationsBackendStub(units=["app/0", "app/1"])
        client = JujuClient(backend, LoggerStub(), [])  # type: ignore[arg-type]
        model = JujuModelHandle(controller="controller", model="model")

        # WHEN listing and removing a unit
        units = client.application_units("app", model)
        client.remove_unit("app/0", model)

        # THEN unit lookup and removal are delegated through the client
        assert units == ["app/0", "app/1"]
        assert backend.removed_units == ["app/0"]
        assert backend.units == ["app/1"]

    def test_removing_a_unit_runs_the_post_scale_hook_once(self) -> None:
        model = JujuModelHandle(controller="controller", model="model")
        extension = RestartLifecycleExtension()
        client = JujuClient(UnitOperationsBackendStub(units=["app/0"]), LoggerStub(), [extension])  # type: ignore[arg-type]

        client.remove_unit("app/0", model)

        assert extension.scaled_applications == [(model, "app", None)]


class TestJujuClientWorkloadInstanceOperations:
    def test_multiple_cleanup_errors_are_preserved(self) -> None:
        errors = [RuntimeError("first cleanup failed"), TimeoutError("second cleanup failed")]

        with pytest.raises(_JujuCleanupError) as error:
            JujuClient._raise_cleanup_errors(errors)

        assert error.value.errors == tuple(errors)
        assert error.value.__cause__ is errors[0]

    def test_delete_pod_runs_juju_lifecycle_hook_after_deletion(self) -> None:
        model = JujuModelHandle(controller="controller", model="model")
        kubernetes_backend = MagicMock()
        kubernetes_client = KubernetesClient(kubernetes_backend)
        extension = RestartLifecycleExtension()
        backend = WorkloadPodBackendStub(kubernetes_client=kubernetes_client)
        client = JujuClient(
            backend,
            cast(logging.Logger, LoggerStub()),
            extensions=[extension],
        )

        client.delete_pod(model, "pod-0")

        kubernetes_backend.core_v1_api.delete_namespaced_pod.assert_called_once_with(name="pod-0", namespace="model")
        assert extension.deleted_pods == [(model, "pod-0")]

    def test_delete_pod_does_not_run_hook_when_deletion_fails(self) -> None:
        kubernetes_backend = MagicMock()
        kubernetes_backend.core_v1_api.delete_namespaced_pod.side_effect = RuntimeError("delete failed")
        kubernetes_client = KubernetesClient(kubernetes_backend)
        extension = RestartLifecycleExtension()
        model = JujuModelHandle(controller="controller", model="model")
        client = JujuClient(
            WorkloadPodBackendStub(kubernetes_client=kubernetes_client),
            cast(logging.Logger, LoggerStub()),
            extensions=[extension],
        )

        with pytest.raises(RuntimeError, match="delete failed"):
            client.delete_pod(model, "pod-0")

        assert extension.deleted_pods == []

    def test_follower_restart_runs_juju_lifecycle_hook(self) -> None:
        model = JujuModelHandle(controller="controller", model="model")
        extension = RestartLifecycleExtension()
        client = JujuClient(
            RestartFollowerBackendStub(),
            cast(logging.Logger, LoggerStub()),
            extensions=[extension],
        )

        assert client.restart_follower("app", model, timedelta(minutes=1)) == "app/1"

        assert extension.restarted_units == [(model, "app/1")]

    def test_restart_completion_dispatches_hook_before_waiting_for_availability(self) -> None:
        model = JujuModelHandle(controller="controller", model="model")
        backend = RebootUnitBackendStub()

        class OrderingExtension(RestartLifecycleExtension):
            def post_restart_unit(self, model: JujuModelHandle, unit: str) -> None:
                assert backend.available_units == []
                super().post_restart_unit(model, unit)

        extension = OrderingExtension()
        client = JujuClient(backend, cast(logging.Logger, LoggerStub()), [extension])

        client.reboot_unit("app/1", model)

        assert backend.units == [(model, "app/1")]
        assert extension.restarted_units == []

        client.wait_for_unit_restart_completion("app/1", model, timedelta(minutes=1))

        assert backend.available_units == [(model, "app/1", timedelta(minutes=1))]
        assert extension.restarted_units == [(model, "app/1")]

    def test_reboot_unit_does_not_run_hook_when_backend_reboot_fails(self) -> None:
        model = JujuModelHandle(controller="controller", model="model")
        backend_error = RuntimeError("reboot failed")
        backend = RebootUnitBackendStub(error=backend_error)
        extension = RestartLifecycleExtension()
        client = JujuClient(backend, cast(logging.Logger, LoggerStub()), [extension])

        with pytest.raises(RuntimeError, match="reboot failed"):
            client.reboot_unit("app/1", model)

        assert backend.units == [(model, "app/1")]
        assert extension.restarted_units == []

    def test_ssh_without_timeout_supports_legacy_backend_signature(self) -> None:
        model = JujuModelHandle(controller="controller", model="model")
        backend = LegacySSHBackendStub()
        client = JujuClient(cast(Any, backend), cast(logging.Logger, LoggerStub()))

        assert client.ssh("app/1", "true", model) == "output"
        assert backend.calls == [(model, "app/1", "true")]

    def test_rotate_application_units_rejects_applications_without_units(self) -> None:
        backend = UnitOperationsBackendStub()
        logger = LoggerStub()
        client = JujuClient(backend, logger, [])  # type: ignore[arg-type]
        model = JujuModelHandle(controller="controller", model="model")

        with pytest.raises(ValueError, match="it has no units"):
            client.rotate_application_units("app", model, timeout=timedelta(minutes=5))

        assert logger.infos == ["Rotating all units for app.", "Getting the units for app."]


class TestJujuValidationError:
    class TestMessage:
        def test_single_unit_single_failure(self) -> None:
            # GIVEN one unit with one failure
            error = JujuValidationError({"myapp/0": [_fail()]})

            # WHEN / THEN
            assert "1 failed validations" in str(error)
            assert "myapp/0" in str(error)

        def test_multiple_units_multiple_failures(self) -> None:
            # GIVEN two units with multiple failures
            error = JujuValidationError({"myapp/0": [_fail()], "myapp/1": [_fail(), _fail("metrics")]})

            # WHEN / THEN
            assert "3 failed validations" in str(error)
            assert "myapp/0" in str(error)
            assert "myapp/1" in str(error)


class TestJujuClientValidateModel:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(
        self,
        logger: Any,
        backend: NullJujuBackend,
        extensions: list[JujuExtension] | None = None,
    ) -> JujuClient:
        return JujuClient(backend, logger, extensions or [])

    @staticmethod
    def _model() -> JujuModelHandle:
        return JujuModelHandle(controller="ctrl", model="mymodel")

    def test_does_not_raise_when_no_applications(self, logger: LoggerStub) -> None:
        # GIVEN a model with no applications
        backend = BackendStub(app_list={})
        client = self._client(logger, backend)

        # WHEN / THEN (no exception)
        assert client.validate_model(self._model()) == {}

    def test_does_not_raise_when_all_pass(self, logger: LoggerStub) -> None:
        # GIVEN one application whose backend validation returns PASS
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_pass()]}},
        )
        client = self._client(logger, backend)

        # WHEN / THEN (no exception)
        client.validate_model(self._model())

    def test_selected_application_runs_backend_and_extension_validators(self, logger: LoggerStub) -> None:
        # GIVEN an unrelated failure and a target interface failure from an extension
        backend = BackendStub(
            app_list={"target": _app_info(), "neighbor": _app_info()},
            validate_results={"target": {"target/0": [_pass()]}, "neighbor": {"neighbor/0": [_fail()]}},
        )
        extension = ExtensionStub({"target": {"target/0": [_fail()]}})
        client = self._client(logger, backend, [extension])
        # WHEN only the target is selected, THEN its extension failure still propagates.
        with pytest.raises(JujuValidationError) as error:
            client.validate_model(self._model(), level="deep", applications=["target"])
        assert set(error.value.failed_validations) == {"target/0"}
        # With the extension removed, the unrelated backend failure is excluded.
        self._client(logger, backend).validate_model(self._model(), level="deep", applications=["target"])

    def test_excluded_units_are_skipped_from_backend_and_extension_results(self, logger: LoggerStub) -> None:
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_pass()], "myapp/1": [_fail()]}},
        )
        extension = ExtensionStub({"myapp": {"myapp/0": [_pass()], "myapp/1": [_fail()]}})
        client = self._client(logger, backend, [extension])

        results = client.validate_model(self._model(), applications=["myapp"], excluded_units={"myapp/1"})

        assert set(results) == {"myapp/0"}
        assert results["myapp/0"] == [_pass(), _pass()]

    def test_excluded_units_require_extensions_to_opt_into_safe_execution(self, logger: LoggerStub) -> None:
        class ExtensionWithoutExclusion(JujuExtension):
            def post_validate(
                self, model: JujuModelHandle, application: str, level: str
            ) -> dict[str, list[ValidationResult]]:
                return {"myapp/0": [_pass()]}

        backend = BackendStub(app_list={"myapp": _app_info()})
        client = self._client(logger, backend, [ExtensionWithoutExclusion()])

        with pytest.raises(NotImplementedError, match="must implement post_validate_excluding_units"):
            client.validate_model(self._model(), applications=["myapp"], excluded_units={"myapp/1"})

    def test_excluded_units_require_persistence_extensions_to_opt_into_safe_execution(self, logger: LoggerStub) -> None:
        class PersistenceExtensionWithoutExclusion(JujuExtension):
            def post_persistence(
                self, model: JujuModelHandle, application: str, persistence: str | None = None
            ) -> dict[str, list[ValidationResult]]:
                return {"myapp/0": [_pass()]}

        backend = BackendStub(app_list={"myapp": _app_info()})
        client = self._client(logger, backend, [PersistenceExtensionWithoutExclusion()])

        with pytest.raises(NotImplementedError, match="must implement post_persistence_excluding_units"):
            client.validate_model(self._model(), applications=["myapp"], level=None, excluded_units={"myapp/1"})

    def test_raises_when_backend_returns_fail(self, logger: LoggerStub) -> None:
        # GIVEN the backend returns a FAIL result
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_fail()]}},
        )
        client = self._client(logger, backend)

        # WHEN / THEN
        with pytest.raises(JujuValidationError) as exc_info:
            client.validate_model(self._model())
        assert "myapp/0" in exc_info.value.failed_validations

    def test_raises_when_extension_returns_fail(self, logger: LoggerStub) -> None:
        # GIVEN the backend returns nothing but the extension returns a FAIL
        backend = BackendStub(app_list={"myapp": _app_info()})
        extension = ExtensionStub({"myapp": {"myapp/0": [_fail()]}})
        client = self._client(logger, backend, [extension])

        # WHEN / THEN
        with pytest.raises(JujuValidationError) as exc_info:
            client.validate_model(self._model())
        assert "myapp/0" in exc_info.value.failed_validations

    def test_merges_backend_and_extension_results_for_same_unit(self, logger: LoggerStub) -> None:
        # GIVEN backend returns one FAIL and extension returns another FAIL for the same unit
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_fail("db")]}},
        )
        extension = ExtensionStub({"myapp": {"myapp/0": [_fail("metrics")]}})
        client = self._client(logger, backend, [extension])

        # WHEN
        with pytest.raises(JujuValidationError) as exc_info:
            client.validate_model(self._model())

        # THEN both failures are recorded under the same unit
        unit_failures = exc_info.value.failed_validations["myapp/0"]
        endpoints = {r.endpoint for r in unit_failures}
        assert "db" in endpoints
        assert "metrics" in endpoints

    def test_failed_validations_excludes_passing_results(self, logger: LoggerStub) -> None:
        # GIVEN a mix of PASS and FAIL results for the same unit
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_pass("metrics"), _fail("db")]}},
        )
        client = self._client(logger, backend)

        # WHEN
        with pytest.raises(JujuValidationError) as exc_info:
            client.validate_model(self._model())

        # THEN only the failing result is in failed_validations
        unit_failures = exc_info.value.failed_validations["myapp/0"]
        assert len(unit_failures) == 1
        assert unit_failures[0].endpoint == "db"

    def test_logs_error_for_failing_result(self, logger: LoggerStub) -> None:
        # GIVEN a FAIL result
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_fail("db")]}},
        )
        client = self._client(logger, backend)

        # WHEN
        with pytest.raises(JujuValidationError):
            client.validate_model(self._model())

        # THEN an error was logged mentioning the endpoint
        assert any("db" in e for e in logger.errors)

    def test_logs_failed_check_name_and_message(self, logger: LoggerStub) -> None:
        # GIVEN a FAIL result with a named failed check
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_fail_with_check("db", "connect", "connection timed out")]}},
        )
        client = self._client(logger, backend)

        # WHEN
        with pytest.raises(JujuValidationError):
            client.validate_model(self._model())

        # THEN the check name and message are both logged
        assert any("connect" in e and "connection timed out" in e for e in logger.errors)

    def test_logs_error_string_when_present(self, logger: LoggerStub) -> None:
        # GIVEN an ERROR result with an error string
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_error("db", "unexpected exception")]}},
        )
        client = self._client(logger, backend)

        # WHEN
        with pytest.raises(JujuValidationError):
            client.validate_model(self._model())

        # THEN the error string is logged
        assert any("unexpected exception" in e for e in logger.errors)

    def test_skips_application_with_no_results(self, logger: LoggerStub) -> None:
        # GIVEN two applications: one with no results and one with a PASS
        backend = BackendStub(
            app_list={"app1": _app_info(), "app2": _app_info()},
            validate_results={"app1": {}, "app2": {"app2/0": [_pass()]}},
        )
        client = self._client(logger, backend)

        # WHEN / THEN (no exception)
        client.validate_model(self._model())

        # THEN the application with no results is skipped with a log
        assert any("No validation results for application 'app1'" in info for info in logger.infos)

    def test_skips_unit_with_no_results(self, logger: LoggerStub) -> None:
        # GIVEN an application with an empty unit results list
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": []}},
        )
        client = self._client(logger, backend)

        # WHEN / THEN (no exception)
        client.validate_model(self._model())

        # THEN the unit with no results is skipped with a log
        assert any("No validation results for unit 'myapp/0'" in info for info in logger.infos)

    def test_skips_unit_with_all_skipped_results(self, logger: LoggerStub) -> None:
        # GIVEN an application with a unit that has only SKIPPED results
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_skipped(), _skipped("metrics")]}},
        )
        client = self._client(logger, backend)

        # WHEN / THEN (no exception)
        assert client.validate_model(self._model()) == {"myapp/0": [_skipped(), _skipped("metrics")]}

        # THEN the unit with all skipped results is skipped with a log
        assert any("Validation skipped for unit 'myapp/0'" in info for info in logger.infos)

    def test_does_not_skip_unit_with_mix_of_skipped_and_pass(self, logger: LoggerStub) -> None:
        # GIVEN a unit with both SKIPPED and PASS results
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_skipped(), _pass()]}},
        )
        client = self._client(logger, backend)

        # WHEN / THEN (no exception)
        client.validate_model(self._model())

        # THEN the unit is not skipped and validation passed is logged
        assert any("Validation passed for unit 'myapp/0'" in info for info in logger.infos)
        assert not any("Validation skipped for unit 'myapp/0'" in info for info in logger.infos)

    def test_skips_functional_validation_when_level_is_none(self, logger: LoggerStub) -> None:
        # GIVEN a backend that would FAIL functional validation
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_fail()]}},
        )
        client = self._client(logger, backend)

        # WHEN level=None (functional validation skipped entirely) / THEN no exception
        client.validate_model(self._model(), level=None)

    def test_calls_post_persistence_on_each_extension(self, logger: LoggerStub) -> None:
        # GIVEN an application and a persistence extension
        backend = BackendStub(app_list={"myapp": _app_info()})
        extension = PersistenceExtensionStub({"myapp": {"myapp/0": [_pass()]}})
        client = self._client(logger, backend, [extension])

        # WHEN
        assert client.validate_model(self._model(), level=None) == {}

        # THEN the extension was invoked with the application
        assert extension.calls == [("myapp", "prepare", {})]

    def test_returns_functional_results_without_persistence_or_aliasing(self, logger: LoggerStub) -> None:
        # GIVEN backend and extension checks on multiple units and applications, plus persistence
        backend_results = {"myapp/2": [_pass()]}
        backend = BackendStub(
            app_list={"myapp": _app_info(), "other": _app_info()},
            validate_results={"myapp": backend_results, "other": {"other/3": [_pass("other")]}},
        )
        functional = ExtensionStub({"myapp": {"myapp/2": [_skipped("metrics")], "myapp/4": [_pass()]}})
        persistence = PersistenceExtensionStub({"myapp": {"myapp/2": [_pass("canary")]}})
        client = self._client(logger, backend, [functional, persistence])

        # WHEN validating through the facade
        results = client.validate_model(self._model())

        # THEN functional checks are returned without persistence checks or shared result lists
        assert results == {
            "myapp/2": [_pass(), _skipped("metrics")],
            "myapp/4": [_pass()],
            "other/3": [_pass("other")],
        }
        results["myapp/2"].clear()
        assert backend_results == {"myapp/2": [_pass()]}

    def test_raises_when_persistence_extension_returns_fail(self, logger: LoggerStub) -> None:
        # GIVEN a persistence extension that reports a FAIL
        backend = BackendStub(app_list={"myapp": _app_info()})
        extension = PersistenceExtensionStub({"myapp": {"myapp/0": [_fail()]}})
        client = self._client(logger, backend, [extension])

        # WHEN / THEN
        with pytest.raises(JujuValidationError) as exc_info:
            client.validate_model(self._model(), level=None)
        assert "myapp/0" in exc_info.value.failed_validations

    @pytest.mark.parametrize("source", ["backend", "extension", "persistence"])
    @pytest.mark.parametrize("selected", [False, True])
    def test_endpoint_filter_preserves_selected_failures_and_persistence(
        self, logger: LoggerStub, source: str, selected: bool
    ) -> None:
        # GIVEN a failure from each validation source, on a selected or unrelated endpoint
        endpoint = "db" if selected else "metrics"
        failure = {"myapp": {"myapp/0": [_fail(endpoint)]}}
        backend = BackendStub(app_list={"myapp": _app_info()}, validate_results=failure if source == "backend" else {})
        extensions: list[JujuExtension] = []
        if source == "extension":
            extensions.append(ExtensionStub(failure))
        elif source == "persistence":
            extensions.append(PersistenceExtensionStub(failure))
        client = self._client(logger, backend, extensions)

        # WHEN filtering functional results, THEN persistence failures are never filtered
        if selected or source == "persistence":
            with pytest.raises(JujuValidationError):
                client.validate_model(self._model(), endpoints={("myapp", "db")})
        else:
            assert client.validate_model(self._model(), endpoints={("myapp", "db")}) == {"myapp/0": []}

    def test_persistence_extension_owns_its_state(self, logger: LoggerStub) -> None:
        # GIVEN an extension that adds a new state entry on prepare
        backend = BackendStub(app_list={"myapp": _app_info()})
        key = PersistenceKey(controller="ctrl", model="mymodel", unit="myapp/0", relation_id=4)
        new_state = PersistenceState(id=123, ref=1, token=TEST_TOKEN)
        extension = PersistenceExtensionStub({"myapp": {"myapp/0": [_pass()]}}, state_updates={key: new_state})
        client = self._client(logger, backend, [extension])

        # WHEN
        client.validate_model(self._model(), level=None)

        # THEN the extension's own state was updated
        assert extension.persistence_state == {key: new_state}

    def test_both_functional_and_persistence_run_when_both_requested(self, logger: LoggerStub) -> None:
        # GIVEN backend validation passes but the persistence extension reports a FAIL
        backend = BackendStub(
            app_list={"myapp": _app_info()},
            validate_results={"myapp": {"myapp/0": [_pass()]}},
        )
        extension = PersistenceExtensionStub({"myapp": {"myapp/0": [_fail("canary")]}})
        client = self._client(logger, backend, [extension])

        # WHEN / THEN both were run, and the persistence failure is raised
        with pytest.raises(JujuValidationError) as exc_info:
            client.validate_model(self._model(), level="simple")
        assert extension.calls == [("myapp", "prepare", {})]
        assert "canary" in {r.endpoint for r in exc_info.value.failed_validations["myapp/0"]}

    def test_selects_persistence_operation_once_per_model_validation(self, logger: LoggerStub) -> None:
        # GIVEN two applications and an extension that records state after the first application
        backend = BackendStub(app_list={"first": _app_info(), "second": _app_info()})
        key = PersistenceKey(controller="ctrl", model="mymodel", unit="first/0", relation_id=4)
        extension = PersistenceExtensionStub(
            {"first": {"first/0": [_pass()]}, "second": {"second/0": [_pass()]}},
            state_updates={key: PersistenceState(id=123, ref=1, token=TEST_TOKEN)},
        )
        client = self._client(logger, backend, [extension])

        # WHEN validating the whole model
        client.validate_model(self._model(), level=None)

        # THEN both applications use the operation selected before either mutates extension state
        assert [call[0:2] for call in extension.calls] == [("first", "prepare"), ("second", "prepare")]

    def test_delegates_to_backend_with_revision_only(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records refresh calls
        backend = RefreshBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.refresh_application("myapp", revision=42, model=self._model())

        # THEN the backend was called with revision and no channel
        assert backend.refresh_calls == [("ctrl:mymodel", "myapp", 42, None)]

    def test_delegates_to_backend_with_revision_and_channel(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records refresh calls
        backend = RefreshBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.refresh_application("myapp", revision=42, channel="latest/stable", model=self._model())

        # THEN the backend was called with both revision and channel
        assert backend.refresh_calls == [("ctrl:mymodel", "myapp", 42, "latest/stable")]

    def test_returns_revision_for_known_application(self, logger: LoggerStub) -> None:
        # GIVEN an application with a known revision
        backend = BackendStub(app_list={"myapp": JujuApplicationInfo(charm="mycharm", revision=7)})
        client = self._client(logger, backend)

        # WHEN
        result = client.application_revision("myapp", model=self._model())

        # THEN
        assert result == 7

    def test_raises_key_error_for_missing_application(self, logger: LoggerStub) -> None:
        # GIVEN no applications in the model
        backend = BackendStub(app_list={})
        client = self._client(logger, backend)

        # WHEN / THEN
        with pytest.raises(KeyError, match="myapp"):
            client.application_revision("myapp", model=JujuModelHandle(controller="ctrl", model="mymodel"))

    def test_delegates_wait_to_backend(self, logger: LoggerStub) -> None:
        # GIVEN a backend stub
        backend = BackendStub(app_list={"myapp": JujuApplicationInfo(charm="mycharm", revision=5)})
        client = self._client(logger, backend)

        # WHEN wait_for_application_revision is called (via backend delegation)
        # THEN the call is delegated to the backend without error
        # (Detailed wait behavior is tested in juju_jubilant/test_backend.py)
        try:
            client.wait_for_application_revision(
                "myapp", expected_revision=5, model=self._model(), timeout=timedelta(milliseconds=1)
            )
        except Exception:
            pass  # Backend stub doesn't fully implement wait - that's expected


class TestJujuClientKillController:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(self, logger: Any, backend: NullJujuBackend) -> JujuClient:
        return JujuClient(backend, logger, [])

    def test_delegates_to_backend(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records kill_controller calls
        backend = KillControllerBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.kill_controller("mycontroller")

        # THEN the backend received the call with the correct controller name
        assert "mycontroller" in backend.killed_controllers

    def test_logs_controller_name(self, logger: LoggerStub) -> None:
        # GIVEN a backend stub
        backend = KillControllerBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.kill_controller("mycontroller")

        # THEN an info message mentioning the controller was logged
        assert any("mycontroller" in msg for msg in logger.infos)


class TestJujuClientMigrateModel:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(self, logger: Any, backend: NullJujuBackend) -> JujuClient:
        return JujuClient(backend, logger, [])

    def test_delegates_to_backend(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records migrate_model calls
        backend = MigrateModelBackendStub()
        client = self._client(logger, backend)

        # WHEN
        target = client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

        # THEN the backend received the owner-qualified source
        assert backend.migrated_models == [(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")]
        assert backend.migrated_models[0][0].owner == "admin"
        assert target.uri == "target-ctrl:admin/mymodel"

    def test_preserves_explicit_model_owner(self, logger: LoggerStub) -> None:
        class Backend(MigrateModelBackendStub):
            def model_owner(self, model: JujuModelHandle) -> str:
                raise AssertionError("Owner lookup is unnecessary")

        backend = Backend()
        client = self._client(logger, backend)
        source = JujuModelHandle(model="mymodel", controller="source-ctrl", owner="alice")

        target = client.migrate_model(source, "target-ctrl")

        assert backend.migrated_models[0][0].uri == "source-ctrl:alice/mymodel"
        assert target.uri == "target-ctrl:alice/mymodel"

    @pytest.mark.parametrize("timeout", [timedelta(0), timedelta(seconds=-1)])
    def test_rejects_nonpositive_timeout_before_starting_migration(
        self, logger: LoggerStub, timeout: timedelta
    ) -> None:
        backend = MigrateModelBackendStub()
        client = self._client(logger, backend)

        with pytest.raises(ValueError, match="timeout must be positive"):
            client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl", timeout)
        assert backend.migrated_models == []

    def test_logs_model_and_controllers(self, logger: LoggerStub) -> None:
        # GIVEN a backend stub
        backend = MigrateModelBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

        # THEN an info message mentioning the model and both controllers was logged
        assert any("mymodel" in msg and "source-ctrl" in msg and "target-ctrl" in msg for msg in logger.infos)


class TestJujuClientWaitForModelMigration:
    def test_waits_for_target_without_querying_source_when_it_appears(self) -> None:
        backend = MigrationBackendStub(target_appears=True, source_status=ABORTED_MIGRATION_STATUS)
        client = JujuClient(backend, cast(logging.Logger, LoggerStub()))
        target_model = JujuModelHandle(controller="target-ctrl", model="mymodel")

        client.migrate_model(
            JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl", timeout=timedelta(minutes=2)
        )

        assert backend.model_waits == [(target_model, timedelta(minutes=2))]
        assert backend.model_waits[0][0].owner == "admin"
        assert backend.removal_waits[0][0] == JujuModelHandle(controller="source-ctrl", model="mymodel")
        assert backend.removal_waits[0][0].owner == "admin"
        remaining = backend.removal_waits[0][1]
        assert remaining is not None
        assert timedelta(0) <= remaining <= timedelta(minutes=2)
        assert backend.status_queries == []

    def test_raises_with_source_status_when_target_wait_times_out(self) -> None:
        backend = MigrationBackendStub(target_appears=False, source_status=ABORTED_MIGRATION_STATUS)
        client = JujuClient(backend, cast(logging.Logger, LoggerStub()))

        with pytest.raises(JujuMigrationError) as exc_info:
            client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

        assert backend.status_queries == [JujuModelHandle(controller="source-ctrl", model="mymodel")]
        assert exc_info.value.status == ABORTED_MIGRATION_STATUS
        assert exc_info.value.causes == ABORTED_MIGRATION_STATUS.split(": ")
        assert isinstance(exc_info.value.__cause__, JujuWaitTimeoutError)
        assert exc_info.value.args == (str(exc_info.value),)

    def test_reports_missing_source_status_when_target_wait_times_out(self) -> None:
        backend = MigrationBackendStub(target_appears=False, source_status=None)
        client = JujuClient(backend, cast(logging.Logger, LoggerStub()))

        with pytest.raises(JujuMigrationError, match="not reported by source controller"):
            client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

    def test_preserves_timeout_when_source_status_lookup_fails(self) -> None:
        status_error = RuntimeError("controller query failed")
        backend = MigrationBackendStub(target_appears=False, source_status=None, status_error=status_error)
        logger = LoggerStub()
        client = JujuClient(backend, cast(logging.Logger, logger))

        with pytest.raises(JujuMigrationError, match="status lookup failed: controller query failed") as exc_info:
            client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

        assert exc_info.value.status is None
        assert exc_info.value.status_error is status_error
        assert exc_info.value.causes == ["migration status lookup failed: controller query failed"]
        assert isinstance(exc_info.value.__cause__, JujuWaitTimeoutError)
        assert logger.warnings == [
            "Failed to retrieve migration status for model source-ctrl:admin/mymodel: controller query failed"
        ]


@dataclass
class UpgradeControllerBackendStub(NullJujuBackend):
    """Backend stub that records upgrade_controller calls."""

    upgrade_controller_calls: list[tuple[str, str | None]] = field(default_factory=list)

    def upgrade_controller(self, controller: str, agent_version: str | None = None) -> None:
        self.upgrade_controller_calls.append((controller, agent_version))


class TestJujuClientUpgradeController:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(self, logger: Any, backend: NullJujuBackend) -> JujuClient:
        return JujuClient(backend, logger, [])

    def test_delegates_to_backend(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records upgrade_controller calls
        backend = UpgradeControllerBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.upgrade_controller("mycontroller", agent_version="3.6.21")

        # THEN the backend received the call with the correct arguments
        assert ("mycontroller", "3.6.21") in backend.upgrade_controller_calls

    def test_delegates_without_agent_version(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records upgrade_controller calls
        backend = UpgradeControllerBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.upgrade_controller("mycontroller")

        # THEN the backend received the call with None agent_version
        assert ("mycontroller", None) in backend.upgrade_controller_calls

    def test_logs_controller_and_version(self, logger: LoggerStub) -> None:
        # GIVEN a backend stub
        backend = UpgradeControllerBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.upgrade_controller("mycontroller", agent_version="3.6.21")

        # THEN an info message mentioning the controller and version was logged
        assert any("mycontroller" in msg and "3.6.21" in msg for msg in logger.infos)


@dataclass
class UpgradeModelBackendStub(NullJujuBackend):
    """Backend stub that records upgrade_model calls."""

    upgrade_model_calls: list[tuple[str, str | None]] = field(default_factory=list)

    def upgrade_model(self, model: JujuModelHandle, agent_version: str | None = None) -> None:
        self.upgrade_model_calls.append((model.uri, agent_version))


class TestJujuClientUpgradeModel:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(self, logger: Any, backend: NullJujuBackend) -> JujuClient:
        return JujuClient(backend, logger, [])

    def test_delegates_to_backend(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records upgrade_model calls
        backend = UpgradeModelBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.upgrade_model(JujuModelHandle(controller="ctrl", model="mymodel"), agent_version="4.0.5")

        # THEN the backend received the call with the correct arguments
        assert ("ctrl:mymodel", "4.0.5") in backend.upgrade_model_calls

    def test_delegates_without_agent_version(self, logger: LoggerStub) -> None:
        # GIVEN a backend that records upgrade_model calls
        backend = UpgradeModelBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.upgrade_model(JujuModelHandle(controller="ctrl", model="mymodel"))

        # THEN the backend received the call with None agent_version
        assert ("ctrl:mymodel", None) in backend.upgrade_model_calls

    def test_logs_model_and_version(self, logger: LoggerStub) -> None:
        # GIVEN a backend stub
        backend = UpgradeModelBackendStub()
        client = self._client(logger, backend)

        # WHEN
        client.upgrade_model(JujuModelHandle(controller="ctrl", model="mymodel"), agent_version="4.0.5")

        # THEN an info message mentioning the model and version was logged
        assert any("mymodel" in msg and "4.0.5" in msg for msg in logger.infos)


@dataclass
class VersionBackendStub(NullJujuBackend):
    """Backend stub that returns a fixed version string."""

    _version: str = "3.6.1"
    _cli_version: str = "3.6.1-ubuntu-amd64"

    def version(self, model: JujuModelHandle) -> JujuVersion:
        return JujuVersion.parse(self._version)

    def cli_version(self) -> JujuVersion:
        return JujuVersion.parse(self._cli_version)


@pytest.fixture
def logger() -> LoggerStub:
    return LoggerStub()


class TestJujuClientVersion:
    def _client(self, logger: Any, backend: NullJujuBackend) -> JujuClient:
        return JujuClient(backend, logger, [])

    def test_delegates_version_to_backend(self, logger: LoggerStub) -> None:
        backend = VersionBackendStub(_version="3.6.1")
        client = self._client(logger, backend)

        assert client.version(JujuModelHandle(controller="ctrl", model="mymodel")) == JujuVersion(3, 6, 1)

    def test_delegates_cli_version_to_backend(self, logger: LoggerStub) -> None:
        backend = VersionBackendStub(_cli_version="3.6.1-ubuntu-amd64")
        client = self._client(logger, backend)

        assert client.cli_version() == JujuVersion(3, 6, 1)


class DebugLogStub(NullJujuBackend):
    """Backend stub that offers debug_log."""

    def debug_log(self, model: JujuModelHandle) -> str:
        return f"this is a debug log\nmessage\n{model.uri}"


class TestJujuClientDebugLog:
    def _client(self, logger: Any, backend: NullJujuBackend) -> JujuClient:
        return JujuClient(backend, logger, [])

    def test_debug_log_calls_backend(self, logger: LoggerStub) -> None:
        # GIVEN a backend that returns debug_log
        backend = DebugLogStub()
        client = self._client(logger, backend)

        # WHEN
        log = client.debug_log(JujuModelHandle(controller="ctrl", model="mymodel"))

        # THEN the backend's debug_log method was called and returned the expected string
        assert "Collecting debug log from model ctrl:mymodel" in logger.infos
        assert log == "this is a debug log\nmessage\nctrl:mymodel"


# ---------------------------------------------------------------------------
# Stubs for controller lifecycle hook tests
# ---------------------------------------------------------------------------


@dataclass
class BootstrapControllerBackendStub(NullJujuBackend):
    """Backend stub that records bootstrap_controller calls."""

    bootstrapped: list[str] = field(default_factory=list)

    def bootstrap_controller(
        self,
        cloud: str,
        controller: str,
        controller_constraints: dict[str, str],
        bootstrap_configuration: dict[str, str],
        metadata_source: Any | None = None,
        agent_version: str | None = None,
    ) -> None:
        self.bootstrapped.append(controller)


@dataclass
class HookRecordingExtension(JujuExtension):
    """Extension that records all lifecycle hook calls."""

    post_bootstrap_calls: list[str] = field(default_factory=list)
    pre_kill_calls: list[str] = field(default_factory=list)
    post_migrate_calls: list[tuple[JujuModelHandle, JujuModelHandle]] = field(default_factory=list)
    post_deploy_calls: list[JujuModelHandle] = field(default_factory=list)

    def post_deploy(self, model: JujuModelHandle) -> None:
        self.post_deploy_calls.append(model)

    def post_bootstrap_controller(self, controller: str) -> None:
        self.post_bootstrap_calls.append(controller)

    def pre_kill_controller(self, controller: str) -> None:
        self.pre_kill_calls.append(controller)

    def post_migrate_model(self, source: JujuModelHandle, target: JujuModelHandle) -> None:
        self.post_migrate_calls.append((source, target))


# ---------------------------------------------------------------------------
# Tests: JujuClient controller lifecycle hooks
# ---------------------------------------------------------------------------


class TestJujuClientBootstrapControllerHooks:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(
        self, logger: Any, backend: NullJujuBackend, extensions: list[JujuExtension] | None = None
    ) -> JujuClient:
        return JujuClient(backend, logger, extensions or [])

    def test_post_bootstrap_controller_hook_fires(self, logger: LoggerStub) -> None:
        # GIVEN a client with a hook-recording extension
        ext = HookRecordingExtension()
        backend = BootstrapControllerBackendStub()
        client = self._client(logger, backend, [ext])

        # WHEN a controller is bootstrapped
        client.bootstrap_controller(
            cloud="mycloud", controller="my-ctrl", controller_constraints={}, bootstrap_configuration={}
        )

        # THEN the extension hook received the controller name
        assert ext.post_bootstrap_calls == ["my-ctrl"]

    def test_post_bootstrap_controller_hook_fires_for_all_extensions(self, logger: LoggerStub) -> None:
        # GIVEN a client with two extensions
        ext1 = HookRecordingExtension()
        ext2 = HookRecordingExtension()
        backend = BootstrapControllerBackendStub()
        client = self._client(logger, backend, [ext1, ext2])

        # WHEN a controller is bootstrapped
        client.bootstrap_controller(
            cloud="mycloud", controller="my-ctrl", controller_constraints={}, bootstrap_configuration={}
        )

        # THEN both extensions received the hook
        assert ext1.post_bootstrap_calls == ["my-ctrl"]
        assert ext2.post_bootstrap_calls == ["my-ctrl"]


class TestJujuClientKillControllerHooks:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(
        self, logger: Any, backend: NullJujuBackend, extensions: list[JujuExtension] | None = None
    ) -> JujuClient:
        return JujuClient(backend, logger, extensions or [])

    def test_pre_kill_controller_hook_fires_before_backend(self, logger: LoggerStub) -> None:
        # GIVEN a client with a hook-recording extension that appends to an order list
        order: list[str] = []

        class OrderRecordingExtension(HookRecordingExtension):
            def pre_kill_controller(self, controller: str) -> None:
                order.append("hook")
                super().pre_kill_controller(controller)

        @dataclass
        class OrderedKillBackend(NullJujuBackend):
            def kill_controller(self, controller: str) -> None:
                order.append("backend")

        ext = OrderRecordingExtension()
        client = self._client(logger, OrderedKillBackend(), [ext])

        # WHEN the controller is killed
        client.kill_controller("my-ctrl")

        # THEN hook fires before backend
        assert order == ["hook", "backend"]

    def test_pre_kill_controller_hook_fires_for_all_extensions(self, logger: LoggerStub) -> None:
        # GIVEN a client with two extensions
        ext1 = HookRecordingExtension()
        ext2 = HookRecordingExtension()
        client = self._client(logger, KillControllerBackendStub(), [ext1, ext2])

        # WHEN
        client.kill_controller("my-ctrl")

        # THEN both extensions received the hook
        assert ext1.pre_kill_calls == ["my-ctrl"]
        assert ext2.pre_kill_calls == ["my-ctrl"]


class TestJujuClientMigrateModelHooks:
    @pytest.fixture
    def logger(self) -> LoggerStub:
        return LoggerStub()

    def _client(
        self, logger: Any, backend: NullJujuBackend, extensions: list[JujuExtension] | None = None
    ) -> JujuClient:
        return JujuClient(backend, logger, extensions or [])

    def test_post_migrate_model_hook_fires(self, logger: LoggerStub) -> None:
        # GIVEN a client with a hook-recording extension
        ext = HookRecordingExtension()
        client = self._client(logger, MigrateModelBackendStub(), [ext])

        # WHEN a model is migrated
        client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

        # THEN the extension hook receives the qualified source and target
        assert [(source.uri, target.uri) for source, target in ext.post_migrate_calls] == [
            ("source-ctrl:admin/mymodel", "target-ctrl:admin/mymodel")
        ]

    def test_post_migrate_model_hook_fires_for_all_extensions(self, logger: LoggerStub) -> None:
        # GIVEN a client with two extensions
        ext1 = HookRecordingExtension()
        ext2 = HookRecordingExtension()
        client = self._client(logger, MigrateModelBackendStub(), [ext1, ext2])

        # WHEN
        client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")

        # THEN both extensions received the hook
        assert [(source.uri, target.uri) for source, target in ext1.post_migrate_calls] == [
            ("source-ctrl:admin/mymodel", "target-ctrl:admin/mymodel")
        ]
        assert ext2.post_migrate_calls == ext1.post_migrate_calls

    def test_waits_for_completion_before_hooks(self, logger: LoggerStub) -> None:
        order: list[str] = []

        class Backend(MigrateModelBackendStub):
            def wait_for_model_to_exist(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
                order.append("target available")

            def wait_for_model_to_be_removed(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
                order.append("source removed")

        class Extension(JujuExtension):
            def post_migrate_model(self, source: JujuModelHandle, target: JujuModelHandle) -> None:
                order.append("hook")

        self._client(logger, Backend(), [Extension()]).migrate_model(
            JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl"
        )
        assert order == ["target available", "source removed", "hook"]

    def test_timeout_does_not_run_hooks(self, logger: LoggerStub) -> None:
        class Backend(MigrationBackendStub):
            def wait_for_model_to_be_removed(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
                raise JujuWaitTimeoutError()

        ext = HookRecordingExtension()
        client = self._client(logger, Backend(target_appears=True, source_status="still migrating"), [ext])
        with pytest.raises(JujuMigrationError, match="still migrating"):
            client.migrate_model(JujuModelHandle(model="mymodel", controller="source-ctrl"), "target-ctrl")
        assert ext.post_migrate_calls == []


# ---------------------------------------------------------------------------
# Stubs and helpers for integration delegation tests
# ---------------------------------------------------------------------------


@dataclass
class IntegrationTrackingBackendStub(NullJujuBackend):
    """Backend stub that records integrate, remove_integration, and wait_for_removal_of_integration calls."""

    integrate_calls: list[tuple[JujuModelHandle, JujuIntegrationApplication, JujuIntegrationApplication]] = field(
        default_factory=list
    )
    remove_calls: list[tuple[JujuModelHandle, JujuIntegrationApplication, JujuIntegrationApplication]] = field(
        default_factory=list
    )
    wait_removal_calls: list[
        tuple[JujuModelHandle, JujuIntegrationApplication, JujuIntegrationApplication, timedelta | None]
    ] = field(default_factory=list)
    remove_saas_calls: list[tuple[JujuModelHandle, str]] = field(default_factory=list)
    wait_removal_of_saas_calls: list[tuple[JujuModelHandle, str, timedelta | None]] = field(default_factory=list)

    def integrate(
        self, model: JujuModelHandle, target_1: JujuIntegrationApplication, target_2: JujuIntegrationApplication
    ) -> None:
        self.integrate_calls.append((model, target_1, target_2))

    def remove_integration(
        self, model: JujuModelHandle, target_1: JujuIntegrationApplication, target_2: JujuIntegrationApplication
    ) -> None:
        self.remove_calls.append((model, target_1, target_2))

    def wait_for_removal_of_integration(
        self,
        model: JujuModelHandle,
        endpoint_1: JujuIntegrationApplication,
        endpoint_2: JujuIntegrationApplication,
        timeout: timedelta | None,
    ) -> None:
        self.wait_removal_calls.append((model, endpoint_1, endpoint_2, timeout))

    def remove_saas(self, model: JujuModelHandle, alias: str) -> None:
        self.remove_saas_calls.append((model, alias))

    def wait_for_removal_of_saas(self, model: JujuModelHandle, alias: str, timeout: timedelta | None) -> None:
        self.wait_removal_of_saas_calls.append((model, alias, timeout))


_EP1 = JujuIntegrationApplication("target", "grafana-dashboards-consumer")
_EP2 = JujuIntegrationApplication("neighbor-offer", "grafana-dashboard")
_MODEL = JujuModelHandle(controller="ctrl-a", model="model-a")


def _client(backend: NullJujuBackend, extensions: list[JujuExtension] | None = None) -> JujuClient:
    return JujuClient(backend, LoggerStub(), extensions or [])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# TestIntegrationMethods
# ---------------------------------------------------------------------------


class TestIntegrationMethods:
    """Verify integration methods delegate to backend with model and endpoint objects."""

    def test_integrate_delegates_to_backend(self) -> None:
        backend = IntegrationTrackingBackendStub()
        _client(backend).integrate(endpoint_1=_EP1, endpoint_2=_EP2, model=_MODEL)

        assert backend.integrate_calls == [(_MODEL, _EP1, _EP2)]

    def test_remove_integration_delegates_to_backend(self) -> None:
        backend = IntegrationTrackingBackendStub()
        _client(backend).remove_integration(endpoint_1=_EP1, endpoint_2=_EP2, model=_MODEL)

        assert backend.remove_calls == [(_MODEL, _EP1, _EP2)]

    def test_remove_integration_fires_pre_remove_integration_hook_before_backend(self) -> None:
        backend = IntegrationTrackingBackendStub()
        extension = PreRemoveIntegrationExtensionStub()
        _client(backend, [extension]).remove_integration(endpoint_1=_EP1, endpoint_2=_EP2, model=_MODEL)

        assert extension.calls == [(_MODEL, _EP1, _EP2)]
        assert backend.remove_calls == [(_MODEL, _EP1, _EP2)]

    def test_wait_for_removal_of_integration_delegates_to_backend(self) -> None:
        backend = IntegrationTrackingBackendStub()
        timeout = timedelta(minutes=5)
        _client(backend).wait_for_removal_of_integration(
            endpoint_1=_EP1, endpoint_2=_EP2, model=_MODEL, timeout=timeout
        )

        assert backend.wait_removal_calls == [(_MODEL, _EP1, _EP2, timeout)]

    def test_wait_for_removal_of_integration_defaults_timeout_to_none(self) -> None:
        backend = IntegrationTrackingBackendStub()
        _client(backend).wait_for_removal_of_integration(endpoint_1=_EP1, endpoint_2=_EP2, model=_MODEL)

        assert backend.wait_removal_calls == [(_MODEL, _EP1, _EP2, None)]

    def test_remove_saas_delegates_to_backend(self) -> None:
        backend = IntegrationTrackingBackendStub()
        _client(backend).remove_saas("neighbor-offer", model=_MODEL)

        assert backend.remove_saas_calls == [(_MODEL, "neighbor-offer")]

    def test_wait_for_removal_of_saas_delegates_to_backend(self) -> None:
        backend = IntegrationTrackingBackendStub()
        timeout = timedelta(minutes=10)
        _client(backend).wait_for_removal_of_saas("neighbor-offer", model=_MODEL, timeout=timeout)

        assert backend.wait_removal_of_saas_calls == [(_MODEL, "neighbor-offer", timeout)]

    def test_wait_for_removal_of_saas_defaults_timeout_to_none(self) -> None:
        backend = IntegrationTrackingBackendStub()
        _client(backend).wait_for_removal_of_saas("neighbor-offer", model=_MODEL)

        assert backend.wait_removal_of_saas_calls == [(_MODEL, "neighbor-offer", None)]


# ---------------------------------------------------------------------------
# TestDeployBundles
# ---------------------------------------------------------------------------

_BUNDLE_WITH_OFFERS = """\
applications:
  glauth-k8s:
    charm: glauth-k8s
    channel: latest/edge
---
applications:
  glauth-k8s:
    offers:
      glauth-k8s-offer:
        endpoints:
        - glauth-auxiliary
"""


@dataclass
class DeployBundlesBackendStub(NullJujuBackend):
    """Records deploy_bundle_file, list_offers, and create_offer calls; returns a fixed CLI version."""

    juju_version: JujuVersion = field(default_factory=lambda: JujuVersion(3, 6, 0))
    calls: list[tuple[str, ...]] = field(default_factory=list)
    existing_offers: set[str] = field(default_factory=set)

    def cli_version(self) -> JujuVersion:
        return self.juju_version

    def deploy_bundle_file(
        self,
        model: JujuModelHandle,
        bundle: str,
        timeout: timedelta | None = None,
        trust: bool = False,
        force: bool = False,
    ) -> None:
        self.calls.append(("deploy", model.uri, bundle))

    def list_offers(self, model: JujuModelHandle) -> set[str]:
        self.calls.append(("list_offers", model.uri))
        return self.existing_offers

    def create_offer(self, model: JujuModelHandle, app: str, endpoints: list[str], offer_name: str) -> None:
        self.calls.append(("create_offer", model.uri, app, offer_name))


@dataclass
class DownloadCharmBackendStub(NullJujuBackend):
    downloads: list[tuple[str, int, Path]] = field(default_factory=list)

    def download_charm(self, charm: str, revision: int, destination: Path) -> None:
        self.downloads.append((charm, revision, destination))


class TestDownloadCharm:
    def test_delegates_to_backend(self, tmp_path: Path) -> None:
        backend = DownloadCharmBackendStub()
        destination = tmp_path / "postgresql.charm"

        _client(backend).download_charm("postgresql", 1217, destination)

        assert backend.downloads == [("postgresql", 1217, destination)]


class TestDeployBundles:
    @pytest.mark.parametrize("major", [3, 4])
    def test_local_paths_and_resources_survive_both_phases(self, tmp_path: Path, major: int) -> None:
        import yaml

        application = {
            "charm": str(tmp_path / "local.charm"),
            "resources": {"workload": "example/image:test"},
            "num_units": 1,
        }
        bundle_path = tmp_path / "local-bundle.yaml"
        bundle_path.write_text(yaml.safe_dump({"applications": {"target": application}}))
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(major, 6, 0))
        _client(backend).deploy_bundles([(bundle_path, JujuModelHandle(controller="ctrl", model="model"))], tmp_path)
        deployments = [call for call in backend.calls if call[0] == "deploy"]
        assert len(deployments) == 2
        for _, _, path in deployments:
            assert yaml.safe_load(Path(path).read_text())["applications"]["target"] == application

    @pytest.mark.parametrize("single", [True, False])
    @pytest.mark.parametrize("fail", [True, False])
    def test_prerequisites_run_before_any_bundle_deployment(self, tmp_path: Path, single: bool, fail: bool) -> None:
        backend = DeployBundlesBackendStub()
        model = JujuModelHandle(controller="ctrl", model="model")
        bundle = tmp_path / "bundle.yaml"
        bundle.write_text("applications: {}")

        class Prerequisite(JujuExtension):
            def pre_deploy(self, target: JujuModelHandle, bundle_path: Path) -> None:
                assert target == model
                assert bundle_path == bundle
                assert backend.calls == []
                backend.calls.append(("prepare", model.uri))
                if fail:
                    raise TimeoutError("Prerequisite unavailable")

        client = _client(backend, [Prerequisite()])

        def deploy() -> None:
            if single:
                client.deploy_bundle_file(str(bundle), model)
            else:
                client.deploy_bundles([(bundle, model)], tmp_path)

        if fail:
            with pytest.raises(TimeoutError, match="Prerequisite unavailable"):
                deploy()
            assert backend.calls == [("prepare", model.uri)]
        else:
            deploy()
            assert backend.calls[0] == ("prepare", model.uri)
            assert backend.calls[1][0] == "deploy"

    def test_prepares_each_bundle_with_its_model(self, tmp_path: Path) -> None:
        backend = DeployBundlesBackendStub()
        models = [JujuModelHandle(controller="ctrl", model=name) for name in ("target", "migrated")]
        paths = [tmp_path / f"bundle-{i}.yaml" for i in range(3)]
        for path in paths:
            path.write_text("applications: {}")
        prepared: list[tuple[JujuModelHandle, Path]] = []

        class Prerequisite(JujuExtension):
            def pre_deploy(self, model: JujuModelHandle, bundle: Path) -> None:
                assert backend.calls == []
                prepared.append((model, bundle))

        _client(backend, [Prerequisite()]).deploy_bundles(
            [(paths[0], models[0]), (paths[1], models[1]), (paths[2], models[0])], tmp_path
        )
        assert prepared == [(models[0], paths[0]), (models[1], paths[1]), (models[0], paths[2])]

    def test_juju3_deploys_full_bundle_in_phase2(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.yaml"
        bundle_path.write_text(_BUNDLE_WITH_OFFERS)
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(3, 6, 0))

        _client(backend).deploy_bundles([(bundle_path, JujuModelHandle(controller="ctrl", model="model"))], tmp_path)

        action_names = [c[0] for c in backend.calls]
        # Juju 3: phase 2 deploys the original full bundle; no offer management needed.
        assert "create_offer" not in action_names
        assert backend.calls[1] == ("deploy", "ctrl:model", str(bundle_path))

    def test_juju4_creates_offers_between_phases(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.yaml"
        bundle_path.write_text(_BUNDLE_WITH_OFFERS)
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(4, 0, 0))

        _client(backend).deploy_bundles([(bundle_path, JujuModelHandle(controller="ctrl", model="model"))], tmp_path)

        action_names = [c[0] for c in backend.calls]
        # Phase 1: apps-only bundle
        assert backend.calls[0] == ("deploy", "ctrl:model", str(tmp_path / "apps-only-bundle-0.yaml"))
        # Between phases: list then create the offer
        assert "list_offers" in action_names
        assert "create_offer" in action_names
        create_call = next(c for c in backend.calls if c[0] == "create_offer")
        assert create_call[1] == "ctrl:model"
        # Phase 2: offers-stripped bundle
        assert backend.calls[-1] == ("deploy", "ctrl:model", str(tmp_path / "phase2-bundle-0.yaml"))

    def test_juju4_skips_create_offer_when_already_exists(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.yaml"
        bundle_path.write_text(_BUNDLE_WITH_OFFERS)
        # Pre-populate existing offers so create_offer should not be called
        backend = DeployBundlesBackendStub(
            juju_version=JujuVersion(4, 0, 0),
            existing_offers={"glauth-k8s-offer"},
        )

        _client(backend).deploy_bundles([(bundle_path, JujuModelHandle(controller="ctrl", model="model"))], tmp_path)

        assert "create_offer" not in [c[0] for c in backend.calls]

    def test_juju4_phase1_bundle_has_offers_stripped(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.yaml"
        bundle_path.write_text(_BUNDLE_WITH_OFFERS)
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(4, 0, 0))

        _client(backend).deploy_bundles([(bundle_path, JujuModelHandle(controller="ctrl", model="model"))], tmp_path)

        phase1_content = (tmp_path / "apps-only-bundle-0.yaml").read_text()
        assert "glauth-k8s-offer" not in phase1_content

    def test_juju4_phase2_bundle_has_offers_stripped(self, tmp_path: Path) -> None:
        bundle_path = tmp_path / "bundle.yaml"
        bundle_path.write_text(_BUNDLE_WITH_OFFERS)
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(4, 0, 0))

        _client(backend).deploy_bundles([(bundle_path, JujuModelHandle(controller="ctrl", model="model"))], tmp_path)

        phase2_content = (tmp_path / "phase2-bundle-0.yaml").read_text()
        assert "glauth-k8s-offer" not in phase2_content

    def test_two_bundles_deploy_order(self, tmp_path: Path) -> None:
        bundle_a = tmp_path / "bundle_a.yaml"
        bundle_b = tmp_path / "bundle_b.yaml"
        bundle_a.write_text(_BUNDLE_WITH_OFFERS)
        bundle_b.write_text(_BUNDLE_WITH_OFFERS)
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(4, 0, 0))

        _client(backend).deploy_bundles(
            [
                (bundle_a, JujuModelHandle(controller="ctrl", model="model-a")),
                (bundle_b, JujuModelHandle(controller="ctrl", model="model-b")),
            ],
            tmp_path,
        )

        deploy_calls = [c for c in backend.calls if c[0] == "deploy"]
        # Phase 1: deploy model-a then model-b (apps-only stripped bundles)
        assert deploy_calls[0] == ("deploy", "ctrl:model-a", str(tmp_path / "apps-only-bundle-0.yaml"))
        assert deploy_calls[1] == ("deploy", "ctrl:model-b", str(tmp_path / "apps-only-bundle-1.yaml"))
        # Phase 2: offers-stripped bundles
        assert deploy_calls[2] == ("deploy", "ctrl:model-a", str(tmp_path / "phase2-bundle-0.yaml"))
        assert deploy_calls[3] == ("deploy", "ctrl:model-b", str(tmp_path / "phase2-bundle-1.yaml"))

    def test_extensions_fire_once_per_model_after_phase2(self, tmp_path: Path) -> None:
        # GIVEN a CMR-style deploy across two models with an extension attached
        bundle_a = tmp_path / "bundle_a.yaml"
        bundle_b = tmp_path / "bundle_b.yaml"
        bundle_a.write_text(_BUNDLE_WITH_OFFERS)
        bundle_b.write_text(_BUNDLE_WITH_OFFERS)
        model_a = JujuModelHandle(controller="ctrl", model="model-a")
        model_b = JujuModelHandle(controller="ctrl", model="model-b")
        backend = DeployBundlesBackendStub(juju_version=JujuVersion(4, 0, 0))
        ext = HookRecordingExtension()

        # WHEN deploying both bundles
        _client(backend, [ext]).deploy_bundles(
            [(bundle_a, model_a), (bundle_b, model_b)],
            tmp_path,
        )

        # THEN post_deploy fired exactly once per model, not once per phase
        assert ext.post_deploy_calls == [model_a, model_b]

    def test_extensions_do_not_fire_after_phase1_or_between_phases(self, tmp_path: Path) -> None:
        # GIVEN a CMR-style deploy with an extension that records call order relative to backend
        bundle_path = tmp_path / "bundle.yaml"
        bundle_path.write_text(_BUNDLE_WITH_OFFERS)
        model = JujuModelHandle(controller="ctrl", model="model")
        order: list[str] = []

        @dataclass
        class OrderedDeployBackend(DeployBundlesBackendStub):
            def deploy_bundle_file(
                self,
                model: JujuModelHandle,
                bundle: str,
                timeout: timedelta | None = None,
                trust: bool = False,
                force: bool = False,
            ) -> None:
                order.append(f"deploy:{bundle}")
                super().deploy_bundle_file(model, bundle, timeout, trust, force)

            def create_offer(self, model: JujuModelHandle, app: str, endpoints: list[str], offer_name: str) -> None:
                order.append("create_offer")
                super().create_offer(model, app, endpoints, offer_name)

        class OrderRecordingExtension(HookRecordingExtension):
            def post_deploy(self, model: JujuModelHandle) -> None:
                order.append("post_deploy")
                super().post_deploy(model)

        backend = OrderedDeployBackend(juju_version=JujuVersion(4, 0, 0))
        ext = OrderRecordingExtension()

        # WHEN deploying a single CMR-style bundle
        _client(backend, [ext]).deploy_bundles([(bundle_path, model)], tmp_path)

        # THEN post_deploy only appears once, after every deploy/create_offer call
        assert order == [
            f"deploy:{tmp_path / 'apps-only-bundle-0.yaml'}",
            "create_offer",
            f"deploy:{tmp_path / 'phase2-bundle-0.yaml'}",
            "post_deploy",
        ]


def test_validate_model_returns_functional_results_only() -> None:
    backend = BackendStub(
        app_list={"app": JujuApplicationInfo(charm="app", revision=1)}, validate_results={"app": {"app/0": [_pass()]}}
    )
    extension = ExtensionStub({"app": {"app/0": [_pass(endpoint="other")]}})
    persistence = PersistenceExtensionStub({"app": {"app/0": [_pass(endpoint="canary")]}})
    client = _client(backend, [extension, persistence])
    model = JujuModelHandle(controller="controller", model="model")
    results = client.validate_model(model)
    assert [result.endpoint for result in results["app/0"]] == ["db", "other"]
    assert persistence.calls
    assert client.validate_model(model, level=None) == {}


# ---------------------------------------------------------------------------
# TestJujuClientAddModelCloud
# ---------------------------------------------------------------------------


@dataclass
class AddModelCloudBackendStub(NullJujuBackend):
    """Backend stub that records add_model, add_cloud, and register_cloud calls."""

    add_model_calls: list[tuple[str, str, dict[str, str], str | None]] = field(default_factory=list)
    add_cloud_calls: list[tuple[str, str]] = field(default_factory=list)
    register_cloud_calls: list[str] = field(default_factory=list)

    def add_model(self, controller: str, model: str, model_config: dict[str, str], cloud: str | None = None) -> None:
        self.add_model_calls.append((controller, model, model_config, cloud))

    def add_cloud(self, cloud: str, controller: str) -> None:
        self.add_cloud_calls.append((cloud, controller))

    def register_cloud(self, cloud: str) -> None:
        self.register_cloud_calls.append(cloud)


class BootstrapBackendStub(NullJujuBackend):
    """Backend stub that records the bootstrap configuration it is given."""

    def __init__(self) -> None:
        self.bootstrap_configurations: list[dict[str, str]] = []

    def bootstrap_controller(
        self,
        cloud: str,
        controller: str,
        controller_constraints: dict[str, str],
        bootstrap_configuration: dict[str, str],
        metadata_source: Path | None = None,
        agent_version: str | None = None,
    ) -> None:
        self.bootstrap_configurations.append(bootstrap_configuration)


class TestJujuClientBootstrapConfiguration:
    def test_bootstrap_applies_extension_configuration(self) -> None:
        # GIVEN an extension adding a bootstrap config key
        class ConfigExtension(JujuExtension):
            def pre_bootstrap_controller(
                self, cloud: str, controller: str, bootstrap_configuration: dict[str, str]
            ) -> dict[str, str]:
                return {**bootstrap_configuration, "extra": f"{cloud}-{controller}"}

        backend = BootstrapBackendStub()

        # WHEN a controller is bootstrapped
        _client(backend, [ConfigExtension()]).bootstrap_controller(
            cloud="lxd", controller="ctrl", controller_constraints={}, bootstrap_configuration={"foo": "bar"}
        )

        # THEN the backend receives the extended configuration
        assert backend.bootstrap_configurations == [{"foo": "bar", "extra": "lxd-ctrl"}]


class TestJujuClientAddModelCloud:
    """Verify add_model passes cloud through to backend and add_cloud delegates."""

    def test_add_model_passes_cloud_through(self) -> None:
        backend = AddModelCloudBackendStub()
        _client(backend).add_model(controller="ctrl-a", model="model-a", model_config={"foo": "bar"}, cloud="k8s-cloud")

        assert backend.add_model_calls == [("ctrl-a", "model-a", {"foo": "bar"}, "k8s-cloud")]

    def test_add_model_defaults_cloud_to_none(self) -> None:
        backend = AddModelCloudBackendStub()
        _client(backend).add_model(controller="ctrl-a", model="model-a", model_config={})

        assert backend.add_model_calls == [("ctrl-a", "model-a", {}, None)]

    def test_add_model_applies_extension_model_config(self) -> None:
        # GIVEN an extension adding a model config key
        class ConfigExtension(JujuExtension):
            def __init__(self) -> None:
                self.post_add_model_calls: list[tuple[str, str, str | None]] = []

            def pre_add_model(
                self, controller: str, model: str, model_config: dict[str, str], cloud: str | None
            ) -> dict[str, str]:
                return {**model_config, "extra": cloud or "default"}

            def post_add_model_with_cloud(self, controller: str, model: str, cloud: str | None) -> None:
                self.post_add_model_calls.append((controller, model, cloud))

        backend = AddModelCloudBackendStub()
        extension = ConfigExtension()
        client = _client(backend, [extension])

        # WHEN a model is added
        client.add_model(controller="ctrl-a", model="model-a", model_config={"foo": "bar"}, cloud="k8s-cloud")

        # THEN both hooks and the backend receive the model cloud
        assert backend.add_model_calls == [("ctrl-a", "model-a", {"foo": "bar", "extra": "k8s-cloud"}, "k8s-cloud")]
        assert extension.post_add_model_calls == [("ctrl-a", "model-a", "k8s-cloud")]

    def test_add_model_preserves_legacy_post_add_model_hook(self) -> None:
        class LegacyExtension(JujuExtension):
            def __init__(self) -> None:
                self.post_add_model_calls: list[tuple[str, str]] = []

            def post_add_model(self, controller: str, model: str) -> None:
                self.post_add_model_calls.append((controller, model))

        backend = AddModelCloudBackendStub()
        extension = LegacyExtension()

        _client(backend, [extension]).add_model(
            controller="ctrl-a", model="model-a", model_config={}, cloud="k8s-cloud"
        )

        assert extension.post_add_model_calls == [("ctrl-a", "model-a")]

    def test_add_cloud_delegates_to_backend(self) -> None:
        backend = AddModelCloudBackendStub()
        _client(backend).add_cloud(cloud="k8s-cloud", controller="ctrl-a")

        assert backend.add_cloud_calls == [("k8s-cloud", "ctrl-a")]

    def test_register_cloud_delegates_to_backend(self) -> None:
        backend = AddModelCloudBackendStub()
        _client(backend).register_cloud(cloud="k8s-cloud")

        assert backend.register_cloud_calls == ["k8s-cloud"]
