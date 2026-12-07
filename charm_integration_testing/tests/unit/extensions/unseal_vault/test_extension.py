# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from datetime import timedelta

import pytest
from extensions.unseal_vault.extensions import GenericUnsealVaultJujuExtension, UnsealVaultK8sJujuExtension
from extensions.unseal_vault.vault_unsealer import VaultUnsealer
from juju import JujuClient, JujuMigrationError, JujuModelHandle, JujuWaitTimeoutError
from juju.extension import JujuExtension

from ..shared import NullJujuBackend

TEST_MODEL = JujuModelHandle(controller="test-controller", model="test-model")


class JujuBackendStub(NullJujuBackend):
    """Stub JujuBackend that records wait_for_model_to_exist calls."""

    def __init__(self) -> None:
        self.wait_calls: list[JujuModelHandle] = []
        self.fail_wait = False

    def migrate_model(self, model: JujuModelHandle, target_controller: str) -> None:
        pass

    def model_owner(self, model: JujuModelHandle) -> str:
        return "admin"

    def wait_for_model_to_exist(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
        self.wait_calls.append(model)
        if self.fail_wait:
            raise JujuWaitTimeoutError()

    def wait_for_model_to_be_removed(self, model: JujuModelHandle, timeout: timedelta | None) -> None:
        pass

    def model_migration_status(self, model: JujuModelHandle) -> str | None:
        assert model == JujuModelHandle(controller="source-ctrl", model="test-model")
        return "aborted: model has been removed"


class VaultUnsealerStub(VaultUnsealer):
    """Stub VaultUnsealer that records calls instead of touching Juju/Vault."""

    def __init__(self, juju: JujuBackendStub | None = None) -> None:
        self.calls: list[tuple[JujuModelHandle, bool]] = []
        self.juju = juju or JujuBackendStub()
        self.logger = logging.getLogger("test")

    def try_init_or_unseal_all_vaults(self, model: JujuModelHandle, authorize_charm: bool = True) -> None:
        self.calls.append((model, authorize_charm))


class TestGenericUnsealVaultJujuExtension:
    def test_post_deploy_initializes_and_authorizes(self) -> None:
        # GIVEN an extension wrapping a stub unsealer
        unsealer = VaultUnsealerStub()
        extension = GenericUnsealVaultJujuExtension(unsealer)

        # WHEN post_deploy is called
        extension.post_deploy(TEST_MODEL)

        # THEN the unsealer is invoked with authorization enabled
        assert unsealer.calls == [(TEST_MODEL, True)]

    @pytest.mark.parametrize("num", [3, None], ids=["scale-request", "unit-removal"])
    def test_post_scale_unseals_without_reauthorizing(self, num: int | None) -> None:
        # GIVEN an extension wrapping a stub unsealer
        unsealer = VaultUnsealerStub()
        extension = GenericUnsealVaultJujuExtension(unsealer)

        # WHEN post_scale is called
        extension.post_scale(TEST_MODEL, "vault", num)

        # THEN the unsealer is invoked without re-authorizing
        assert unsealer.calls == [(TEST_MODEL, False)]

    def test_post_migrate_model_reunseals_without_reauthorizing(self) -> None:
        # GIVEN an extension wrapping a stub unsealer, mimicking a model that just migrated
        juju_backend = JujuBackendStub()
        unsealer = VaultUnsealerStub(juju_backend)
        extension = GenericUnsealVaultJujuExtension(unsealer)

        # WHEN the client migrates the model
        client = JujuClient(juju_backend, logging.getLogger("test"), [extension])
        client.migrate_model(
            JujuModelHandle(model="test-model", controller="source-ctrl", owner="alice"), "target-ctrl"
        )

        # THEN Vault is unsealed on the target without re-authorizing the charm
        target_model = JujuModelHandle(controller="target-ctrl", model="test-model")
        assert juju_backend.wait_calls == [target_model]
        assert unsealer.calls == [(target_model, False)]
        assert unsealer.calls[0][0].uri == "target-ctrl:alice/test-model"

    def test_migration_timeout_reports_source_status_before_unsealing(self) -> None:
        juju_backend = JujuBackendStub()
        juju_backend.fail_wait = True
        unsealer = VaultUnsealerStub(juju_backend)
        client = JujuClient(juju_backend, logging.getLogger("test"), [GenericUnsealVaultJujuExtension(unsealer)])

        with pytest.raises(JujuMigrationError) as error:
            client.migrate_model(JujuModelHandle(model="test-model", controller="source-ctrl"), "target-ctrl")

        assert error.value.causes == ["aborted", "model has been removed"]
        assert isinstance(error.value.__cause__, JujuWaitTimeoutError)
        assert unsealer.calls == []


class TestUnsealVaultK8sJujuExtension:
    def _build_extension(self) -> tuple[UnsealVaultK8sJujuExtension, JujuBackendStub]:
        juju = JujuBackendStub()
        extension = UnsealVaultK8sJujuExtension(juju, logging.getLogger("test"))
        extension.vault_unsealer = VaultUnsealerStub(juju)
        return extension, juju

    def test_is_juju_extension(self) -> None:
        extension, _ = self._build_extension()

        assert isinstance(extension, JujuExtension)

    def test_inherited_juju_lifecycle_hooks_reuse_kubernetes_unsealer(self) -> None:
        extension, juju = self._build_extension()
        unsealer = extension.vault_unsealer
        assert isinstance(unsealer, VaultUnsealerStub)

        extension.post_deploy(TEST_MODEL)
        extension.post_scale(TEST_MODEL, "vault-k8s", 3)
        extension.post_restart_unit(TEST_MODEL, "vault-k8s/0")
        client = JujuClient(juju, logging.getLogger("test"), [extension])
        client.migrate_model(JujuModelHandle(model="test-model", controller="source-controller"), "target-controller")

        target_model = JujuModelHandle(controller="target-controller", model="test-model")
        assert unsealer.calls == [
            (TEST_MODEL, True),
            (TEST_MODEL, False),
            (TEST_MODEL, False),
            (target_model, False),
        ]
        assert juju.wait_calls == [target_model]

    def test_post_delete_pod_unseals_without_reauthorizing(self) -> None:
        extension, _ = self._build_extension()
        unsealer = extension.vault_unsealer
        assert isinstance(unsealer, VaultUnsealerStub)

        extension.post_delete_pod(TEST_MODEL, "vault-k8s-0")

        assert unsealer.calls == [(TEST_MODEL, False)]


def test_unit_restart_unseals_without_reauthorizing() -> None:
    unsealer = VaultUnsealerStub()
    extension = GenericUnsealVaultJujuExtension(unsealer)

    extension.post_restart_unit(TEST_MODEL, "vault/1")

    assert unsealer.calls == [(TEST_MODEL, False)]
