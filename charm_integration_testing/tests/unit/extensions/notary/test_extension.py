# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
import subprocess
from dataclasses import dataclass, field

import pytest
from extensions.notary.extension import (
    DUMMY_HTTPREQ_ENDPOINT,
    HTTPREQ_ENDPOINT_CONFIG_KEY,
    NOTARY_CHARM,
    NotaryExtension,
)
from juju import JujuModelHandle
from juju.backend import JujuSecretNotFoundError

from ..shared import JujuStub as JujuStubBase

TEST_MODEL: JujuModelHandle = JujuModelHandle(controller="test-controller", model="test-model")


@dataclass
class JujuStub(JujuStubBase):
    secrets: dict[str, dict[str, str]] = field(default_factory=dict)
    secrets_granted: list[tuple[str, str]] = field(default_factory=list)
    secrets_removed: list[str] = field(default_factory=list)
    next_secret_id: str = "new-secret-id"

    def add_secret(self, model: JujuModelHandle, name: str, values: dict[str, str]) -> str:
        self.secrets[name] = values
        return self.next_secret_id

    def grant_secret(self, model: JujuModelHandle, name_or_id: str, application: str) -> None:
        self.secrets_granted.append((name_or_id, application))

    def remove_secret(self, model: JujuModelHandle, name_or_id: str) -> None:
        self.secrets_removed.append(name_or_id)
        try:
            del self.secrets[name_or_id]
        except KeyError as err:
            raise JujuSecretNotFoundError(1, ["remove-secret", name_or_id]) from err


class TestNotaryExtension:
    @pytest.fixture
    def logger(self) -> logging.Logger:
        return logging.getLogger("test")

    @pytest.fixture
    def juju(self) -> JujuStub:
        return JujuStub(applications={"target": NOTARY_CHARM})

    @pytest.fixture
    def extension(self, juju: JujuStub, logger: logging.Logger) -> NotaryExtension:
        return NotaryExtension(juju, logger)

    class TestPostDeploy:
        def test_configures_notary_when_present(self, extension: NotaryExtension, juju: JujuStub) -> None:
            # GIVEN a model with a notary application
            # WHEN post_deploy is called
            extension.post_deploy(TEST_MODEL)

            # THEN a dummy plugin secret is created, granted and referenced from the config
            secret_name = extension.notary_plugin_config_secret_name("target")
            assert juju.secrets[secret_name] == {HTTPREQ_ENDPOINT_CONFIG_KEY: DUMMY_HTTPREQ_ENDPOINT}
            assert (secret_name, "target") in juju.secrets_granted
            assert juju.configured_applications == [
                (TEST_MODEL.uri, "target", {"plugin-config-secret-id": f"secret:{juju.next_secret_id}"})
            ]

        def test_ignores_other_charms(self, logger: logging.Logger) -> None:
            # GIVEN a model with no notary applications
            juju_stub = JujuStub(applications={"other-app": "other-charm"})

            # WHEN post_deploy is called
            NotaryExtension(juju_stub, logger).post_deploy(TEST_MODEL)

            # THEN no configuration happens
            assert juju_stub.configured_applications == []
            assert juju_stub.secrets == {}

    class TestConfigureNotary:
        def test_replaces_pre_existing_secret(self, extension: NotaryExtension, juju: JujuStub) -> None:
            # GIVEN a stale secret from a previous run exists under the deterministic name
            secret_name = extension.notary_plugin_config_secret_name("target")
            juju.secrets[secret_name] = {HTTPREQ_ENDPOINT_CONFIG_KEY: "http://stale-endpoint"}

            # WHEN configure_notary is called
            extension.configure_notary(TEST_MODEL, "target")

            # THEN the stale secret is removed and a fresh one created
            assert secret_name in juju.secrets_removed
            assert juju.secrets[secret_name] == {HTTPREQ_ENDPOINT_CONFIG_KEY: DUMMY_HTTPREQ_ENDPOINT}

        def test_aborts_on_other_secret_removal_failures(self, extension: NotaryExtension, juju: JujuStub) -> None:
            # GIVEN removing the secret fails for a reason other than it being missing
            def fail_removal(model: JujuModelHandle, name_or_id: str) -> None:
                raise subprocess.CalledProcessError(1, ["remove-secret", name_or_id], stderr="permission denied")

            juju.remove_secret = fail_removal  # type: ignore[method-assign]

            # WHEN configure_notary is called
            # THEN the failure propagates and nothing is created or configured
            with pytest.raises(subprocess.CalledProcessError):
                extension.configure_notary(TEST_MODEL, "target")
            assert juju.secrets == {}
            assert juju.configured_applications == []

        def test_skips_when_secret_id_already_set(self, extension: NotaryExtension, juju: JujuStub) -> None:
            # GIVEN the application already has plugin-config-secret-id set
            juju.configured_applications.append((TEST_MODEL.uri, "target", {"plugin-config-secret-id": "secret:old"}))

            # WHEN configure_notary is called
            extension.configure_notary(TEST_MODEL, "target")

            # THEN no further configuration happens
            assert len(juju.configured_applications) == 1
            assert juju.secrets == {}
