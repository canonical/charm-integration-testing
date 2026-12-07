# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from abc import ABC
from subprocess import CalledProcessError  # nosec

from juju import JujuBackend, JujuExtension, JujuModelHandle

NOTARY_CHARM = "notary"

# With acme-certificates related, notary stays blocked until `plugin-config-secret-id` points to a
# readable secret (see canonical/notary-k8s-operator machine/src/charm.py `_acme_config_status`). The
# secret content is only read into DNS plugin env vars, so a dummy httpreq endpoint is enough.
HTTPREQ_ENDPOINT_CONFIG_KEY = "httpreq-endpoint"
DUMMY_HTTPREQ_ENDPOINT = "http://127.0.0.1:8080"


class NotaryExtension(JujuExtension, ABC):
    juju: JujuBackend
    logger: logging.Logger

    def __init__(self, juju: JujuBackend, logger: logging.Logger) -> None:
        self.juju = juju
        self.logger = logger

    def post_deploy(self, model: JujuModelHandle) -> None:
        for application, info in self.juju.list_applications(model).items():
            if info.charm == NOTARY_CHARM:
                self.configure_notary(model, application)

    def configure_notary(self, model: JujuModelHandle, application: str) -> None:
        config = self.juju.get_application_config(model, application)
        if config.get("plugin-config-secret-id"):
            self.logger.info(f"Application '{application}' already has plugin-config-secret-id set, skipping")
            return

        self.logger.info(f"Configuring notary application '{application}' with dummy ACME plugin secret")

        # Remove a leftover secret from a previous run that failed before setting the config option
        secret_name = self.notary_plugin_config_secret_name(application)
        try:
            self.juju.remove_secret(model, secret_name)
            self.logger.info(f"Removed existing secret '{secret_name}'")
        except CalledProcessError as err:
            self.logger.info(f"Ignoring failure to remove secret '{secret_name}': {err.stderr}")

        secret_id = self.juju.add_secret(model, secret_name, {HTTPREQ_ENDPOINT_CONFIG_KEY: DUMMY_HTTPREQ_ENDPOINT})
        self.juju.grant_secret(model, secret_name, application)
        self.juju.configure_application(model, application, {"plugin-config-secret-id": f"secret:{secret_id}"})

    @staticmethod
    def notary_plugin_config_secret_name(application: str) -> str:
        return f"notary-secret-application-{application}-plugin-config"
