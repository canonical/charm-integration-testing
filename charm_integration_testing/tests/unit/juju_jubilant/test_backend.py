# Copyright 2025 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import logging
import subprocess
from collections.abc import Collection
from dataclasses import field, replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any, Callable, cast
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import jubilant
import pytest
import yaml
from jubilant.statustypes import AppStatus, ModelStatus, UnitStatus
from juju import (
    CharmChannel,
    JujuApplicationHealth,
    JujuApplicationInfo,
    JujuClient,
    JujuConsumedOfferInfo,
    JujuExtension,
    JujuIntegrationApplication,
    JujuModelHandle,
    JujuRestartNotSupportedError,
    JujuWaitState,
    JujuWaitTimeoutError,
    JujuWorkloadInstance,
)
from juju.backend import JujuBackend, JujuSecretNotFoundError
from juju.version import JujuVersion
from juju_jubilant.backend import JubilantBackend, TransientModelUnavailabilityError
from juju_jubilant.client import JubilantClient
from juju_jubilant.wait import _parse_bundle
from kubernetes.client import V1ObjectMeta, V1Pod  # type: ignore[import-untyped]
from kubernetes_client import CharmPod, KubernetesClient, KubernetesClientRegistry
from pydantic.dataclasses import dataclass


def test_replication_recognizes_local_and_published_database_charms() -> None:
    from extensions.database_replication.database_replicator import CharmInfo, DatabaseReplicator

    backend = JubilantBackend(MagicMock())
    status = MagicMock()
    status.apps = {
        "target": AppStatus(
            charm="local:postgresql-k8s-1",
            charm_name="postgresql-k8s",
            charm_origin="local",
            charm_rev=1,
            charm_channel="",
            exposed=False,
        ),
        "peer": AppStatus(
            charm="postgresql-k8s",
            charm_name="postgresql-k8s",
            charm_origin="charmhub",
            charm_rev=495,
            charm_channel="14/stable",
            exposed=False,
        ),
    }
    replicator = DatabaseReplicator(
        CharmInfo("postgresql-k8s", "replication-offer", "replication"),
        backend,
        logging.getLogger(__name__),
        MagicMock(),
    )
    with (
        patch.object(backend, "status", return_value=status),
        patch.object(
            backend, "integration_exists", side_effect=lambda a, ep1, b, ep2, model: (a, b) == ("target", "peer")
        ),
        patch.object(replicator, "try_replicate_database_cluster") as replicate,
    ):
        assert {info.charm for info in backend.list_applications(TEST_MODEL).values()} == {"postgresql-k8s"}
        replicator.try_replicate_all_database_clusters(TEST_MODEL)
        replicate.assert_called_once_with(model=TEST_MODEL, application_offer="target", application_consumer="peer")


TEST_MODEL: JujuModelHandle = JujuModelHandle(controller="test-controller", model="test-model")
MY_MODEL: JujuModelHandle = JujuModelHandle(controller="test-controller", model="my-model")

# Shared status outputs for integration tests
STATUS_WITH_SINGLE_INTEGRATION = """Model  Controller  Cloud/Region  Version    SLA          Timestamp
test   microk8s    microk8s      3.1.9      unsupported  12:34:56+00:00

App       Version  Status  Scale  Charm     Channel  Rev  Address        Exposed  Message
database  14       active      1  database  stable    12  10.1.2.3       no       ready
webapp              active      1  webapp    edge      45  10.1.2.4       no       ready

Unit           Workload  Agent  Address   Ports     Message
database/0*    active    idle   10.1.2.3  5432/tcp  ready
webapp/0*      active    idle   10.1.2.4  80/tcp    ready

Integration provider  Requirer         Interface  Type     Message
database:db           webapp:database  pgsql      regular

"""

STATUS_WITH_SINGLE_RELATION_JUJU_4_1 = """Model  Controller  Cloud/Region  Version    Timestamp
test   k8s         k8s           4.1-beta3  12:34:56+00:00

App       Version  Status  Scale  Charm     Channel  Rev  Address        Exposed  Message
database  14       active      1  database  stable    12  10.1.2.3       no       ready
webapp              active      1  webapp    edge      45  10.1.2.4       no       ready

Unit           Workload  Agent  Address   Ports     Message
database/0*    active    idle   10.1.2.3  5432/tcp  ready
webapp/0*      active    idle   10.1.2.4  80/tcp    ready

Relation provider  Requirer         Interface  Type     Message
database:db        webapp:database  pgsql      regular

"""

STATUS_WITH_PEER_INTEGRATION = """Model  Controller  Cloud/Region  Version    SLA          Timestamp
test   microk8s    microk8s      3.1.9      unsupported  12:34:56+00:00

App       Version  Status  Scale  Charm     Channel  Rev  Address        Exposed  Message
database  14       active      3  database  stable    12  10.1.2.3       no       ready

Unit           Workload  Agent  Address   Ports     Message
database/0*    active    idle   10.1.2.3  5432/tcp  ready
database/1     active    idle   10.1.2.5  5432/tcp  ready
database/2     active    idle   10.1.2.6  5432/tcp  ready

Integration provider    Requirer            Interface  Type  Message
database:cluster-peers  database:cluster    cluster    peer

"""

STATUS_WITH_MULTIPLE_INTEGRATIONS = """Model  Controller  Cloud/Region  Version    SLA          Timestamp
test   microk8s    microk8s      3.1.9      unsupported  12:34:56+00:00

App       Version  Status  Scale  Charm     Channel  Rev  Address        Exposed  Message
database  14       active      1  database  stable    12  10.1.2.3       no       ready
webapp              active      1  webapp    edge      45  10.1.2.4       no       ready
cache               active      1  redis     stable     8  10.1.2.5       no       ready

Unit           Workload  Agent  Address   Ports     Message
database/0*    active    idle   10.1.2.3  5432/tcp  ready
webapp/0*      active    idle   10.1.2.4  80/tcp    ready
cache/0*       active    idle   10.1.2.5  6379/tcp  ready

Integration provider  Requirer         Interface  Type     Message
database:db           webapp:database  pgsql      regular
cache:cache           webapp:redis     redis      regular

"""

STATUS_WITH_NO_INTEGRATIONS = """Model  Controller  Cloud/Region  Version    SLA          Timestamp
test   microk8s    microk8s      3.1.9      unsupported  12:34:56+00:00

App       Version  Status  Scale  Charm     Channel  Rev  Address        Exposed  Message
webapp              active      1  webapp    edge      45  10.1.2.4       no       ready

Unit           Workload  Agent  Address   Ports     Message
webapp/0*      active    idle   10.1.2.4  80/tcp    ready

"""

STATUS_EMPTY_MODEL = """Model     Controller  Cloud/Region  Version  SLA          Timestamp
ryan-stg  ryan-stg    ps6-k8s-stg   3.6.13   unsupported  17:41:32Z

Model "admin/ryan-stg" is empty.
"""

STATUS_NO_INTEGRATION_SECTION = """Model       Controller  Cloud/Region  Version  SLA          Timestamp
ryan-stg-2  ryan-stg    ps6-k8s-stg   3.6.13   unsupported  17:43:28Z

App                       Version  Status   Scale  Charm                     Channel   Rev  Address         Exposed  Message
self-signed-certificates           waiting      1  self-signed-certificates  1/stable  317  10.152.183.188  no       installing agent

Unit                         Workload  Agent  Address     Ports  Message
self-signed-certificates/0*  running   idle   10.1.2.103
"""

STATUS_WITH_MULTIPLE_INTEGRATIONS_MESSAGE = """Model  Controller  Cloud/Region  Version    SLA          Timestamp
test   microk8s    microk8s      3.1.9      unsupported  12:34:56+00:00

App       Version  Status  Scale  Charm     Channel  Rev  Address        Exposed  Message
database  14       active      1  database  stable    12  10.1.2.3       no       ready
webapp              active      1  webapp    edge      45  10.1.2.4       no       ready
cache               active      1  redis     stable     8  10.1.2.5       no       ready

Unit           Workload  Agent  Address   Ports     Message
database/0*    active    idle   10.1.2.3  5432/tcp  ready
webapp/0*      active    idle   10.1.2.4  80/tcp    ready
cache/0*       active    idle   10.1.2.5  6379/tcp  ready

Integration provider  Requirer         Interface  Type     Message
database:db           webapp:database  pgsql      regular  joining  \

cache:cache           webapp:redis     redis      regular  broken  \

"""  # those extra spaces at the end are intentional and REAL OMG!

# TODO(@motjuste): consider adding integration names with spaces
#   but is that even possible?


class JubilantClientStub(JubilantClient):
    client: Any

    def __init__(self, client: Any) -> None:
        self.client = client

    def model(self, model: JujuModelHandle | None) -> Any:
        return self.client


@dataclass
class JubilantCliStub:
    results: dict[tuple[str, ...], str] = field(default_factory=dict)
    executions: list[tuple[str, ...]] = field(default_factory=list)
    execution_options: list[dict[str, Any]] = field(default_factory=list)

    def cli(self, *args: str, **kwargs: Any) -> str:
        self.executions.append(tuple(args))
        self.execution_options.append(kwargs)
        return self.results.get(tuple(args), "")


class ApplicationOperationsJuju(jubilant.Juju):
    def __init__(self, *, kubernetes: bool = False, units: tuple[str, ...] = ("target/0",)) -> None:
        super().__init__(model=TEST_MODEL.uri)
        self.kubernetes = kubernetes
        self.executions: list[tuple[str, ...]] = []
        self.current_status = StatusStub(
            application_statuses={"target": "active"},
            unit_workload_statuses=dict.fromkeys(units, "active"),
        ).status()

    def cli(self, *args: str, include_model: bool = True, stdin: str | None = None) -> str:
        self.executions.append(args)
        return ""

    def status(self) -> jubilant.Status:
        return self.current_status

    def show_model(self, model: str | None = None) -> jubilant.ModelInfo:
        return jubilant.ModelInfo(
            name=TEST_MODEL.uri,
            short_name=TEST_MODEL.model,
            model_uuid="model-uuid",
            model_type="caas" if self.kubernetes else "iaas",
            controller_uuid="controller-uuid",
            controller_name=TEST_MODEL.controller,
            is_controller=False,
            cloud="test-cloud",
            life="alive",
            type="kubernetes" if self.kubernetes else "lxd",
        )


class TestApplicationOperations:
    @dataclass(frozen=True)
    class Params:
        kubernetes: bool
        units: tuple[str, ...]
        num: int
        expected: list[tuple[str, ...]]

    @pytest.mark.parametrize(
        "params",
        [
            Params(True, ("target/0",), 3, [("scale-application", "target", "3")]),
            Params(True, ("target/0",), 0, [("scale-application", "target", "0")]),
            Params(False, ("target/0",), 3, [("add-unit", "target", "--num-units", "2")]),
            Params(False, (), 1, [("add-unit", "target")]),
            Params(
                False,
                ("target/2", "target/0", "target/1"),
                1,
                [("remove-unit", "--no-prompt", "target/1", "target/2")],
            ),
            Params(False, ("target/0",), 0, [("remove-unit", "--no-prompt", "target/0")]),
            Params(False, ("target/0",), 1, []),
        ],
    )
    def test_scaling_preserves_substrate_behavior(self, params: Params) -> None:
        # GIVEN native Jubilant operations with a controlled status and substrate
        juju = ApplicationOperationsJuju(kubernetes=params.kubernetes, units=params.units)
        backend = JubilantBackend(JubilantClientStub(juju))

        # WHEN scaling to the requested count
        backend.scale_application(TEST_MODEL, "target", params.num)

        # THEN Kubernetes scales directly; machines add or remove the excess units
        assert juju.executions == params.expected

    @pytest.mark.parametrize("units", [(), ("target/0", "target/2")])
    def test_application_queries_use_native_status(self, units: tuple[str, ...]) -> None:
        # GIVEN an application's native Jubilant status
        juju = ApplicationOperationsJuju(units=units)
        backend = JubilantBackend(JubilantClientStub(juju))

        # WHEN querying the application, THEN its charm and units come from that status
        assert set(backend.application_units(TEST_MODEL, "target")) == set(units)
        assert backend.num_units(TEST_MODEL, "target") == len(units)
        assert backend.application_charm(TEST_MODEL, "target") == "test-charm"
        with pytest.raises(KeyError):
            backend.application_units(TEST_MODEL, "missing")

    def test_relation_and_application_removal_use_native_jubilant_commands(self) -> None:
        # GIVEN a model-specific Jubilant client
        juju = ApplicationOperationsJuju()
        backend = JubilantBackend(JubilantClientStub(juju))
        provider = JujuIntegrationApplication("database", "db")
        requirer = JujuIntegrationApplication("webapp", "database")

        # WHEN adding/removing a relation and removing applications
        backend.integrate(TEST_MODEL, provider, requirer)
        backend.remove_integration(TEST_MODEL, provider, requirer)
        backend.remove_applications(TEST_MODEL, "database", "webapp")

        # THEN endpoint names, application names, and non-interactive removal are preserved
        assert juju.executions == [
            ("integrate", "database:db", "webapp:database"),
            ("remove-relation", "database:db", "webapp:database"),
            ("remove-application", "--no-prompt", "database", "webapp"),
        ]


class TestIsK8sCloud:
    @pytest.mark.parametrize(
        ("cloud_type", "expected"),
        [
            pytest.param("k8s", True, id="kubernetes"),
            pytest.param("lxd", False, id="machine"),
        ],
    )
    def test_reads_local_cloud_type_through_jubilant(self, cloud_type: str, expected: bool) -> None:
        # GIVEN a cloud registered with the local Juju client
        command = ("clouds", "--client", "--format", "json")
        cli = JubilantCliStub(results={command: f'{{"test-cloud": {{"type": "{cloud_type}"}}}}'})
        backend = JubilantBackend(client=JubilantClientStub(cli))

        # WHEN its substrate is queried
        result = backend.is_k8s_cloud("test-cloud")

        # THEN Jubilant runs the model-less client-cloud query and returns the cloud type
        assert result is expected
        assert cli.executions == [command]
        assert cli.execution_options == [{"include_model": False}]

    def test_reads_controller_cloud_type_through_jubilant(self) -> None:
        # GIVEN a cloud registered on the target controller
        command = ("clouds", "--controller", "target-controller", "--format", "json")
        cli = JubilantCliStub(results={command: '{"neighbor-cloud": {"type": "k8s"}}'})
        backend = JubilantBackend(client=JubilantClientStub(cli))

        # WHEN its substrate is queried
        result = backend.is_k8s_cloud_on_controller("neighbor-cloud", "target-controller")

        # THEN Jubilant queries the target controller's cloud registry
        assert result
        assert cli.executions == [command]
        assert cli.execution_options == [{"include_model": False}]

    def test_missing_cloud_raises_targeted_error(self) -> None:
        command = ("clouds", "--client", "--format", "json")
        backend = JubilantBackend(client=JubilantClientStub(JubilantCliStub(results={command: "{}"})))

        with pytest.raises(ValueError, match="Cloud 'missing' is not registered"):
            backend.is_k8s_cloud("missing")

    def test_missing_controller_cloud_raises_targeted_error(self) -> None:
        command = ("clouds", "--controller", "target-controller", "--format", "json")
        backend = JubilantBackend(client=JubilantClientStub(JubilantCliStub(results={command: "{}"})))

        with pytest.raises(ValueError, match="Cloud 'missing' is not registered with controller"):
            backend.is_k8s_cloud_on_controller("missing", "target-controller")


@dataclass
class ModelInfoStub:
    type: str
    cloud: str


class ShowModelStub:
    def __init__(self, info: ModelInfoStub, error: Exception | None = None) -> None:
        self.info = info
        self.error = error

    def show_model(self) -> ModelInfoStub:
        if self.error is not None:
            raise self.error
        return self.info


class ModelLookupClientStub(JubilantClient):
    def __init__(self, models: dict[str, ShowModelStub]) -> None:
        self.models = models
        self.lookups: list[str] = []

    def model(self, model: JujuModelHandle | None) -> Any:
        assert model is not None
        self.lookups.append(model.uri)
        return self.models[model.uri]


class TestModelKubernetesCloud:
    @dataclass(frozen=True)
    class Params:
        label: str
        controller_type: str
        controller_cloud: str

    test_cases = [
        Params(label="machine-controller", controller_type="iaas", controller_cloud="machine-cloud"),
        Params(label="different-k8s-cloud", controller_type="kubernetes", controller_cloud="controller-cloud"),
    ]

    @pytest.mark.parametrize("params", test_cases, ids=lambda params: params.label)
    def test_uses_workload_cloud(self, params: Params) -> None:
        # GIVEN a Kubernetes model
        client = ModelLookupClientStub(
            {
                TEST_MODEL.uri: ShowModelStub(ModelInfoStub(type="kubernetes", cloud="workload-cloud")),
            }
        )
        backend = JubilantBackend(client=client)

        # WHEN resolving its cloud
        result = backend.kubernetes_cloud_for_model(TEST_MODEL)

        # THEN the workload model's cloud is returned without constructing a Kubernetes client
        assert result == "workload-cloud"
        assert client.lookups == [TEST_MODEL.uri]

    def test_preserves_model_owner(self) -> None:
        # GIVEN a model owned by a different user
        model = JujuModelHandle(controller="shared", model="litmus", owner="other-user")
        client = ModelLookupClientStub({model.uri: ShowModelStub(ModelInfoStub(type="kubernetes", cloud="litmus"))})
        backend = JubilantBackend(client=client)
        # WHEN resolving its cloud, THEN the owner-qualified model is queried
        assert backend.kubernetes_cloud_for_model(model) == "litmus"
        assert client.lookups == ["shared:other-user/litmus"]

    def test_machine_model_returns_none(self) -> None:
        # GIVEN a machine model without any kubeconfig
        client = ModelLookupClientStub({TEST_MODEL.uri: ShowModelStub(ModelInfoStub(type="iaas", cloud="machines"))})
        backend = JubilantBackend(client=client)

        # WHEN resolving the model, THEN there is no Kubernetes cloud
        assert backend.kubernetes_cloud_for_model(TEST_MODEL) is None

    def test_missing_kubeconfig_raises(self) -> None:
        # GIVEN a Kubernetes model whose cloud has no kubeconfig
        client = ModelLookupClientStub(
            {TEST_MODEL.uri: ShowModelStub(ModelInfoStub(type="kubernetes", cloud="missing"))}
        )
        backend = JubilantBackend(client=client)

        # WHEN resolving the model, THEN the cloud is returned without checking local configuration
        assert backend.kubernetes_cloud_for_model(TEST_MODEL) == "missing"

    def test_model_lookup_error_propagates(self) -> None:
        # GIVEN an inaccessible model
        error = RuntimeError("Model lookup failed")
        client = ModelLookupClientStub(
            {TEST_MODEL.uri: ShowModelStub(ModelInfoStub(type="kubernetes", cloud="workloads"), error=error)}
        )
        backend = JubilantBackend(client=client)

        # WHEN resolving the model, THEN the original error propagates
        with pytest.raises(RuntimeError) as exc_info:
            backend.kubernetes_cloud_for_model(TEST_MODEL)
        assert exc_info.value is error

    def test_rechecks_model_cloud(self) -> None:
        # GIVEN a model whose cloud changes
        model = ShowModelStub(ModelInfoStub(type="kubernetes", cloud="first"))
        client = ModelLookupClientStub({TEST_MODEL.uri: model})
        backend = JubilantBackend(client=client)
        assert backend.kubernetes_cloud_for_model(TEST_MODEL) == "first"

        # WHEN its cloud changes, THEN the next lookup uses current model data
        model.info = ModelInfoStub(type="kubernetes", cloud="second")
        assert backend.kubernetes_cloud_for_model(TEST_MODEL) == "second"
        assert client.lookups == [TEST_MODEL.uri, TEST_MODEL.uri]


class TestModelCloud:
    @pytest.mark.parametrize("substrate", ["iaas", "kubernetes"])
    def test_uses_workload_model_on_either_substrate(self, substrate: str) -> None:
        # GIVEN an owner-qualified model and its current cloud
        model = JujuModelHandle(controller="shared", model="workload", owner="other")
        client = ModelLookupClientStub(
            {model.uri: ShowModelStub(ModelInfoStub(type=substrate, cloud="workload-cloud"))}
        )
        backend = JubilantBackend(client=client)
        # WHEN resolving its cloud, THEN its complete identity is preserved
        assert backend.cloud_for_model(model) == "workload-cloud"
        assert client.lookups == [model.uri]

    def test_rechecks_cloud_and_propagates_lookup_errors(self) -> None:
        # GIVEN a model whose topology can change
        model = ShowModelStub(ModelInfoStub(type="iaas", cloud="first"))
        backend = JubilantBackend(client=ModelLookupClientStub({TEST_MODEL.uri: model}))
        assert backend.cloud_for_model(TEST_MODEL) == "first"
        # WHEN the cloud changes, THEN no stale cloud mapping is retained
        model.info = ModelInfoStub(type="iaas", cloud="second")
        assert backend.cloud_for_model(TEST_MODEL) == "second"
        model.error = RuntimeError("Model lookup failed")
        with pytest.raises(RuntimeError, match="Model lookup failed"):
            backend.cloud_for_model(TEST_MODEL)


class TestJubilantClient:
    def test_model(self) -> None:
        # GIVEN a jubilant client
        client = JubilantClient()

        # WHEN a model is requested
        model = client.model(JujuModelHandle(controller="test-controller", model="my-model"))

        # THEN the jubilant.Juju has the composed controller:model uri
        assert model.model == "test-controller:my-model"


def test_application_health_uses_one_real_status_snapshot() -> None:
    # GIVEN Jubilant status types with mixed application, workload and agent states
    status = StatusStub(
        application_statuses={"app": "active"},
        application_status_messages={"app": "Ready to create replication"},
        unit_workload_statuses={"app/2": "active", "app/7": "blocked"},
        unit_juju_statuses={"app/2": "executing", "app/7": "error"},
    )
    backend = JubilantBackend(client=JubilantClientStub(status))

    # WHEN reading health, THEN the adapter preserves all unit statuses from one snapshot
    assert backend.application_health(TEST_MODEL, "app") == JujuApplicationHealth(
        "active",
        {"app/2": "active", "app/7": "blocked"},
        {"app/2": "executing", "app/7": "error"},
        "Ready to create replication",
    )
    assert status.call_count == 1


def test_application_health_missing_application_fails() -> None:
    # GIVEN an empty status snapshot
    status = StatusStub()
    backend = JubilantBackend(client=JubilantClientStub(status))

    # WHEN checking a disappeared application, THEN absence does not count as healthy
    with pytest.raises(RuntimeError, match="missing") as caught:
        backend.application_health(TEST_MODEL, "missing")
    assert TEST_MODEL.uri in str(caught.value)
    assert isinstance(caught.value.__cause__, KeyError)
    assert status.call_count == 1


def test_application_health_does_not_relabel_status_errors() -> None:
    backend = JubilantBackend()
    error = KeyError("status parsing failed")
    with patch.object(backend, "status", side_effect=error):
        with pytest.raises(KeyError) as caught:
            backend.application_health(TEST_MODEL, "target")
    assert caught.value is error


@dataclass
class StatusStub:
    """Stub for status() method"""

    cli_binary: str = "unavailable-juju"
    call_count: int = 0
    application_statuses: dict[str, str] = field(default_factory=dict)
    application_status_messages: dict[str, str] = field(default_factory=dict)
    unit_workload_statuses: dict[str, str] = field(default_factory=dict)
    unit_juju_statuses: dict[str, str] = field(default_factory=dict)

    def status(self) -> jubilant.Status:
        self.call_count += 1
        status = jubilant.Status(
            model=jubilant.statustypes.ModelStatus(
                name="test-model",
                type="caas",
                controller="test",
                cloud="test",
                version="3.0.0",
            ),
            machines={},
            apps={},
        )

        # If statuses are provided, populate the apps dictionary for any apps/units supplied.

        # 1. Collect all application and unit names from application statuses and unit statuses.
        app_names = set(self.application_statuses) | set(self.application_status_messages)
        unit_derived_app_names = set()
        for status_dict in (self.unit_workload_statuses, self.unit_juju_statuses):
            for unit_id in status_dict.keys():
                app_name = unit_id.split("/")[0]
                unit_derived_app_names.add(app_name)
        app_names.update(unit_derived_app_names)

        units_by_app_name: dict[str, set[str]] = {}
        for status_dict in (self.unit_workload_statuses, self.unit_juju_statuses):
            for unit_id in status_dict.keys():
                units_by_app_name.setdefault(unit_id.split("/")[0], set()).add(unit_id)

        # 2. For each application, create AppStatus with relevant UnitStatus entries.
        for app in app_names:
            unit_names = units_by_app_name.get(app, set())
            units = {
                unit_name: jubilant.statustypes.UnitStatus(
                    workload_status=jubilant.statustypes.StatusInfo(
                        self.unit_workload_statuses.get(unit_name, "unknown")
                    ),
                    juju_status=jubilant.statustypes.StatusInfo(self.unit_juju_statuses.get(unit_name, "unknown")),
                )
                for unit_name in unit_names
            }
            status.apps[app] = jubilant.statustypes.AppStatus(
                # Required - just supplying some dummy values
                charm="test-charm",
                charm_origin="charmhub",
                charm_name="test-charm",
                charm_rev=1,
                exposed=False,
                # These are the parameters we actually care about:
                app_status=jubilant.statustypes.StatusInfo(
                    current=self.application_statuses.get(app, "unknown"),
                    message=self.application_status_messages.get(app, ""),
                ),
                units=units,
            )

        return status

    def deploy(
        self,
        charm: Any = None,
        app: str | None = None,
        config: Any = None,
        trust: bool = False,
        force: bool = False,
    ) -> None:
        pass


@dataclass
class WaitStub:
    """Stub for wait() method that can be configured to succeed or fail"""

    raise_timeout: bool = False
    call_count: int = 0

    def wait(
        self,
        model: JujuModelHandle,
        ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]],
        error: Callable[[jubilant.Status], tuple[bool, JujuWaitState]] | None = None,
        timeout: timedelta | None = None,
        successes: int | None = None,
        delay: timedelta | None = None,
        strict_timeout: bool = False,
    ) -> None:
        self.call_count += 1
        if self.raise_timeout:
            raise JujuWaitTimeoutError()


@dataclass
class ModelExistsStub:
    """Stub for status() used in wait_for_model_to_exist tests.

    Tracks how many times status() is called. When error_stderr is set the stub raises
    jubilant.CLIError with that stderr text; if max_errors is non-zero it stops raising after
    that many calls and succeeds thereafter.
    """

    call_count: int = 0
    error_stderr: str | None = None
    max_errors: int = 0  # 0 means raise on every call while error_stderr is set

    def status(self) -> jubilant.Status:
        self.call_count += 1
        should_error = self.error_stderr is not None and (self.max_errors == 0 or self.call_count <= self.max_errors)
        if should_error:
            raise jubilant.CLIError(1, ["juju", "status"], "", self.error_stderr)
        return jubilant.Status(
            model=jubilant.statustypes.ModelStatus(
                name="test-model",
                type="caas",
                controller="test",
                cloud="test",
                version="3.0.0",
            ),
            machines={},
            apps={},
        )

    def cli(self, *args: str, **kwargs: Any) -> str:
        # For tests that also call migrate_model() on this stub
        return ""


class TestJubilantBackend:
    def test_migrate_model_uses_qualified_model_uri(self) -> None:
        stub = JubilantCliStub()
        backend = JubilantBackend(JubilantClientStub(client=stub))
        source = JujuModelHandle(controller="source", model="model", owner="alice")

        backend.migrate_model(source, "destination")

        assert stub.executions == [("migrate", "source:alice/model", "destination")]

    class TestWaitForModelToBeRemoved:
        def test_ignores_same_named_models_owned_by_other_users(self) -> None:
            stub = JubilantCliStub(
                results={
                    ("models", "-c", "test-controller", "--all", "--format=json"): (
                        '{"models": [{"name": "other/test-model", "short-name": "test-model"}]}'
                    )
                }
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))
            model = JujuModelHandle(controller="test-controller", model="test-model", owner="admin")
            backend.wait_for_model_to_be_removed(model, timedelta(seconds=1))

        def test_waits_until_model_is_absent(self) -> None:
            class ModelsStub:
                def __init__(self) -> None:
                    self.calls = 0

                def cli(self, *args: str, **kwargs: Any) -> str:
                    assert args == ("models", "-c", "test-controller", "--all", "--format=json")
                    self.calls += 1
                    if self.calls == 1:
                        return '{"models": [{"name": "admin/test-model", "short-name": "test-model"}]}'
                    return '{"models": []}'

            stub = ModelsStub()
            backend = JubilantBackend(JubilantClientStub(client=stub))
            backend.default_delay = timedelta(0)
            backend.wait_for_model_to_be_removed(TEST_MODEL, timedelta(seconds=1))
            assert stub.calls == 2

        def test_times_out_if_source_model_remains(self) -> None:
            stub = JubilantCliStub(
                results={
                    (
                        "models",
                        "-c",
                        "test-controller",
                        "--all",
                        "--format=json",
                    ): '{"models": [{"name": "admin/test-model", "short-name": "test-model"}]}'
                }
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_for_model_to_be_removed(TEST_MODEL, timedelta(milliseconds=10))
            assert stub.executions

        def test_cli_errors_are_not_treated_as_removal(self) -> None:
            class FailingModelsStub:
                def cli(self, *args: str, **kwargs: Any) -> str:
                    raise jubilant.CLIError(1, ["juju", "models"], "", "controller unavailable")

            backend = JubilantBackend(JubilantClientStub(client=FailingModelsStub()))
            with pytest.raises(jubilant.CLIError):
                backend.wait_for_model_to_be_removed(TEST_MODEL, timedelta(seconds=1))

    def test_model_owner_uses_qualified_model_name(self) -> None:
        class Info:
            name = "alice/test-model"

        class ModelStub:
            def show_model(self) -> Info:
                return Info()

        backend = JubilantBackend(JubilantClientStub(client=ModelStub()))
        assert backend.model_owner(TEST_MODEL) == "alice"

    class TestRemoveUnit:
        def test_removes_a_specific_unit_on_machine_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
            # GIVEN a machine model and a client that records CLI calls
            class RemoveUnitStub:
                def __init__(self) -> None:
                    self.cli_calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

                def cli(self, *args: str, **kwargs: Any) -> str:
                    self.cli_calls.append((args, kwargs))
                    return ""

            model_client = RemoveUnitStub()
            backend = JubilantBackend(JubilantClientStub(client=model_client))
            monkeypatch.setattr(backend, "is_k8s_model", lambda model: False)

            # WHEN removing a specific unit
            backend.remove_unit(TEST_MODEL, "mysql/2")

            # THEN the unit removal command is non-interactive
            assert model_client.cli_calls == [(("remove-unit", "mysql/2", "--no-prompt"), {})]

        def test_rejects_targeted_removal_on_kubernetes_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
            # GIVEN a Kubernetes model
            backend = JubilantBackend()
            monkeypatch.setattr(backend, "is_k8s_model", lambda model: True)

            # WHEN / THEN specific unit removal fails explicitly
            with pytest.raises(ValueError, match="does not support removing a specific unit"):
                backend.remove_unit(TEST_MODEL, "mysql/2")

    class TestWait:
        def test_wait_success(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN wait is called with a ready condition that is immediately true
            backend.wait(
                TEST_MODEL,
                ready=lambda status: (True, JujuWaitState(message="ready")),
                timeout=timedelta(seconds=10),
                successes=3,
                delay=timedelta(milliseconds=10),
            )

            # THEN status was called 3 times (for 3 successes)
            assert stub.call_count == 3

        def test_wait_timeout_with_failures(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN wait is called with a ready condition that is never true
            with pytest.raises(JujuWaitTimeoutError) as exc_info:
                backend.wait(
                    TEST_MODEL,
                    ready=lambda status: (False, JujuWaitState(message="not ready")),
                    timeout=timedelta(milliseconds=100),
                    successes=3,
                    delay=timedelta(milliseconds=10),
                )

            # THEN the wait state has the correct message
            assert exc_info.value.wait_state.message == "not ready"
            assert not exc_info.value.wait_state.insufficient_status_checks

        def test_wait_timeout_insufficient_checks(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Track call count
            call_count = 0

            def ready_func(status: jubilant.Status) -> tuple[bool, JujuWaitState]:
                nonlocal call_count
                call_count += 1
                # Always ready but timeout before getting 100 successes
                return (True, JujuWaitState(message="always ready"))

            # WHEN wait times out while always being ready with strict_timeout=True
            with pytest.raises(JujuWaitTimeoutError) as exc_info:
                backend.wait(
                    TEST_MODEL,
                    ready=ready_func,
                    timeout=timedelta(milliseconds=100),
                    successes=100,  # Need 100 successes but will timeout
                    delay=timedelta(milliseconds=10),
                    strict_timeout=True,  # Enforce timeout even when making progress
                )

            # THEN insufficient_status_checks is set
            assert exc_info.value.wait_state.insufficient_status_checks
            assert call_count < 100

        def test_wait_with_error_callback(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN wait is called with an error condition that triggers
            with pytest.raises(JujuWaitTimeoutError) as exc_info:
                backend.wait(
                    TEST_MODEL,
                    ready=lambda status: (False, JujuWaitState(message="not ready")),
                    error=lambda status: (True, JujuWaitState(message="error occurred")),
                    timeout=timedelta(seconds=10),
                    successes=3,
                    delay=timedelta(milliseconds=10),
                )

            # THEN the error message is in the wait state
            assert exc_info.value.wait_state.message == "error occurred"

        def test_wait_success_resets_on_failure(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Track ready states: ready, ready, not ready, ready, ready, ready
            ready_states = [True, True, False, True, True, True]
            call_count = 0

            def ready_func(status: jubilant.Status) -> tuple[bool, JujuWaitState]:
                nonlocal call_count
                is_ready = ready_states[min(call_count, len(ready_states) - 1)]
                call_count += 1
                return (is_ready, JujuWaitState(message="test"))

            # WHEN wait is called needing 3 successes
            backend.wait(
                TEST_MODEL,
                ready=ready_func,
                timeout=timedelta(seconds=10),
                successes=3,
                delay=timedelta(milliseconds=10),
            )

            # THEN we needed 6 calls (2 ready, 1 fail resets count, 3 ready to succeed)
            assert call_count == 6

        def test_wait_tolerates_transient_migration_error(self) -> None:
            # GIVEN status() raises a "migration in progress" CLIError once, then succeeds
            stub = ModelExistsStub(
                error_stderr="ERROR migration in progress for model test-model\n",
                max_errors=1,
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN wait is called with a ready condition that is immediately true
            # (delay is small enough that patching time.sleep isn't needed, matching
            # the sibling tests in this class)
            backend.wait(
                TEST_MODEL,
                ready=lambda status: (True, JujuWaitState(message="ready")),
                timeout=timedelta(seconds=10),
                successes=1,
                delay=timedelta(milliseconds=10),
            )

            # THEN the transient error was swallowed and status was retried until success
            assert stub.call_count == 2

        def test_wait_reraises_unrelated_cli_error(self) -> None:
            # GIVEN status() raises a CLIError unrelated to model availability
            stub = ModelExistsStub(
                error_stderr="ERROR connection to controller lost\n",
                max_errors=0,
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN / THEN the unrecognized CLIError propagates immediately
            with pytest.raises(jubilant.CLIError):
                backend.wait(
                    TEST_MODEL,
                    ready=lambda status: (True, JujuWaitState(message="ready")),
                    timeout=timedelta(seconds=10),
                    successes=1,
                    delay=timedelta(milliseconds=10),
                )

            # AND status was only called once (no retries)
            assert stub.call_count == 1

        def test_wait_extends_timeout_when_making_progress(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Track call count - we need 10 successes but timeout after 5 checks
            call_count = 0

            def ready_func(status: jubilant.Status) -> tuple[bool, JujuWaitState]:
                nonlocal call_count
                call_count += 1
                # Always ready
                return (True, JujuWaitState(message="ready"))

            # WHEN wait is called with strict_timeout=False (default) and making progress
            backend.wait(
                TEST_MODEL,
                ready=ready_func,
                timeout=timedelta(milliseconds=50),  # Very short timeout
                successes=10,  # Need 10 successes
                delay=timedelta(milliseconds=10),
                strict_timeout=False,
            )

            # THEN we got all 10 successes despite timeout being exceeded
            assert call_count == 10

        def test_wait_enforces_strict_timeout(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Track call count
            call_count = 0

            def ready_func(status: jubilant.Status) -> tuple[bool, JujuWaitState]:
                nonlocal call_count
                call_count += 1
                # Always ready
                return (True, JujuWaitState(message="ready"))

            # WHEN wait is called with strict_timeout=True
            with pytest.raises(JujuWaitTimeoutError) as exc_info:
                backend.wait(
                    TEST_MODEL,
                    ready=ready_func,
                    timeout=timedelta(milliseconds=50),  # Very short timeout
                    successes=100,  # Need 100 successes (impossible in time)
                    delay=timedelta(milliseconds=10),
                    strict_timeout=True,
                )

            # THEN timeout was enforced even though making progress
            assert call_count < 100
            assert exc_info.value.wait_state.insufficient_status_checks

        def test_wait_timeout_when_not_making_progress(self) -> None:
            # GIVEN a backend with mocked status
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Track call count
            call_count = 0

            def ready_func(status: jubilant.Status) -> tuple[bool, JujuWaitState]:
                nonlocal call_count
                call_count += 1
                # Never ready
                return (False, JujuWaitState(message="not ready"))

            # WHEN wait is called with strict_timeout=False but not making progress
            with pytest.raises(JujuWaitTimeoutError) as exc_info:
                backend.wait(
                    TEST_MODEL,
                    ready=ready_func,
                    timeout=timedelta(milliseconds=50),
                    successes=10,
                    delay=timedelta(milliseconds=10),
                    strict_timeout=False,
                )

            # THEN timeout was enforced because success_count stayed at 0
            assert exc_info.value.wait_state.message == "not ready"
            assert not exc_info.value.wait_state.insufficient_status_checks

    class TestWaitIdle:
        def test_wait_idle(self) -> None:
            # GIVEN
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN
            backend.wait_idle(TEST_MODEL, timedelta(seconds=10), count=3)

            # THEN status was called 3 times
            assert stub.call_count == 3

        def test_timeout(self) -> None:
            # GIVEN a backend with stubbed wait that raises timeout
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_idle(TEST_MODEL, timedelta(milliseconds=100), count=5)

        def test_wait_idle_with_strict_timeout(self) -> None:
            # GIVEN
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN wait_idle is called with strict_timeout=True
            backend.wait_idle(TEST_MODEL, timedelta(seconds=10), count=3, strict_timeout=True)

            # THEN status was called 3 times
            assert stub.call_count == 3

        def test_wait_idle_extends_timeout_by_default(self) -> None:
            # GIVEN
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN wait_idle is called (strict_timeout defaults to False)
            backend.wait_idle(TEST_MODEL, timedelta(milliseconds=50), count=10)

            # THEN it completed all 10 checks despite short timeout
            assert stub.call_count == 10

        def test_wait_idle_on_subset_of_model(self) -> None:
            # GIVEN
            stub = StatusStub(application_statuses={"app1": "active", "app2": "active", "app3": "blocked"})
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN wait_idle is called with specific applications/units
            backend.wait_idle(
                TEST_MODEL,
                timedelta(seconds=3),
                count=3,
                applications=["app1", "app2"],
            )

            # THEN status was called 3 times
            assert stub.call_count == 3

        def test_wait_idle_requires_agent_idle(self) -> None:
            # GIVEN a unit whose workload is active but agent is still executing
            stub = StatusStub(
                application_statuses={"target": "active"},
                unit_workload_statuses={"target/0": "active"},
                unit_juju_statuses={"target/0": "executing"},
            )
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            t0 = datetime(2025, 1, 1, 0, 0, 0)
            # WHEN wait_idle is called with datetime mocked to jump past the timeout
            # THEN it times out because the agent is not idle
            with patch("juju_jubilant.backend.datetime") as mock_dt, patch("juju_jubilant.backend.time.sleep"):
                mock_dt.now.side_effect = [
                    t0,  # start
                    t0,  # iteration_start, loop 1 — within timeout
                    t0,  # elapsed, loop 1
                    t0 + timedelta(seconds=1),  # iteration_start, loop 2 — past 100ms timeout
                ]
                with pytest.raises(JujuWaitTimeoutError):
                    backend.wait_idle(TEST_MODEL, timedelta(milliseconds=100), count=3)

        def test_all_models_become_idle(self) -> None:
            # GIVEN two models each tracked by a separate stub (both report active)
            stub_1 = StatusStub(
                application_statuses={"app": "active"},
                unit_workload_statuses={"app/0": "active"},
                unit_juju_statuses={"app/0": "idle"},
            )
            stub_2 = StatusStub(
                application_statuses={"app": "active"},
                unit_workload_statuses={"app/0": "active"},
                unit_juju_statuses={"app/0": "idle"},
            )

            class TwoModelClientStub(JubilantClient):
                def model(self, model: JujuModelHandle | None) -> Any:
                    model_name = model.model if isinstance(model, JujuModelHandle) else model
                    if model_name == "model-1":
                        return stub_1
                    return stub_2

            backend = JubilantBackend(TwoModelClientStub())
            backend.default_delay = timedelta(0)

            model_1 = JujuModelHandle(controller="test-controller", model="model-1")
            model_2 = JujuModelHandle(controller="test-controller", model="model-2")

            # WHEN waiting for both models
            backend.wait_idle_multi_model([model_1, model_2], timeout=timedelta(seconds=10), count=3)

            # THEN each model was sampled for every successful poll
            assert stub_1.call_count == 3
            assert stub_2.call_count == 3

        def test_multi_model_wait_requires_simultaneous_idle_period(self) -> None:
            # GIVEN each model is idle for three polls, but never at the same time
            ready_status = StatusStub(
                application_statuses={"app": "active"},
                unit_workload_statuses={"app/0": "active"},
                unit_juju_statuses={"app/0": "idle"},
            ).status()
            busy_status = StatusStub(
                application_statuses={"app": "active"},
                unit_workload_statuses={"app/0": "active"},
                unit_juju_statuses={"app/0": "executing"},
            ).status()
            model_1 = JujuModelHandle(controller="test-controller", model="model-1")
            model_2 = JujuModelHandle(controller="test-controller", model="model-2")

            class NonOverlappingIdleBackend(JubilantBackend):
                def __init__(self) -> None:
                    super().__init__()
                    self.default_delay = timedelta(milliseconds=1)
                    self.statuses = {
                        model_1: [ready_status] * 3 + [busy_status],
                        model_2: [busy_status] * 3 + [ready_status] * 3 + [busy_status],
                    }
                    self.status_calls = {model_1: 0, model_2: 0}

                def status(self, model: JujuModelHandle) -> jubilant.Status:
                    index = self.status_calls[model]
                    self.status_calls[model] += 1
                    return self.statuses[model][min(index, len(self.statuses[model]) - 1)]

            backend = NonOverlappingIdleBackend()

            # WHEN waiting for both models to be idle together
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_idle_multi_model(
                    [model_1, model_2],
                    timeout=timedelta(milliseconds=50),
                    count=3,
                )

        def test_multi_model_wait_polls_all_unique_models_together_per_round(self) -> None:
            # GIVEN status calls that synchronize at a barrier within each poll
            calls: list[str] = []
            models_polled_together = Barrier(2, timeout=5)
            ready_status = StatusStub(
                application_statuses={"app": "active"},
                unit_workload_statuses={"app/0": "active"},
                unit_juju_statuses={"app/0": "idle"},
            ).status()

            class RecordingBackend(JubilantBackend):
                def __init__(self) -> None:
                    super().__init__()
                    self.default_delay = timedelta(0)

                def status(self, model: JujuModelHandle) -> jubilant.Status:
                    calls.append(model.uri)
                    models_polled_together.wait()
                    return ready_status

            backend = RecordingBackend()
            model_1 = JujuModelHandle(controller="test-controller", model="model-1")
            model_2 = JujuModelHandle(controller="test-controller", model="model-2")

            # WHEN waiting for duplicate model handles
            backend.wait_idle_multi_model(
                [model_2, model_1, model_2],
                timeout=timedelta(seconds=10),
                count=2,
                strict_timeout=True,
            )

            # THEN each unique model is sampled together in each coordinated poll
            expected_models = {model_1.uri, model_2.uri}
            assert [set(calls[index : index + 2]) for index in range(0, len(calls), 2)] == [
                expected_models,
                expected_models,
            ]

        def test_empty_multi_model_wait_returns_immediately(self) -> None:
            # GIVEN a backend
            backend = JubilantBackend()

            # WHEN waiting for no models
            backend.wait_idle_multi_model([], timeout=timedelta(seconds=10), count=3)

            # THEN no error is raised

        def test_multi_model_wait_aggregates_timeouts(self) -> None:
            # GIVEN multiple models with different statuses in the failing poll
            model_1 = JujuModelHandle(controller="test-controller", model="model-1")
            model_2 = JujuModelHandle(controller="test-controller", model="model-2")
            statuses = {
                model_1: StatusStub(
                    application_statuses={"app": "blocked"},
                    unit_workload_statuses={"app/0": "active"},
                    unit_juju_statuses={"app/0": "idle"},
                ).status(),
                model_2: StatusStub(
                    application_statuses={"app": "active"},
                    unit_workload_statuses={"app/0": "active"},
                    unit_juju_statuses={"app/0": "executing"},
                ).status(),
            }

            class TimeoutBackend(JubilantBackend):
                def __init__(self) -> None:
                    super().__init__()
                    self.default_delay = timedelta(0)

                def status(self, model: JujuModelHandle) -> jubilant.Status:
                    return statuses[model]

            backend = TimeoutBackend()

            # WHEN waiting for both models
            with pytest.raises(JujuWaitTimeoutError) as exc_info:
                backend.wait_idle_multi_model(
                    [model_1, model_2],
                    timeout=timedelta(milliseconds=1),
                    count=3,
                )

            # THEN the timeout preserves details for every failing model
            assert (
                exc_info.value.wait_state.message
                == f"waiting for models: [{model_1.uri}, {model_2.uri}] to become idle"
            )
            assert f"{model_1.uri}::app" in exc_info.value.wait_state.noncompliant_applications
            assert f"{model_2.uri}::app/0" in exc_info.value.wait_state.noncompliant_unit_agents
            assert not exc_info.value.wait_state.insufficient_status_checks

        def test_multi_model_wait_propagates_unexpected_errors(self) -> None:
            # GIVEN a model whose status query fails unexpectedly
            class ErrorBackend(JubilantBackend):
                def status(self, model: JujuModelHandle) -> jubilant.Status:
                    if model.model == "model-2":
                        raise RuntimeError("status failed")
                    return StatusStub(
                        application_statuses={"app": "active"},
                        unit_workload_statuses={"app/0": "active"},
                        unit_juju_statuses={"app/0": "idle"},
                    ).status()

            backend = ErrorBackend()

            # WHEN / THEN the unexpected error is not converted or swallowed
            with pytest.raises(RuntimeError, match="status failed"):
                backend.wait_idle_multi_model(
                    [
                        JujuModelHandle(controller="test-controller", model="model-1"),
                        JujuModelHandle(controller="test-controller", model="model-2"),
                    ],
                    timeout=timedelta(seconds=10),
                    count=3,
                )

    class TestWaitApplicationSettled:
        def test_application_settled(self) -> None:
            # GIVEN
            wait_stub = WaitStub()
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN
            backend.wait_application_settled(TEST_MODEL, "my-app", timeout=timedelta(seconds=10))

            # THEN wait was called
            assert wait_stub.call_count == 1

        def test_timeout(self) -> None:
            # GIVEN
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_application_settled(TEST_MODEL, "my-app", timeout=timedelta(milliseconds=100))

    class TestWaitApplicationScaled:
        def test_application_scaled(self) -> None:
            # GIVEN
            wait_stub = WaitStub()
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN
            backend.wait_application_scaled(TEST_MODEL, "my-app", timeout=timedelta(seconds=10))

            # THEN wait was called
            assert wait_stub.call_count == 1

        def test_timeout(self) -> None:
            # GIVEN
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_application_scaled(TEST_MODEL, "my-app", timeout=timedelta(milliseconds=100))

    class TestWaitForUnitMessage:
        def test_unit_message(self) -> None:
            # GIVEN
            wait_stub = WaitStub()
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN
            backend.wait_for_unit_message(TEST_MODEL, "my-app/0", "my-message", timeout=timedelta(seconds=10))

            # THEN wait was called
            assert wait_stub.call_count == 1

        def test_timeout(self) -> None:
            # GIVEN
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_for_unit_message(TEST_MODEL, "my-unit", "my-message", timeout=timedelta(milliseconds=100))

    class TestWaitForRemoval:
        def test_removal(self) -> None:
            # GIVEN
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN
            backend.wait_for_removal(TEST_MODEL, ["my-app"], timeout=timedelta(seconds=10))

            # THEN status was called
            assert stub.call_count >= 1

        def test_timeout(self) -> None:
            # GIVEN
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_for_removal(TEST_MODEL, ["my-app"], timeout=timedelta(milliseconds=100))

    class TestWaitForRemovalOfIntegration:
        def test_removal_of_integration(self) -> None:
            # GIVEN
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # WHEN
            from juju import JujuIntegrationApplication

            endpoint_1 = JujuIntegrationApplication("app1", "endpoint1")
            endpoint_2 = JujuIntegrationApplication("app2", "endpoint2")
            backend.wait_for_removal_of_integration(TEST_MODEL, endpoint_1, endpoint_2, timeout=timedelta(seconds=10))

            # THEN status was called
            assert stub.call_count >= 1

        def test_timeout(self) -> None:
            # GIVEN
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            from juju import JujuIntegrationApplication

            endpoint_1 = JujuIntegrationApplication("app1", "endpoint1")
            endpoint_2 = JujuIntegrationApplication("app2", "endpoint2")
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_for_removal_of_integration(
                    TEST_MODEL, endpoint_1, endpoint_2, timeout=timedelta(milliseconds=100)
                )

    class TestRemoveSaas:
        class Client(JubilantClientStub):
            def __init__(self, app_endpoint_names: frozenset[str] = frozenset()) -> None:
                self.app_endpoint_names = app_endpoint_names
                self.cli_calls: list[tuple[str, ...]] = []
                super().__init__(client=self)

            def status(self) -> Any:
                return self

            @property
            def app_endpoints(self) -> dict[str, jubilant.statustypes.RemoteAppStatus]:
                return {
                    name: jubilant.statustypes.RemoteAppStatus(
                        url=f"neighbor-controller:admin/neighbor-model.{name}",
                        endpoints={"database": jubilant.statustypes.RemoteEndpoint(interface="db", role="provider")},
                    )
                    for name in self.app_endpoint_names
                }

            def cli(self, *args: str, **kwargs: Any) -> str:
                self.cli_calls.append(args)
                return ""

        def test_removes_saas_proxy_when_present(self) -> None:
            # GIVEN a SAAS proxy exists for the given alias
            client = self.Client(app_endpoint_names=frozenset({"neighbor-offer"}))
            backend = JubilantBackend(client)

            # WHEN
            backend.remove_saas(TEST_MODEL, "neighbor-offer")

            # THEN remove-saas was called for that alias
            assert client.cli_calls == [("remove-saas", "neighbor-offer")]

        def test_no_op_when_alias_is_not_a_saas_proxy(self) -> None:
            # GIVEN no SAAS proxy exists for the given alias (e.g. same-model integration)
            client = self.Client(app_endpoint_names=frozenset())
            backend = JubilantBackend(client)

            # WHEN
            backend.remove_saas(TEST_MODEL, "database")

            # THEN no CLI call was made
            assert client.cli_calls == []

    class TestWaitForRemovalOfSaas:
        class Client(JubilantClientStub):
            def __init__(self, app_endpoint_names: frozenset[str] = frozenset()) -> None:
                self.app_endpoint_names = app_endpoint_names
                super().__init__(client=self)

            def status(self) -> Any:
                return self

            @property
            def app_endpoints(self) -> dict[str, jubilant.statustypes.RemoteAppStatus]:
                return {
                    name: jubilant.statustypes.RemoteAppStatus(
                        url=f"neighbor-controller:admin/neighbor-model.{name}",
                        endpoints={"database": jubilant.statustypes.RemoteEndpoint(interface="db", role="provider")},
                    )
                    for name in self.app_endpoint_names
                }

        def test_returns_immediately_when_saas_already_removed(self) -> None:
            # GIVEN the SAAS proxy has already fully disappeared from status
            client = self.Client(app_endpoint_names=frozenset())
            backend = JubilantBackend(client)

            # WHEN / THEN no timeout is raised
            backend.wait_for_removal_of_saas(TEST_MODEL, "neighbor-offer", timeout=timedelta(milliseconds=100))

        def test_times_out_when_saas_still_present(self) -> None:
            # GIVEN the SAAS proxy for the alias being waited on is still present
            client = self.Client(app_endpoint_names=frozenset({"neighbor-offer"}))
            backend = JubilantBackend(client)

            # WHEN / THEN waiting on that exact alias times out
            with pytest.raises(JujuWaitTimeoutError) as excinfo:
                backend.wait_for_removal_of_saas(TEST_MODEL, "neighbor-offer", timeout=timedelta(milliseconds=100))
            assert "neighbor-offer" in excinfo.value.wait_state.noncompliant_applications

        def test_ignores_unrelated_saas_proxies(self) -> None:
            # GIVEN a different SAAS proxy is still present, but not the one being waited on
            client = self.Client(app_endpoint_names=frozenset({"some-other-offer"}))
            backend = JubilantBackend(client)

            # WHEN / THEN no timeout is raised for the unrelated alias
            backend.wait_for_removal_of_saas(TEST_MODEL, "neighbor-offer", timeout=timedelta(milliseconds=100))

    class TestWaitForRemovalOfUnits:
        def test_removal_of_units(self) -> None:
            # GIVEN
            wait_stub = WaitStub()
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN
            backend.wait_for_removal_of_units(TEST_MODEL, ["my-app"], timeout=timedelta(seconds=10))

            # THEN wait was called
            assert wait_stub.call_count == 1

        def test_timeout(self) -> None:
            # GIVEN
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN / THEN
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_for_removal_of_units(TEST_MODEL, ["my-app"], timeout=timedelta(milliseconds=100))

    class TestModelMigrationStatus:
        @dataclass
        class ShowModelStub:
            migration: str = ""
            error_stderr: str | None = None

            def show_model(self) -> jubilant.ModelInfo:
                if self.error_stderr is not None:
                    raise jubilant.CLIError(1, ["juju", "show-model"], "", self.error_stderr)
                return jubilant.ModelInfo(
                    name=MY_MODEL.model,
                    short_name=MY_MODEL.model,
                    model_uuid="model-uuid",
                    model_type="caas",
                    controller_uuid="controller-uuid",
                    controller_name=MY_MODEL.controller,
                    is_controller=False,
                    cloud="test-cloud",
                    life="alive",
                    status=jubilant.modeltypes.ModelStatusInfo(migration=self.migration),
                )

        @pytest.mark.parametrize(("migration", "expected"), [("aborted: boom", "aborted: boom"), ("", None)])
        def test_returns_latest_migration_status(self, migration: str, expected: str | None) -> None:
            stub = self.ShowModelStub(migration=migration)
            backend = JubilantBackend(JubilantClientStub(client=stub))

            assert backend.model_migration_status(MY_MODEL) == expected

        def test_returns_none_when_model_migrated_away(self) -> None:
            stub = self.ShowModelStub(error_stderr="ERROR model my-model has been migrated to controller other-ctrl\n")
            backend = JubilantBackend(JubilantClientStub(client=stub))

            assert backend.model_migration_status(MY_MODEL) is None

        def test_reraises_unrecognized_cli_error(self) -> None:
            stub = self.ShowModelStub(error_stderr="ERROR connection to controller lost\n")
            backend = JubilantBackend(JubilantClientStub(client=stub))

            with pytest.raises(jubilant.CLIError):
                backend.model_migration_status(MY_MODEL)

    class TestWaitForModelToExist:
        def test_returns_when_status_succeeds(self) -> None:
            # GIVEN a backend whose status() immediately succeeds
            stub = ModelExistsStub()
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN wait_for_model_to_exist is called
            backend.wait_for_model_to_exist(MY_MODEL, timeout=timedelta(seconds=10))

            # THEN status was called exactly once and the method returned without error
            assert stub.call_count == 1

        def test_retries_on_model_not_found_then_succeeds(self) -> None:
            # GIVEN a backend whose status() raises "not found" twice then succeeds
            stub = ModelExistsStub(
                error_stderr="ERROR model test-controller:my-model not found\n",
                max_errors=2,
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN wait_for_model_to_exist is called (sleep patched to avoid real delays)
            with patch("juju_jubilant.backend.time.sleep"):
                backend.wait_for_model_to_exist(
                    JujuModelHandle(controller="test-controller", model="my-model"), timeout=timedelta(seconds=10)
                )

            # THEN status was called three times (2 failures + 1 success)
            assert stub.call_count == 3

        def test_retries_on_model_migrating(self) -> None:
            # GIVEN a backend whose status() raises a "has been migrated to controller" error once
            stub = ModelExistsStub(
                error_stderr="ERROR model my-model has been migrated to controller other-ctrl\n",
                max_errors=1,
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN wait_for_model_to_exist is called
            with patch("juju_jubilant.backend.time.sleep"):
                backend.wait_for_model_to_exist(MY_MODEL, timeout=timedelta(seconds=10))

            # THEN the migration error was swallowed and status was retried until success
            assert stub.call_count == 2

        def test_retries_on_migration_in_progress(self) -> None:
            # GIVEN a backend whose status() raises a "migration in progress" error once
            stub = ModelExistsStub(
                error_stderr="ERROR migration in progress for model my-model\n",
                max_errors=1,
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN wait_for_model_to_exist is called
            with patch("juju_jubilant.backend.time.sleep"):
                backend.wait_for_model_to_exist(MY_MODEL, timeout=timedelta(seconds=10))

            # THEN the migration-in-progress error was swallowed and status was retried
            assert stub.call_count == 2

        def test_reraises_unrecognized_cli_error(self) -> None:
            # GIVEN a backend whose status() raises a CLIError unrelated to model availability
            stub = ModelExistsStub(
                error_stderr="ERROR connection to controller lost\n",
                max_errors=0,
            )
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN / THEN the unrecognized CLIError is re-raised immediately
            with pytest.raises(jubilant.CLIError):
                backend.wait_for_model_to_exist(MY_MODEL, timeout=timedelta(seconds=10))

            # AND status was only called once (no retries)
            assert stub.call_count == 1

        def test_raises_juju_wait_timeout_error_on_timeout(self) -> None:
            # GIVEN a backend whose status() always raises "not found"
            stub = ModelExistsStub(error_stderr="ERROR model test-controller:my-model not found\n", max_errors=0)
            backend = JubilantBackend(JubilantClientStub(client=stub))

            t0 = datetime(2025, 1, 1, 0, 0, 0)
            # WHEN wait_for_model_to_exist is called with datetime mocked to jump past the timeout
            with patch("juju_jubilant.backend.datetime") as mock_dt, patch("juju_jubilant.backend.time.sleep"):
                mock_dt.now.side_effect = [
                    t0,  # start
                    t0,  # iteration_start, loop 1 — within timeout
                    t0,  # elapsed, loop 1
                    t0 + timedelta(seconds=31),  # iteration_start, loop 2 — past timeout
                ]

                # THEN JujuWaitTimeoutError is raised and its message names the model
                with pytest.raises(JujuWaitTimeoutError) as exc_info:
                    backend.wait_for_model_to_exist(
                        JujuModelHandle(controller="test-controller", model="my-model"), timeout=timedelta(seconds=30)
                    )

            assert "my-model" in exc_info.value.wait_state.message

        def test_uses_default_timeout_when_none_given(self) -> None:
            # GIVEN a backend whose status() always raises "not found"
            stub = ModelExistsStub(error_stderr="ERROR model test-controller:my-model not found\n", max_errors=0)
            backend = JubilantBackend(JubilantClientStub(client=stub))

            t0 = datetime(2025, 1, 1, 0, 0, 0)
            # WHEN wait_for_model_to_exist is called with timeout=None and datetime mocked to jump
            # past the default_timeout (5 minutes)
            with patch("juju_jubilant.backend.datetime") as mock_dt, patch("juju_jubilant.backend.time.sleep"):
                mock_dt.now.side_effect = [
                    t0,  # start
                    t0,  # iteration_start, loop 1 — within timeout
                    t0,  # elapsed, loop 1
                    t0 + timedelta(minutes=6),  # iteration_start, loop 2 — past default 5-min timeout
                ]

                # THEN JujuWaitTimeoutError is raised, confirming the default timeout was used
                with pytest.raises(JujuWaitTimeoutError) as exc_info:
                    backend.wait_for_model_to_exist(
                        JujuModelHandle(controller="test-controller", model="my-model"), timeout=None
                    )

            assert "my-model" in exc_info.value.wait_state.message

    class TestWaitForApplicationRevision:
        def test_calls_wait_with_correct_parameters(self) -> None:
            # GIVEN a backend with mocked wait method
            wait_stub = WaitStub()
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN wait_for_application_revision is called
            backend.wait_for_application_revision(
                "myapp",
                expected_revision=42,
                timeout=timedelta(seconds=30),
                model=TEST_MODEL,
            )

            # THEN wait was called exactly once
            assert wait_stub.call_count == 1

        def test_timeout_raises_error(self) -> None:
            # GIVEN a backend whose wait raises a timeout
            wait_stub = WaitStub(raise_timeout=True)
            backend = JubilantBackend()
            backend.wait = wait_stub.wait

            # WHEN wait_for_application_revision is called
            # THEN JujuWaitTimeoutError is raised
            with pytest.raises(JujuWaitTimeoutError):
                backend.wait_for_application_revision(
                    "myapp",
                    expected_revision=42,
                    timeout=timedelta(seconds=5),
                    model=TEST_MODEL,
                )

        def test_ready_callback_with_matching_revision(self) -> None:
            # GIVEN a backend with a status that has the target application at the target revision
            stub = StatusStub(
                application_statuses={"myapp": "active"},
            )
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Capture the ready callback
            captured_ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]] | None = None

            def capture_wait(
                model: JujuModelHandle,
                ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]],
                **kwargs: Any,
            ) -> None:
                nonlocal captured_ready
                captured_ready = ready

            with patch.object(backend, "wait", side_effect=capture_wait):
                backend.wait_for_application_revision(
                    "myapp",
                    expected_revision=42,
                    timeout=timedelta(seconds=5),
                    model=TEST_MODEL,
                )

            # WHEN the ready callback is evaluated with a status where the app has the correct revision
            assert captured_ready is not None
            ready_status = jubilant.Status(
                model=jubilant.statustypes.ModelStatus(
                    name="test-model",
                    type="caas",
                    controller="test",
                    cloud="test",
                    version="3.0.0",
                ),
                machines={},
                apps={
                    "myapp": jubilant.statustypes.AppStatus(
                        charm="myapp-charm",
                        charm_rev=42,
                        exposed=False,
                        app_status=jubilant.statustypes.StatusInfo(current="active", message=""),
                        units={},
                        relations={},
                        endpoint_bindings={},
                        charm_name="myapp-charm",
                        charm_origin="charmhub",
                    )
                },
            )
            result, _ = captured_ready(ready_status)

            # THEN the callback returns True
            assert result is True

        def test_ready_callback_with_mismatched_revision(self) -> None:
            # GIVEN a backend with a status that has the target application at a different revision
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Capture the ready callback
            captured_ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]] | None = None

            def capture_wait(
                model: JujuModelHandle,
                ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]],
                **kwargs: Any,
            ) -> None:
                nonlocal captured_ready
                captured_ready = ready

            with patch.object(backend, "wait", side_effect=capture_wait):
                backend.wait_for_application_revision(
                    "myapp",
                    expected_revision=42,
                    timeout=timedelta(seconds=5),
                    model=TEST_MODEL,
                )

            # WHEN the ready callback is evaluated with a status where the app has a different revision
            assert captured_ready is not None
            ready_status = jubilant.Status(
                model=jubilant.statustypes.ModelStatus(
                    name="test-model",
                    type="caas",
                    controller="test",
                    cloud="test",
                    version="3.0.0",
                ),
                machines={},
                apps={
                    "myapp": jubilant.statustypes.AppStatus(
                        charm="myapp-charm",
                        charm_rev=41,
                        exposed=False,
                        app_status=jubilant.statustypes.StatusInfo(current="active", message=""),
                        units={},
                        relations={},
                        endpoint_bindings={},
                        charm_name="myapp-charm",
                        charm_origin="charmhub",
                    )
                },
            )
            result, _ = captured_ready(ready_status)

            # THEN the callback returns False
            assert result is False

        def test_ready_callback_with_missing_application(self) -> None:
            # GIVEN a backend with an empty model (no applications)
            stub = StatusStub()
            client = JubilantClientStub(client=stub)
            backend = JubilantBackend(client)

            # Capture the ready callback
            captured_ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]] | None = None

            def capture_wait(
                model: JujuModelHandle,
                ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]],
                **kwargs: Any,
            ) -> None:
                nonlocal captured_ready
                captured_ready = ready

            with patch.object(backend, "wait", side_effect=capture_wait):
                backend.wait_for_application_revision(
                    "myapp",
                    expected_revision=42,
                    timeout=timedelta(seconds=5),
                    model=TEST_MODEL,
                )

            # WHEN the ready callback is evaluated with a status where the app is missing
            assert captured_ready is not None
            ready_status = jubilant.Status(
                model=jubilant.statustypes.ModelStatus(
                    name="test-model",
                    type="caas",
                    controller="test",
                    cloud="test",
                    version="3.0.0",
                ),
                machines={},
                apps={},  # No applications
            )
            result, _ = captured_ready(ready_status)

            # THEN the callback returns False
            assert result is False

    class TestAddSecret:
        @dataclass
        class AddSecretStub:
            secrets: dict[str, dict[str, str]] = field(default_factory=dict)
            secret_uri: str = "secret:test-secret-id"

            def add_secret(self, name: str, content: dict[str, str]) -> jubilant.SecretURI:
                self.secrets[name] = content
                return jubilant.SecretURI(self.secret_uri)

        def test(self) -> None:
            # GIVEN
            client = JubilantClientStub(client=self.AddSecretStub())

            # WHEN
            secret_id = JubilantBackend(client).add_secret(TEST_MODEL, "my-secret", {"key": "value"})

            # THEN
            assert secret_id == "test-secret-id"
            # AND
            assert client.client.secrets["my-secret"] == {"key": "value"}

    class TestReadSecret:
        def test(self) -> None:
            # GIVEN
            client = JubilantClientStub(
                client=JubilantCliStub(
                    results={
                        (
                            "show-secret",
                            "my-secret",
                            "--reveal",
                            "--format=yaml",
                        ): yaml.dump(
                            {
                                "my-secret": {
                                    "content": {
                                        "my-key": "my-value",
                                    }
                                }
                            }
                        )
                    }
                )
            )

            # WHEN
            content = JubilantBackend(client).read_secret(TEST_MODEL, "my-secret")

            # THEN
            assert content == {"my-key": "my-value"}

    class TestGrantSecret:
        def test(self) -> None:
            # GIVEN
            client = JubilantClientStub(client=JubilantCliStub())

            # WHEN
            JubilantBackend(client).grant_secret(TEST_MODEL, "my-secret", "my-application")

            # THEN
            assert ("grant-secret", "my-secret", "my-application") in client.client.executions

    class TestRemoveSecret:
        def test(self) -> None:
            # GIVEN
            client = JubilantClientStub(client=JubilantCliStub())

            # WHEN
            JubilantBackend(client).remove_secret(TEST_MODEL, "my-secret")

            # THEN
            assert ("remove-secret", "my-secret") in client.client.executions

        @pytest.mark.parametrize(
            ("stderr", "expected_error"),
            [
                ('ERROR secret "my-secret" not found\n', JujuSecretNotFoundError),
                (
                    'ERROR getting user secret for label "my-secret": secret with label "my-secret" not found\n',
                    JujuSecretNotFoundError,
                ),
                ('ERROR getting user secret for label "my-secret": permission denied\n', jubilant.CLIError),
                ('ERROR model "test-model" not found\n', jubilant.CLIError),
            ],
        )
        def test_error_translation(self, stderr: str, expected_error: type[Exception]) -> None:
            # GIVEN
            class FailingJuju(JubilantCliStub):
                def cli(self, *args: str, **kwargs: Any) -> str:
                    raise jubilant.CLIError(1, ["juju", *args], "", stderr)

            backend = JubilantBackend(JubilantClientStub(client=FailingJuju()))

            # WHEN/THEN
            with pytest.raises(expected_error):
                backend.remove_secret(TEST_MODEL, "my-secret")

    class TestDeployApplication:
        @dataclass
        class DeployStub:
            charm: str | None = None
            app: str | None = None

            def deploy(
                self,
                charm: str,
                app: str | None = None,
                config: Any = None,
                trust: bool = False,
                force: bool = False,
                channel: str | None = None,
                revision: int | None = None,
                base: str | None = None,
            ) -> None:
                self.charm = charm
                self.app = app
                self.config = config
                self.revision = revision
                self.base = base

        def test(self) -> None:
            # GIVEN
            stub = self.DeployStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            JubilantBackend(client).deploy_application(
                TEST_MODEL,
                charm="my-charm",
                application="my-app",
                config={"setting": "value"},
                revision=82,
                base="ubuntu@26.04",
            )

            # THEN
            assert stub.charm == "my-charm"
            assert stub.app == "my-app"
            assert stub.config == {"setting": "value"}
            assert stub.revision == 82
            assert stub.base == "ubuntu@26.04"

    class TestConfigureApplication:
        @dataclass
        class ConfigStub:
            app: str | None = None
            values: dict[str, str] = field(default_factory=dict)

            def config(self, app: str, values: dict[str, str]) -> None:
                self.app = app
                self.values = values

        def test(self) -> None:
            # GIVEN
            stub = self.ConfigStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            JubilantBackend(client).configure_application(TEST_MODEL, "my-app", {"k": "v"})

            # THEN
            assert stub.app == "my-app"
            assert stub.values == {"k": "v"}

    class TestScp:
        @dataclass
        class ModelStub:
            type: str = "kubernetes"
            cloud: str = "test-cloud"

        @dataclass
        class ScpStub:
            args: list[str] = field(default_factory=list)
            model: Any = None
            version_str: str = "4.0.16"

            def show_model(self) -> Any:
                return self.model

            def version(self) -> str:
                return self.version_str

            def cli(self, *args: str) -> None:
                self.args = list(args)

        @dataclass(frozen=True)
        class Params:
            version: str
            model_type: str
            options: tuple[str, ...]

        @pytest.mark.parametrize(
            "params",
            [
                Params("3.6.29", "kubernetes", ()),
                Params("4.0.16", "kubernetes", ()),
                Params("4.1-beta3-048d091", "kubernetes", ("--direct",)),
                Params("4.2.0", "kubernetes", ("--direct",)),
                Params("4.1-beta3-048d091", "machine", ("--", "-r")),
            ],
        )
        def test_transport(self, tmp_path: Path, params: Params) -> None:
            # GIVEN
            stub = self.ScpStub(version_str=params.version)
            stub.model = self.ModelStub(type=params.model_type)
            client = JubilantClientStub(client=stub)
            source = tmp_path / "a"
            source.write_text("")

            # WHEN
            with patch("pathlib.Path.home", return_value=tmp_path):
                JubilantBackend(client).scp(TEST_MODEL, source=str(source), destination="b")

            # THEN
            assert stub.args == ["scp", *params.options, str(source), "b"]

        def test_non_k8s_model_specifies_recursive(self, tmp_path: Path) -> None:
            # GIVEN
            stub = self.ScpStub()
            stub.model = self.ModelStub(type="not-kubernetes")
            client = JubilantClientStub(client=stub)
            source = tmp_path / "a"
            source.write_text("")

            # WHEN
            with patch("pathlib.Path.home", return_value=tmp_path):
                JubilantBackend(client).scp(TEST_MODEL, source=str(source), destination="b")

            # THEN
            assert stub.args == ["scp", "--", "-r", str(source), "b"]

        def test_out_of_home_file_is_staged(self, tmp_path: Path) -> None:
            # GIVEN a source file outside $HOME (e.g. /project/validator.py)
            home_dir = tmp_path / "home"
            home_dir.mkdir()
            source_file = tmp_path / "project" / "validator.py"
            source_file.parent.mkdir()
            source_file.write_text("# content")

            stub = self.ScpStub(version_str="4.1-beta3")
            stub.model = self.ModelStub(type="kubernetes")
            client = JubilantClientStub(client=stub)

            # WHEN
            with patch("pathlib.Path.home", return_value=home_dir):
                JubilantBackend(client).scp(TEST_MODEL, source=str(source_file), destination="unit/0:/tmp/")

            # THEN scp was called with a staged copy inside home_dir with the same filename
            assert stub.args[:2] == ["scp", "--direct"]
            staged_source = Path(stub.args[-2])
            assert staged_source.is_relative_to(home_dir)
            assert staged_source.name == source_file.name

        def test_out_of_home_directory_is_staged(self, tmp_path: Path) -> None:
            # GIVEN a source directory outside $HOME (e.g. /project/mypackage/)
            home_dir = tmp_path / "home"
            home_dir.mkdir()
            source_dir = tmp_path / "project" / "mypackage"
            source_dir.mkdir(parents=True)
            (source_dir / "file.py").write_text("# content")

            stub = self.ScpStub(version_str="4.1-beta3")
            stub.model = self.ModelStub(type="kubernetes")
            client = JubilantClientStub(client=stub)

            # WHEN
            with patch("pathlib.Path.home", return_value=home_dir):
                JubilantBackend(client).scp(TEST_MODEL, source=str(source_dir), destination="unit/0:/tmp/")

            # THEN scp was called with a staged copy inside home_dir with the same directory name
            assert stub.args[:2] == ["scp", "--direct"]
            staged_source = Path(stub.args[-2])
            assert staged_source.is_relative_to(home_dir)
            assert staged_source.name == source_dir.name

    class TestSsh:
        @dataclass
        class SshStub:
            target: str = ""
            command: str = ""
            version_str: str = "4.0.16"
            model_type: str = "kubernetes"
            options: tuple[str, ...] = ()
            timeout: float | None = None

            def show_model(self) -> ModelInfoStub:
                return ModelInfoStub(type=self.model_type, cloud="test-cloud")

            def version(self) -> str:
                return self.version_str

            def _cli(self, *args: str, timeout: float | None = None) -> tuple[str, str]:
                assert args[0] == "ssh"
                self.options = tuple(args[1:-2])
                self.target, self.command = args[-2:]
                self.timeout = timeout
                return "output", ""

        @dataclass(frozen=True)
        class Params:
            version: str
            model_type: str
            options: tuple[str, ...]

        @pytest.mark.parametrize(
            "params",
            [
                Params("3.6.29", "kubernetes", ()),
                Params("4.0.16", "kubernetes", ()),
                Params("4.1-beta3-048d091", "kubernetes", ("--direct",)),
                Params("4.2.0", "kubernetes", ("--direct",)),
                Params("4.1-beta3-048d091", "machine", ()),
            ],
        )
        @pytest.mark.parametrize("timeout", [None, 7.5])
        def test_transport(self, params: Params, timeout: float | None) -> None:
            # GIVEN
            stub = self.SshStub(version_str=params.version, model_type=params.model_type)
            client = JubilantClientStub(client=stub)

            # WHEN
            result = JubilantBackend(client).ssh(TEST_MODEL, application="my-app", command="ls -l", timeout=timeout)

            # THEN
            assert stub.target == "my-app"
            assert stub.command == "ls -l"
            assert stub.options == params.options
            assert stub.timeout == timeout
            assert result == "output"

    class TestExecUnit:
        @staticmethod
        def _exec_yaml(unit: str, return_code: int, stdout: str = "", stderr: str = "") -> str:
            return yaml.dump(
                {
                    unit: {
                        "id": "1",
                        "status": "completed",
                        "results": {
                            "return-code": return_code,
                            "stdout": stdout,
                            "stderr": stderr,
                        },
                    }
                }
            )

        @dataclass
        class ExecCliStub:
            calls: list[tuple[str, ...]] = field(default_factory=list)
            response: str = ""
            fail_with_task_error: bool = False
            juju_version: str = "3.6.1-ubuntu-amd64"

            def cli(self, *args: str) -> str:
                self.calls.append(tuple(args))
                if self.fail_with_task_error:
                    raise jubilant.CLIError(1, ["juju"], self.response, "ERROR the following task failed")
                return self.response

            def version(self) -> str:
                return self.juju_version

        # Stub that provides both cli() (for exec) and status() (for leader resolution).
        class ExecAndStatusStub:
            class _UnitInfo:
                def __init__(self, leader: bool) -> None:
                    self.leader = leader

            class _AppStatus:
                def __init__(self, units: dict[str, Any]) -> None:
                    self.units = units

            class _Status:
                def __init__(self, apps: dict[str, Any]) -> None:
                    self.apps = apps

            def __init__(self, cli_response: str, leader_units: dict[str, str]) -> None:
                """
                cli_response: YAML string to return from cli()
                leader_units: mapping of app_name -> leader unit name (e.g. {"myapp": "myapp/1"})
                """
                self.cli_response = cli_response
                self.leader_units = leader_units
                self.cli_calls: list[tuple[str, ...]] = []

            def cli(self, *args: str) -> str:
                self.cli_calls.append(tuple(args))
                return self.cli_response

            def status(self) -> Any:
                apps = {}
                for app_name, leader_unit in self.leader_units.items():
                    # Build a two-unit app where the specified unit is the leader.
                    other_unit = f"{app_name}/0" if leader_unit != f"{app_name}/0" else f"{app_name}/1"
                    apps[app_name] = self._AppStatus(
                        {
                            other_unit: self._UnitInfo(leader=False),
                            leader_unit: self._UnitInfo(leader=True),
                        }
                    )
                return self._Status(apps)

        def test_exec_success(self) -> None:
            # GIVEN a successful exec
            stub = self.ExecCliStub(response=self._exec_yaml("myapp/0", 0, stdout="hello\n"))
            client = JubilantClientStub(client=stub)

            # WHEN
            result = JubilantBackend(client).exec_unit(TEST_MODEL, "myapp/0", "echo hello")

            # THEN _exec prepends "exec", "--format", "yaml" before the unit args
            assert stub.calls == [("exec", "--format", "yaml", "--unit", "myapp/0", "--", "echo hello")]
            assert result.return_code == 0
            assert result.stdout == "hello\n"
            assert result.stderr == ""

        def test_exec_with_operator(self) -> None:
            # GIVEN a Juju 3 backend
            stub = self.ExecCliStub(
                response=self._exec_yaml("myapp/0", 0, stdout="hello\n"),
                juju_version="3.6.1-ubuntu-amd64",
            )
            client = JubilantClientStub(client=stub)

            # WHEN operator=True is passed
            result = JubilantBackend(client).exec_unit(TEST_MODEL, "myapp/0", "echo hello", operator=True)

            # THEN --operator appears after --unit but before "--"
            assert stub.calls == [("exec", "--format", "yaml", "--unit", "myapp/0", "--operator", "--", "echo hello")]
            assert result.return_code == 0

        def test_exec_with_operator_on_juju4_warns(self) -> None:
            # GIVEN a Juju 4 backend
            stub = self.ExecCliStub(
                response=self._exec_yaml("myapp/0", 0, stdout="hello\n"),
                juju_version="4.0.0-ubuntu-amd64",
            )
            client = JubilantClientStub(client=stub)

            # WHEN operator=True is passed
            import warnings

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                JubilantBackend(client).exec_unit(TEST_MODEL, "myapp/0", "echo hello", operator=True)

            # THEN a warning is emitted and --operator is NOT passed
            assert len(caught) == 1
            assert "--operator" in str(caught[0].message)
            assert stub.calls == [("exec", "--format", "yaml", "--unit", "myapp/0", "--", "echo hello")]

        def test_exec_nonzero_return_code(self) -> None:
            # GIVEN a command that exits non-zero (juju exec raises CLIError with "task failed")
            stub = self.ExecCliStub(
                response=self._exec_yaml("myapp/0", 1, stderr="command not found"),
                fail_with_task_error=True,
            )
            client = JubilantClientStub(client=stub)

            # WHEN
            result = JubilantBackend(client).exec_unit(TEST_MODEL, "myapp/0", "bad-cmd")

            # THEN the non-zero return code is returned, not raised
            assert result.return_code == 1
            assert result.stderr == "command not found"

        def test_exec_with_leader_resolves_via_status(self) -> None:
            # GIVEN: output is keyed by the resolved unit "myapp/1" (juju replaces "leader" in output)
            stub = self.ExecAndStatusStub(
                cli_response=self._exec_yaml("myapp/1", 0, stdout="leader output\n"),
                leader_units={"myapp": "myapp/1"},
            )
            client = JubilantClientStub(client=stub)

            # WHEN exec_unit is called with "app/leader"
            result = JubilantBackend(client).exec_unit(TEST_MODEL, "myapp/leader", "echo hello")

            # THEN the resolved leader unit's output is returned
            assert result.return_code == 0
            assert result.stdout == "leader output\n"

        def test_exec_leader_not_found_raises(self) -> None:
            # GIVEN a status where no unit has leader=True
            class NoLeaderStub:
                class _UnitInfo:
                    leader = False

                class _AppStatus:
                    def __init__(self) -> None:
                        self.units: dict[str, Any] = {"myapp/0": NoLeaderStub._UnitInfo()}

                class _Status:
                    def __init__(self) -> None:
                        self.apps: dict[str, Any] = {"myapp": NoLeaderStub._AppStatus()}

                def cli(self, *args: str) -> str:
                    # Return valid YAML so _exec succeeds; leader resolution happens after
                    return yaml.dump(
                        {
                            "myapp/0": {
                                "id": "1",
                                "status": "completed",
                                "results": {"return-code": 0, "stdout": "", "stderr": ""},
                            }
                        }
                    )

                def status(self) -> Any:
                    return self._Status()

            client = JubilantClientStub(client=NoLeaderStub())

            # WHEN / THEN
            with pytest.raises(KeyError, match="No leader found for application 'myapp'"):
                JubilantBackend(client).exec_unit(TEST_MODEL, "myapp/leader", "echo hello")

    class TestUnitIp:
        class Unit:
            def __init__(self, address: str = "", public_address: str = "", leader: bool = False) -> None:
                self.address = address
                self.public_address = public_address
                self.leader = leader

        class AppStatus:
            def __init__(self, units: dict[str, "TestJubilantBackend.TestUnitIp.Unit"]) -> None:
                self.units = units

        class ModelStatus:
            def __init__(self) -> None:
                self.apps = {
                    "my-app": TestJubilantBackend.TestUnitIp.AppStatus(
                        {
                            "my-app/0": TestJubilantBackend.TestUnitIp.Unit(address="10.0.0.1"),
                            "my-app/1": TestJubilantBackend.TestUnitIp.Unit(address="10.0.0.2", leader=True),
                        }
                    ),
                    "machine-app": TestJubilantBackend.TestUnitIp.AppStatus(
                        {
                            "machine-app/0": TestJubilantBackend.TestUnitIp.Unit(public_address="10.1.0.1"),
                            "machine-app/1": TestJubilantBackend.TestUnitIp.Unit(
                                public_address="10.1.0.2", leader=True
                            ),
                        }
                    ),
                }

        class StatusStub:
            def status(self) -> "TestJubilantBackend.TestUnitIp.ModelStatus":
                return TestJubilantBackend.TestUnitIp.ModelStatus()

        def test_by_unit_id(self) -> None:
            # GIVEN
            stub = self.StatusStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            ip = JubilantBackend(client).unit_ip(TEST_MODEL, "my-app/0")

            # THEN
            assert ip == "10.0.0.1"

        def test_by_leader(self) -> None:
            # GIVEN
            stub = self.StatusStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            ip = JubilantBackend(client).unit_ip(TEST_MODEL, "my-app/leader")

            # THEN
            assert ip == "10.0.0.2"

        def test_not_found(self) -> None:
            # GIVEN
            stub = self.StatusStub()
            client = JubilantClientStub(client=stub)

            # WHEN / THEN
            try:
                JubilantBackend(client).unit_ip(TEST_MODEL, "my-app/99")
            except KeyError as e:
                assert "my-app/99" in str(e)
            else:
                assert False, "Expected KeyError"

        def test_by_unit_id_public_address(self) -> None:
            # GIVEN a machine unit that exposes public-address rather than address (LXD/OpenStack)
            stub = self.StatusStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            ip = JubilantBackend(client).unit_ip(TEST_MODEL, "machine-app/0")

            # THEN the public address is returned
            assert ip == "10.1.0.1"

        def test_by_leader_public_address(self) -> None:
            # GIVEN a machine unit leader that exposes public-address rather than address
            stub = self.StatusStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            ip = JubilantBackend(client).unit_ip(TEST_MODEL, "machine-app/leader")

            # THEN the public address is returned
            assert ip == "10.1.0.2"

    class TestListApplications:
        class StatusStub:
            def __init__(self, charm: str, charm_rev: int) -> None:
                self.apps = {
                    "my-app": jubilant.statustypes.AppStatus(
                        charm=charm,
                        charm_origin="charmhub",
                        charm_name=charm,
                        charm_rev=charm_rev,
                        exposed=True,
                    )
                }

        class ModelStatus:
            def __init__(self, charm: str, charm_rev: int) -> None:
                self.apps = TestJubilantBackend.TestListApplications.StatusStub(charm, charm_rev).apps

        class StatusStubClient:
            def status(self) -> "TestJubilantBackend.TestListApplications.ModelStatus":
                return TestJubilantBackend.TestListApplications.ModelStatus("my-charm", 1)

        class ModelStub:
            client: "TestJubilantBackend.TestListApplications.StatusStubClient"

            def __init__(self, client: "TestJubilantBackend.TestListApplications.StatusStubClient") -> None:
                self.client = client

            def status(self) -> "TestJubilantBackend.TestListApplications.ModelStatus":
                return self.client.status()

        def test(self) -> None:
            # GIVEN
            client = JubilantClientStub(client=self.ModelStub(client=self.StatusStubClient()))

            # WHEN
            applications = JubilantBackend(client).list_applications(TEST_MODEL)

            # THEN
            assert len(applications) == 1
            app_info = applications["my-app"]
            assert app_info.charm == "my-charm"
            assert app_info.revision == 1
            assert app_info.channel is None

        def test_with_channel(self) -> None:
            # GIVEN
            class ModelStatusWithChannel:
                def __init__(self) -> None:
                    self.apps = {
                        "my-app": jubilant.statustypes.AppStatus(
                            charm="my-charm",
                            charm_origin="charmhub",
                            charm_name="my-charm",
                            charm_rev=1,
                            charm_channel="1.0/stable",
                            exposed=False,
                        )
                    }

            class StatusStubClientWithChannel:
                def status(self) -> ModelStatusWithChannel:
                    return ModelStatusWithChannel()

            class ModelStubWithChannel:
                def __init__(self) -> None:
                    self.client = StatusStubClientWithChannel()

                def status(self) -> ModelStatusWithChannel:
                    return self.client.status()

            client = JubilantClientStub(client=ModelStubWithChannel())

            # WHEN
            applications = JubilantBackend(client).list_applications(TEST_MODEL)

            # THEN
            assert len(applications) == 1
            app_info = applications["my-app"]
            assert app_info.charm == "my-charm"
            assert app_info.revision == 1
            assert app_info.channel == CharmChannel(track="1.0", risk="stable", branch="")

        def test_with_base(self) -> None:
            # GIVEN
            class ModelStatusWithBase:
                def __init__(self) -> None:
                    self.apps = {
                        "my-app": jubilant.statustypes.AppStatus(
                            charm="my-charm",
                            charm_origin="charmhub",
                            charm_name="my-charm",
                            charm_rev=1,
                            exposed=False,
                            base=jubilant.statustypes.FormattedBase(name="ubuntu", channel="22.04"),
                        )
                    }

            class StatusStubClientWithBase:
                def status(self) -> ModelStatusWithBase:
                    return ModelStatusWithBase()

            class ModelStubWithBase:
                def __init__(self) -> None:
                    self.client = StatusStubClientWithBase()

                def status(self) -> ModelStatusWithBase:
                    return self.client.status()

            client = JubilantClientStub(client=ModelStubWithBase())

            # WHEN
            applications = JubilantBackend(client).list_applications(TEST_MODEL)

            # THEN
            assert len(applications) == 1
            app_info = applications["my-app"]
            assert app_info.charm == "my-charm"
            assert app_info.revision == 1
            assert app_info.base == "22.04"

        def test_without_base(self) -> None:
            # GIVEN a status where jubilant did not resolve a base (e.g. app still settling)
            client = JubilantClientStub(client=self.ModelStub(client=self.StatusStubClient()))

            # WHEN
            applications = JubilantBackend(client).list_applications(TEST_MODEL)

            # THEN base is None rather than silently propagating a stale/wrong value
            app_info = applications["my-app"]
            assert app_info.base is None

    class TestListConsumedOffers:
        class Client(JubilantClientStub):
            def __init__(self) -> None:
                super().__init__(client=self)

            def status(self) -> Any:
                return self

            @property
            def app_endpoints(self) -> dict[str, jubilant.statustypes.RemoteAppStatus]:
                return {
                    "consumed-offer": jubilant.statustypes.RemoteAppStatus(
                        url="neighbor-controller:admin/neighbor-model.neighbor-offer",
                        endpoints={
                            "database": jubilant.statustypes.RemoteEndpoint(interface="database", role="provider")
                        },
                    )
                }

        def test(self) -> None:
            # GIVEN
            client = self.Client()

            # WHEN
            consumed_offers = JubilantBackend(client).list_consumed_offers(TEST_MODEL)

            # THEN
            assert consumed_offers == {
                "consumed-offer": JujuConsumedOfferInfo(
                    url="neighbor-controller:admin/neighbor-model.neighbor-offer",
                    endpoints=frozenset(["database"]),
                )
            }

    class TestResolveConsumedOfferApplication:
        class OfferingStatusStub:
            def __init__(self, offers: dict[str, jubilant.statustypes.OfferStatus], apps: dict[str, Any]) -> None:
                self.offers = offers
                self.apps = apps

        class RecordingClient(JubilantClientStub):
            """Records every model requested via ``model()``, so tests can assert the owner-
            qualified model reference used to query the offering model's status."""

            def __init__(
                self,
                status: "TestJubilantBackend.TestResolveConsumedOfferApplication.OfferingStatusStub | None" = None,
                cli_error: jubilant.CLIError | None = None,
            ) -> None:
                super().__init__(client=self)
                self.requested_models: list[JujuModelHandle] = []
                # The exact URI string JubilantClient.model() would hand to jubilant.Juju(model=...),
                # since JujuModelHandle equality intentionally ignores owner (it's addressing-only,
                # not part of a model's identity), so asserting on the handle alone wouldn't catch a
                # regression that dropped the owner from the actual CLI-facing address.
                self.requested_uris: list[str] = []
                self._status = status
                self._cli_error = cli_error

            def model(self, model: JujuModelHandle | None) -> Any:
                assert model is not None
                self.requested_models.append(model)
                self.requested_uris.append(model.uri)
                return self

            def status(self) -> Any:
                if self._cli_error is not None:
                    raise self._cli_error
                return self._status

        OFFER = JujuConsumedOfferInfo(
            url="other-controller:admin/other-model.postgresql-k8s", endpoints=frozenset({"database"})
        )

        def test_resolves_application_via_owner_qualified_offering_model_status(self) -> None:
            # GIVEN a consumed offer whose offering model reports the backing application
            offering_status = self.OfferingStatusStub(
                offers={
                    "postgresql-k8s": jubilant.statustypes.OfferStatus(
                        app="postgresql-k8s", endpoints={}, charm="ch:amd64/postgresql-k8s-495"
                    )
                },
                apps={
                    "postgresql-k8s": jubilant.statustypes.AppStatus(
                        charm="postgresql-k8s",
                        charm_origin="charmhub",
                        charm_name="postgresql-k8s",
                        charm_rev=495,
                        exposed=False,
                    )
                },
            )
            client = self.RecordingClient(status=offering_status)

            # WHEN resolving the application behind the offer
            result = JubilantBackend(client).resolve_consumed_offer_application(self.OFFER)

            # THEN the resolved application matches the offering model's status
            assert result == JujuApplicationInfo(charm="postgresql-k8s", revision=495)
            # AND the offering model was queried qualified with its owner (not just the bare model
            # name), since the offering model's owner may differ from the current user
            assert client.requested_models == [
                JujuModelHandle(controller="other-controller", model="other-model", owner="admin")
            ]
            # AND the actual address handed to the Juju CLI includes the owner (JujuModelHandle
            # equality intentionally ignores owner, so this checks the real addressing behavior)
            assert client.requested_uris == ["other-controller:admin/other-model"]

        def test_returns_none_for_unparseable_offer_url(self) -> None:
            # GIVEN a consumed offer with a malformed URL
            offer = JujuConsumedOfferInfo(url="not-a-valid-url", endpoints=frozenset({"database"}))
            client = self.RecordingClient()

            # WHEN/THEN resolution fails gracefully, without ever querying a model
            assert JubilantBackend(client).resolve_consumed_offer_application(offer) is None
            assert client.requested_models == []

        def test_returns_none_when_offer_missing_from_offering_status(self) -> None:
            # GIVEN the offering model's status no longer lists the offer (e.g. it was removed)
            offering_status = self.OfferingStatusStub(offers={}, apps={})
            client = self.RecordingClient(status=offering_status)

            # WHEN/THEN resolution fails gracefully
            assert JubilantBackend(client).resolve_consumed_offer_application(self.OFFER) is None

        def test_returns_none_when_offering_application_missing_from_offering_status(self) -> None:
            # GIVEN the offer references an application no longer present in the offering model
            offering_status = self.OfferingStatusStub(
                offers={
                    "postgresql-k8s": jubilant.statustypes.OfferStatus(
                        app="postgresql-k8s", endpoints={}, charm="ch:amd64/postgresql-k8s-495"
                    )
                },
                apps={},
            )
            client = self.RecordingClient(status=offering_status)

            # WHEN/THEN resolution fails gracefully
            assert JubilantBackend(client).resolve_consumed_offer_application(self.OFFER) is None

        def test_returns_none_when_offering_model_unreachable(self) -> None:
            # GIVEN the offering controller/model can't be reached
            client = self.RecordingClient(
                cli_error=jubilant.CLIError(returncode=1, cmd=["juju", "status"], output="", stderr="ERROR timeout")
            )

            # WHEN/THEN resolution fails gracefully rather than propagating the CLI error
            assert JubilantBackend(client).resolve_consumed_offer_application(self.OFFER) is None

    class TestListIntegrations:
        class CliStub:
            def __init__(self, status_output: str) -> None:
                self.status_output = status_output

            def cli(self, *args: str) -> str:
                if args == ("status", "--integrations", "--format", "tabular"):
                    return self.status_output
                return ""

        @dataclass
        class Params:
            label: str
            status_output: str
            expected_count: int
            expected_integrations: list[dict[str, str]] = field(default_factory=list)

        test_cases = [
            Params(
                label="parses_tabular_status",
                status_output=STATUS_WITH_SINGLE_INTEGRATION,
                expected_count=1,
                expected_integrations=[
                    {
                        "provider_app": "database",
                        "provider_endpoint": "db",
                        "requirer_app": "webapp",
                        "requirer_endpoint": "database",
                        "interface": "pgsql",
                    }
                ],
            ),
            Params(
                label="parses_juju_4_1_relation_header",
                status_output=STATUS_WITH_SINGLE_RELATION_JUJU_4_1,
                expected_count=1,
                expected_integrations=[
                    {
                        "provider_app": "database",
                        "provider_endpoint": "db",
                        "requirer_app": "webapp",
                        "requirer_endpoint": "database",
                        "interface": "pgsql",
                    }
                ],
            ),
            Params(
                label="skips_peer_integrations",
                status_output=STATUS_WITH_PEER_INTEGRATION,
                expected_count=0,
            ),
            Params(
                label="handles_multiple_integrations",
                status_output=STATUS_WITH_MULTIPLE_INTEGRATIONS,
                expected_count=2,
                expected_integrations=[
                    {
                        "provider_app": "cache",
                        "provider_endpoint": "cache",
                        "requirer_app": "webapp",
                        "requirer_endpoint": "redis",
                        "interface": "redis",
                    },
                    {
                        "provider_app": "database",
                        "provider_endpoint": "db",
                        "requirer_app": "webapp",
                        "requirer_endpoint": "database",
                        "interface": "pgsql",
                    },
                ],
            ),
            Params(
                label="returns_empty_set_when_no_integrations",
                status_output=STATUS_WITH_NO_INTEGRATIONS,
                expected_count=0,
            ),
            Params(
                label="empty_model",
                status_output=STATUS_EMPTY_MODEL,
                expected_count=0,
            ),
            Params(
                label="model_with_app_but_no_integration_section",
                status_output=STATUS_NO_INTEGRATION_SECTION,
                expected_count=0,
            ),
            Params(
                label="collects_multiple_integrations_with_message",
                status_output=STATUS_WITH_MULTIPLE_INTEGRATIONS_MESSAGE,
                expected_count=2,
                expected_integrations=[
                    {
                        "provider_app": "cache",
                        "provider_endpoint": "cache",
                        "requirer_app": "webapp",
                        "requirer_endpoint": "redis",
                        "interface": "redis",
                    },
                    {
                        "provider_app": "database",
                        "provider_endpoint": "db",
                        "requirer_app": "webapp",
                        "requirer_endpoint": "database",
                        "interface": "pgsql",
                    },
                ],
            ),
        ]

        @pytest.mark.parametrize("params", test_cases, ids=[params.label for params in test_cases])
        def test(self, params: Params) -> None:
            # GIVEN a client with status output
            client = JubilantClientStub(client=self.CliStub(params.status_output))

            # WHEN list_integrations is called
            integrations = JubilantBackend(client).list_integrations(TEST_MODEL)

            # THEN count matches expected
            assert len(integrations) == params.expected_count
            assert isinstance(integrations, set)

            # AND integration details match expected (if any)
            if params.expected_integrations:
                integrations_list = sorted(integrations, key=lambda i: i.provider.application)
                for i, expected in enumerate(params.expected_integrations):
                    assert integrations_list[i].provider.application == expected["provider_app"]
                    assert integrations_list[i].provider.endpoint == expected["provider_endpoint"]
                    assert integrations_list[i].requirer.application == expected["requirer_app"]
                    assert integrations_list[i].requirer.endpoint == expected["requirer_endpoint"]
                    assert integrations_list[i].interface == expected["interface"]

    class TestIntegrationExists:
        class CliStub:
            def __init__(self, status_output: str) -> None:
                self.status_output = status_output

            def cli(self, *args: str) -> str:
                if args == ("status", "--integrations", "--format", "tabular"):
                    return self.status_output
                return ""

        @dataclass
        class Params:
            label: str
            status_output: str
            app1: str
            endpoint1: str
            app2: str
            endpoint2: str
            expected_exists: bool

        test_cases = [
            Params(
                label="integration_exists",
                status_output=STATUS_WITH_SINGLE_INTEGRATION,
                app1="database",
                endpoint1="db",
                app2="webapp",
                endpoint2="database",
                expected_exists=True,
            ),
            Params(
                label="integration_exists_reversed_direction",
                status_output=STATUS_WITH_SINGLE_INTEGRATION,
                app1="webapp",
                endpoint1="database",
                app2="database",
                endpoint2="db",
                expected_exists=True,
            ),
            Params(
                label="integration_does_not_exist",
                status_output=STATUS_WITH_SINGLE_INTEGRATION,
                app1="cache",
                endpoint1="cache",
                app2="webapp",
                endpoint2="redis",
                expected_exists=False,
            ),
            Params(
                label="partial_match_wrong_endpoint",
                status_output=STATUS_WITH_SINGLE_INTEGRATION,
                app1="database",
                endpoint1="wrong-endpoint",
                app2="webapp",
                endpoint2="database",
                expected_exists=False,
            ),
            Params(
                label="empty_model",
                status_output=STATUS_EMPTY_MODEL,
                app1="database",
                endpoint1="db",
                app2="webapp",
                endpoint2="database",
                expected_exists=False,
            ),
            Params(
                label="multiple_integrations_finds_correct_one",
                status_output=STATUS_WITH_MULTIPLE_INTEGRATIONS,
                app1="cache",
                endpoint1="cache",
                app2="webapp",
                endpoint2="redis",
                expected_exists=True,
            ),
            Params(
                label="multiple_integrations_with_messages",
                status_output=STATUS_WITH_MULTIPLE_INTEGRATIONS_MESSAGE,
                app1="cache",
                endpoint1="cache",
                app2="webapp",
                endpoint2="redis",
                expected_exists=True,
            ),
        ]

        @pytest.mark.parametrize("params", test_cases, ids=[params.label for params in test_cases])
        def test(self, params: Params) -> None:
            # GIVEN a client with status output
            client = JubilantClientStub(client=self.CliStub(params.status_output))

            # WHEN integration_exists is called
            exists = JubilantBackend(client).integration_exists(
                params.app1, params.endpoint1, params.app2, params.endpoint2, TEST_MODEL
            )

            # THEN result matches expected
            assert exists == params.expected_exists

    class TestRunAction:
        @dataclass
        class ActionStub:
            unit: str = ""
            action: str = ""
            params: dict[str, Any] = field(default_factory=dict)

            def run(self, unit: str, action: str, params: dict[str, Any]) -> jubilant.Task:
                self.unit = unit
                self.action = action
                self.params = params
                return jubilant.Task(
                    id="123", status="failed", return_code=1, message="error", results={"output": "error output"}
                )

        def test(self) -> None:
            # This test does two things:
            # * Verifies basic plumbing of run_action via our backend class.
            # * Verifies that we correctly transform from jubilant.Task to our own JujuTask.

            # GIVEN
            stub = self.ActionStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            task = JubilantBackend(client).run_action(
                TEST_MODEL, unit="my-app/0", action="restart-service", params={"force": True}
            )

            # THEN
            assert stub.unit == "my-app/0"
            assert stub.action == "restart-service"
            assert stub.params == {"force": True}

            # The following just verifies that we transform from the jubilant.Task to our own JujuTask as expected.
            assert task.id == "123"
            assert task.return_code == 1
            assert task.status == "failed"
            assert task.message == "error"
            assert task.output == "error output"

    class TestGetApplicationConfig:
        @dataclass
        class ConfigStub:
            args: tuple[str, ...] = ()

            def cli(self, *args: str) -> str:
                self.args = args
                return json.dumps(
                    {
                        "settings": {
                            "setting1": {"type": "string", "value": "value1"},
                            "unset": {"type": "string"},
                            "secret": {"type": "secret", "value": "secret:abc"},
                        }
                    }
                )

        def test(self) -> None:
            # GIVEN
            stub = self.ConfigStub()
            client = JubilantClientStub(client=stub)

            # WHEN
            config = JubilantBackend(client).get_application_config(TEST_MODEL, "my-app")

            # THEN
            assert stub.args == ("config", "--format", "json", "my-app")
            assert config == {"setting1": "value1", "unset": None, "secret": jubilant.SecretURI("secret:abc")}

    class TestControllerSetup:
        @dataclass(config={"arbitrary_types_allowed": True})
        class SetupStub:
            bootstrap_error: RuntimeError | None = None
            add_model_error: RuntimeError | None = None
            bootstrap_calls: int = 0
            add_model_calls: int = 0
            switch_calls: int = 0
            add_model_clouds: list[str | None] = field(default_factory=list)
            cli_calls: list[tuple[tuple[str, ...], dict[str, Any]]] = field(default_factory=list)
            add_cloud_calls: list[tuple[str, str, bool, str | None]] = field(default_factory=list)
            add_credential_calls: list[tuple[str, Any, bool, str | None]] = field(default_factory=list)
            add_cloud_error: str | None = None
            add_credential_error: str | None = None

            def bootstrap(
                self,
                cloud: str,
                controller: str,
                bootstrap_constraints: dict[str, str],
                metadata_source: str | None = None,
                config: dict[str, str] | None = None,
            ) -> None:
                self.bootstrap_calls += 1
                if self.bootstrap_error is not None:
                    raise self.bootstrap_error

            def add_model(self, model: str, controller: str, config: dict[str, str], cloud: str | None = None) -> None:
                self.add_model_calls += 1
                self.add_model_clouds.append(cloud)
                if self.add_model_error is not None:
                    raise self.add_model_error

            def cli(self, *args: str, include_model: bool = True, stdin: str | None = None) -> str:
                self.cli_calls.append((tuple(args), {"include_model": include_model, "stdin": stdin}))
                if args and args[0] == "switch":
                    self.switch_calls += 1
                return ""

            def add_cloud(
                self, cloud: str, definition: Any, *, client: bool = False, controller: str | None = None
            ) -> None:
                self.add_cloud_calls.append((cloud, str(definition), client, controller))
                if self.add_cloud_error is not None:
                    raise jubilant.CLIError(1, ["juju", "add-cloud"], "", self.add_cloud_error)

            def add_credential(
                self, cloud: str, credential: Any, *, client: bool = False, controller: str | None = None
            ) -> None:
                self.add_credential_calls.append((cloud, credential, client, controller))
                if self.add_credential_error is not None:
                    raise jubilant.CLIError(1, ["juju", "add-credential"], "", self.add_credential_error)

        @staticmethod
        def _generic_cloud_files(tmp_path: Path, cloud: str) -> tuple[Path, Path]:
            definition = tmp_path / "cloud.yaml"
            definition.write_text(yaml.safe_dump({"clouds": {cloud: {"type": "lxd"}}}))
            credentials = tmp_path / "credentials.yaml"
            credentials.write_text(yaml.safe_dump({"credentials": {cloud: {"test": {"auth-type": "certificate"}}}}))
            return definition, credentials

        def test_bootstrap_controller_succeeds(self) -> None:
            # GIVEN
            stub = self.SetupStub()
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN
            backend.bootstrap_controller(
                cloud="k8s-stg", controller="test-controller", controller_constraints={}, bootstrap_configuration={}
            )

            # THEN
            assert stub.bootstrap_calls == 1

        def test_bootstrap_controller_propagates_original_error_without_retry(self) -> None:
            # GIVEN
            error = RuntimeError("bootstrap failed after creating controller resources")
            stub = self.SetupStub(bootstrap_error=error)
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN
            with pytest.raises(RuntimeError) as exc_info:
                backend.bootstrap_controller(
                    cloud="k8s-stg",
                    controller="test-controller",
                    controller_constraints={},
                    bootstrap_configuration={},
                )

            # THEN
            assert exc_info.value is error
            assert stub.bootstrap_calls == 1

        def test_add_model_succeeds(self) -> None:
            # GIVEN
            stub = self.SetupStub()
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN
            backend.add_model(controller="test-controller", model="test-model", model_config={})

            # THEN
            assert stub.add_model_calls == 1
            assert stub.switch_calls == 0

        def test_add_model_propagates_original_error_without_retry(self) -> None:
            # GIVEN
            error = RuntimeError("add-model failed after creating model resources")
            stub = self.SetupStub(add_model_error=error)
            backend = JubilantBackend(JubilantClientStub(client=stub))

            # WHEN
            with pytest.raises(RuntimeError) as exc_info:
                backend.add_model(controller="test-controller", model="test-model", model_config={})

            # THEN
            assert exc_info.value is error
            assert stub.add_model_calls == 1
            assert stub.switch_calls == 0

        def test_add_cloud_dispatches_to_add_k8s_for_kubeconfig_cloud(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                kubernetes_client_registry=KubernetesClientRegistry({"my-k8s": tmp_path / "kubeconfig"}),
            )
            (tmp_path / "kubeconfig").write_text("kubeconfig-content")

            backend.add_cloud(cloud="my-k8s", controller="test-controller")

            assert stub.cli_calls == [
                (
                    ("add-k8s", "my-k8s", "--controller", "test-controller"),
                    {"include_model": False, "stdin": "kubeconfig-content"},
                )
            ]

        def test_register_cloud_dispatches_to_add_k8s_for_kubeconfig_cloud(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                kubernetes_client_registry=KubernetesClientRegistry({"my-k8s": tmp_path / "kubeconfig"}),
            )
            (tmp_path / "kubeconfig").write_text("kubeconfig-content")

            backend.register_cloud(cloud="my-k8s")

            assert stub.cli_calls == [
                (
                    ("add-k8s", "my-k8s", "--client"),
                    {"include_model": False, "stdin": "kubeconfig-content"},
                )
            ]

        def test_add_cloud_missing_connection_details(self) -> None:
            stub = self.SetupStub()
            backend = JubilantBackend(JubilantClientStub(client=stub))

            with pytest.raises(ValueError, match="No connection details configured for cloud"):
                backend.add_cloud(cloud="my-k8s", controller="test-controller")

            assert stub.cli_calls == []

        def test_add_k8s_cloud_already_registered_is_a_noop(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                kubernetes_client_registry=KubernetesClientRegistry({"my-k8s": tmp_path / "kubeconfig"}),
            )
            (tmp_path / "kubeconfig").write_text("kubeconfig-content")

            def already_exists_cli(*args: str, include_model: bool = True, stdin: str | None = None) -> str:
                stub.cli_calls.append((tuple(args), {"include_model": include_model, "stdin": stdin}))
                raise jubilant.CLIError(1, ["juju", "add-k8s"], "", 'ERROR cloud "my-k8s" already exists')

            stub.cli = already_exists_cli

            # A pre-existing controller reusing the same cloud (e.g. --current-state
            # reruns) must not fail just because the cloud is already registered.
            backend.add_cloud(cloud="my-k8s", controller="test-controller")

            assert len(stub.cli_calls) == 1

        def test_add_k8s_cloud_reraises_other_errors(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                kubernetes_client_registry=KubernetesClientRegistry({"my-k8s": tmp_path / "kubeconfig"}),
            )
            (tmp_path / "kubeconfig").write_text("kubeconfig-content")

            def failing_cli(*args: str, include_model: bool = True, stdin: str | None = None) -> str:
                stub.cli_calls.append((tuple(args), {"include_model": include_model, "stdin": stdin}))
                raise jubilant.CLIError(1, ["juju", "add-k8s"], "", "ERROR unrelated failure")

            stub.cli = failing_cli

            with pytest.raises(jubilant.CLIError, match="unrelated failure"):
                backend.add_cloud(cloud="my-k8s", controller="test-controller")

        def test_add_cloud_dispatches_to_add_cloud_for_definition_based_cloud(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            definition, credentials = self._generic_cloud_files(tmp_path, "my-openstack")
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                cloud_definitions={"my-openstack": (definition, credentials)},
            )

            backend.add_cloud(cloud="my-openstack", controller="test-controller")

            assert stub.add_cloud_calls == [("my-openstack", str(definition), False, "test-controller")]
            assert stub.add_credential_calls == [
                (
                    "my-openstack",
                    {"credentials": {"my-openstack": {"test": {"auth-type": "certificate"}}}},
                    False,
                    "test-controller",
                )
            ]

        def test_register_cloud_dispatches_to_add_cloud_for_definition_based_cloud(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            definition, credentials = self._generic_cloud_files(tmp_path, "my-openstack")
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                cloud_definitions={"my-openstack": (definition, credentials)},
            )

            backend.register_cloud(cloud="my-openstack")

            assert stub.add_cloud_calls == [("my-openstack", str(definition), True, None)]
            assert stub.add_credential_calls == [
                ("my-openstack", {"credentials": {"my-openstack": {"test": {"auth-type": "certificate"}}}}, True, None)
            ]

        def test_add_cloud_already_registered_is_a_noop(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            definition, credentials = self._generic_cloud_files(tmp_path, "my-openstack")
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                cloud_definitions={"my-openstack": (definition, credentials)},
            )
            stub.add_cloud_error = 'ERROR cloud "my-openstack" already exists'
            stub.add_credential_error = 'ERROR cloud "my-openstack" already exists'

            # A pre-existing controller reusing the same cloud (e.g. --current-state
            # reruns) must not fail just because the cloud/credential is already
            # registered.
            backend.add_cloud(cloud="my-openstack", controller="test-controller")
            backend.add_cloud(cloud="my-openstack", controller="test-controller")
            assert len(stub.add_cloud_calls) == 2
            assert len(stub.add_credential_calls) == 2

        def test_add_cloud_reraises_other_errors(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            definition, credentials = self._generic_cloud_files(tmp_path, "my-openstack")
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                cloud_definitions={"my-openstack": (definition, credentials)},
            )

            stub.add_cloud_error = "ERROR unrelated failure"

            with pytest.raises(jubilant.CLIError, match="unrelated failure"):
                backend.add_cloud(cloud="my-openstack", controller="test-controller")

        def test_add_credential_reraises_other_errors(self, tmp_path: Path) -> None:
            stub = self.SetupStub()
            definition, credentials = self._generic_cloud_files(tmp_path, "my-openstack")
            backend = JubilantBackend(
                JubilantClientStub(client=stub),
                cloud_definitions={"my-openstack": (definition, credentials)},
            )
            stub.add_credential_error = "ERROR unrelated failure"

            with pytest.raises(jubilant.CLIError, match="unrelated failure"):
                backend.add_cloud(cloud="my-openstack", controller="test-controller")


class TestParseBundleFile:
    def test_flat_relations(self, tmp_path: Path) -> None:
        # GIVEN a bundle with flat-list relations
        bundle_content: dict[str, Any] = {
            "applications": {"database": {}, "webapp": {}},
            "relations": [["database:db", "webapp:database"]],
        }
        bundle_file = tmp_path / "bundle.yaml"
        bundle_file.write_text(yaml.dump(bundle_content))

        # WHEN
        app_names, integrations = _parse_bundle(str(bundle_file))

        # THEN
        assert set(app_names) == {"database", "webapp"}
        assert integrations == [
            (JujuIntegrationApplication("database", "db"), JujuIntegrationApplication("webapp", "database"))
        ]

    def test_nested_relations(self, tmp_path: Path) -> None:
        # GIVEN a bundle with nested-list relations (alternative YAML format)
        bundle_content: dict[str, Any] = {
            "applications": {"database": {}, "webapp": {}},
            "relations": [[["database:db"], ["webapp:database"]]],
        }
        bundle_file = tmp_path / "bundle.yaml"
        bundle_file.write_text(yaml.dump(bundle_content))

        # WHEN
        _, integrations = _parse_bundle(str(bundle_file))

        # THEN
        assert integrations == [
            (JujuIntegrationApplication("database", "db"), JujuIntegrationApplication("webapp", "database"))
        ]

    def test_no_relations(self, tmp_path: Path) -> None:
        # GIVEN a bundle with applications but no relations key
        bundle_content: dict[str, Any] = {"applications": {"app1": {}}}
        bundle_file = tmp_path / "bundle.yaml"
        bundle_file.write_text(yaml.dump(bundle_content))

        # WHEN
        app_names, integrations = _parse_bundle(str(bundle_file))

        # THEN
        assert app_names == ["app1"]
        assert integrations == []

    def test_empty_bundle(self, tmp_path: Path) -> None:
        # GIVEN an empty bundle
        bundle_file = tmp_path / "bundle.yaml"
        bundle_file.write_text(yaml.dump({}))

        # WHEN
        app_names, integrations = _parse_bundle(str(bundle_file))

        # THEN
        assert app_names == []
        assert integrations == []


class TestDownloadCharm:
    def test_calls_client_cli_without_model(self, tmp_path: Path) -> None:
        cli = JubilantCliStub()
        destination = tmp_path / "postgresql.charm"

        backend = JubilantBackend(client=JubilantClientStub(cli))
        backend.download_charm("postgresql", 1217, destination)

        assert cli.executions == [
            (
                "download",
                "postgresql",
                "--revision",
                "1217",
                "--filepath",
                str(destination),
                "--no-progress",
            )
        ]
        assert cli.execution_options == [{"include_model": False}]


class TestDeployBundleFile:
    @pytest.mark.parametrize(
        ("snap", "fail", "overlay", "relative"),
        [
            (False, False, False, None),
            (False, True, False, None),
            (True, False, False, None),
            (True, True, False, None),
            (True, False, True, None),
            (True, False, True, "./"),
            (True, False, True, ""),
        ],
    )
    def test_embedded_files_and_cleanup(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        snap: bool,
        fail: bool,
        overlay: bool,
        relative: str | None,
    ) -> None:
        charm = tmp_path / "target.charm"
        charm.write_bytes(b"packed charm")
        resource = tmp_path / "payload.txt"
        resource.write_bytes(b"file resource")
        # Selectors must remain unchanged even if matching files exist beside the bundle.
        (tmp_path / "7").write_bytes(b"not a revision resource")
        (tmp_path / "registry.example").mkdir()
        (tmp_path / "registry.example" / "image:tag").write_bytes(b"not an image resource")
        (tmp_path / "sibling").mkdir()
        sibling_charm = tmp_path / "sibling" / charm.name
        sibling_charm.write_bytes(b"sibling charm")
        sibling_resource = tmp_path / "sibling" / resource.name
        sibling_resource.write_bytes(b"sibling resource")
        for artifact in (charm, sibling_charm):
            with ZipFile(artifact, "w") as archive:
                archive.writestr(
                    "metadata.yaml",
                    yaml.safe_dump({"resources": {"payload": {"type": "file"}, "image": {"type": "oci-image"}}}),
                )
        charm_bytes = charm.read_bytes()
        sibling_charm_bytes = sibling_charm.read_bytes()
        (tmp_path / "nginx").write_bytes(b"not an image resource")
        local_files = {"target": (charm, resource), "sibling": (sibling_charm, sibling_resource)}
        content: dict[str, Any] = {
            "applications": {
                "target": {
                    "charm": str(charm),
                    "resources": {"payload": str(resource), "image": "nginx", "published": 7, "published_string": "7"},
                },
                "sibling": {"charm": str(sibling_charm), "resources": {"payload": str(sibling_resource)}},
                "neighbor": {"charm": "postgresql", "resources": {"image": "registry.example/image:tag"}},
            },
        }
        bundle = tmp_path / "bundle.yaml"
        documents = [content]
        if overlay:
            documents.append(
                {
                    "applications": {
                        "target": {
                            "resources": {"payload": str(resource), "image": "nginx"},
                            "offers": {"target": {"endpoints": ["database"]}},
                        }
                    }
                }
            )
        if relative is not None:
            for document in documents:
                for application in document["applications"].values():
                    for values in (application, application.get("resources", {})):
                        for key, value in values.items():
                            if isinstance(value, str) and value.startswith(str(tmp_path)):
                                prefix = "./" if key == "charm" else relative
                                values[key] = prefix + str(Path(value).relative_to(tmp_path))
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / charm.name).write_bytes(b"wrong charm")
            (elsewhere / resource.name).write_bytes(b"wrong resource")
            monkeypatch.chdir(elsewhere)
        original = yaml.safe_dump_all(documents)
        bundle.write_text(original)
        juju = tmp_path / ("snap" if snap else "usr") / "bin" / "juju"
        juju.parent.mkdir(parents=True)
        juju.touch(mode=0o755)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        cache = tmp_path / "home" / "snap" / "juju" / "common"
        cache.mkdir(parents=True)
        client = jubilant.Juju(cli_binary=juju)
        backend = JubilantBackend(JubilantClientStub(client))

        def deploy(*args: str) -> str:
            assert args[0] == "deploy"
            assert Path(args[1]).is_relative_to(cache) == snap
            deployed = list(yaml.safe_load_all(Path(args[1]).read_text()))
            assert len(deployed) == len(documents)
            for document, expected_document in zip(deployed, documents, strict=True):
                for name, (expected_charm, expected_resource) in local_files.items():
                    application = document["applications"].get(name)
                    if application is None:
                        continue
                    paths = [(application["resources"], "payload", expected_resource)]
                    if "charm" in application:
                        paths.append((application, "charm", expected_charm))
                    for values, key, expected in paths:
                        path = Path(values[key])
                        assert path.read_bytes() == expected.read_bytes()
                        assert path.is_relative_to(cache) == snap
                        expected_app = expected_document["applications"][name]
                        values[key] = expected_app["charm"] if key == "charm" else expected_app["resources"][key]
                assert document == expected_document
            assert "--trust" in args and "--force" in args
            if fail:
                raise RuntimeError("deployment failed")
            return ""

        with (
            patch.object(client, "cli", side_effect=deploy),
            patch.object(backend, "wait") as wait,
        ):
            if fail:
                with pytest.raises(RuntimeError, match="deployment failed"):
                    backend.deploy_bundle_file(TEST_MODEL, str(bundle), trust=True, force=True)
                wait.assert_not_called()
            else:
                backend.deploy_bundle_file(TEST_MODEL, str(bundle), trust=True, force=True)
                wait.assert_called_once()
        assert bundle.read_text() == original
        assert charm.read_bytes() == charm_bytes
        assert resource.read_bytes() == b"file resource"
        assert sibling_charm.read_bytes() == sibling_charm_bytes
        assert sibling_resource.read_bytes() == b"sibling resource"
        assert list(cache.iterdir()) == []

    def test_calls_wait_once_with_combined_predicate(self, tmp_path: Path) -> None:
        # GIVEN a bundle with apps and one integration
        bundle_content: dict[str, Any] = {
            "applications": {"database": {}, "webapp": {}},
            "relations": [["database:db", "webapp:database"]],
        }
        bundle_file = tmp_path / "bundle.yaml"
        bundle_file.write_text(yaml.dump(bundle_content))

        client = JubilantClientStub(client=StatusStub())
        backend = JubilantBackend(client)
        wait_calls: list[Any] = []

        with patch.object(backend, "wait", side_effect=lambda *a, **kw: wait_calls.append(a)):
            backend.deploy_bundle_file(TEST_MODEL, str(bundle_file))

        # THEN wait is called exactly once (combined predicate)
        assert len(wait_calls) == 1

    def test_combined_predicate_passes_when_apps_active_and_integrations_present(self, tmp_path: Path) -> None:
        # GIVEN a bundle with one app and no integrations
        bundle_content: dict[str, Any] = {"applications": {"database": {}}}
        bundle_file = tmp_path / "bundle.yaml"
        bundle_file.write_text(yaml.dump(bundle_content))

        stub = StatusStub(
            application_statuses={"database": "active"},
            unit_workload_statuses={"database/0": "active"},
            unit_juju_statuses={"database/0": "idle"},
        )
        client = JubilantClientStub(client=stub)
        backend = JubilantBackend(client)
        captured_ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]] | None = None

        def capture_wait(
            model: JujuModelHandle,
            ready: Callable[[jubilant.Status], tuple[bool, JujuWaitState]],
            **kwargs: Any,
        ) -> None:
            nonlocal captured_ready
            captured_ready = ready

        with patch.object(backend, "wait", side_effect=capture_wait):
            backend.deploy_bundle_file(TEST_MODEL, str(bundle_file))

        # WHEN the predicate is evaluated against a settled status
        assert captured_ready is not None
        result, _ = captured_ready(stub.status())

        # THEN the predicate returns True
        assert result is True


class TestJubilantBackendModelArchitecture:
    @dataclass
    class ConstraintsStub:
        constraints: dict[str, Any]

        def model_constraints(self) -> dict[str, Any]:
            return self.constraints

    @pytest.mark.parametrize(
        "constraints,expected",
        [({"arch": "amd64"}, "amd64"), ({"arch": "arm64"}, "arm64"), ({}, "amd64")],
    )
    def test_reads_model_constraints(self, constraints: dict[str, Any], expected: str) -> None:
        model = JujuModelHandle(controller="destination", model="migrated")
        stub = self.ConstraintsStub(constraints)

        class Client(JubilantClientStub):
            def model(self, requested: JujuModelHandle | None) -> Any:
                assert requested == model
                return self.client

        client = Client(stub)
        backend = JubilantBackend(client)

        assert backend.model_architecture(model) == expected

        # A later lookup must reflect changed constraints rather than a cached value.
        stub.constraints = {"arch": "s390x"}
        assert backend.model_architecture(model) == "s390x"

    def test_rejects_invalid_architecture(self) -> None:
        backend = JubilantBackend(JubilantClientStub(self.ConstraintsStub({"arch": 42})))

        with pytest.raises(ValueError, match="Invalid architecture constraint"):
            backend.model_architecture(TEST_MODEL)


class TestJubilantBackendVersion:
    @dataclass
    class VersionStub:
        version_str: str = "3.6.1-ubuntu-amd64"

        def status(self) -> jubilant.Status:
            return jubilant.Status(
                model=jubilant.statustypes.ModelStatus(
                    name="test-model",
                    type="caas",
                    controller="test",
                    cloud="test",
                    version=self.version_str,
                ),
                machines={},
                apps={},
            )

    def test_returns_version_from_model(self) -> None:
        # GIVEN a client stub whose status() exposes a known version
        client = JubilantClientStub(client=self.VersionStub(version_str="3.6.1-ubuntu-amd64"))
        backend = JubilantBackend(client)

        # WHEN
        result = backend.version(TEST_MODEL)

        # THEN the version is parsed and returned as a JujuVersion
        assert result == JujuVersion(3, 6, 1)


class TestJubilantBackendCliVersion:
    @dataclass
    class VersionStub:
        version_str: str = "3.6.1-ubuntu-amd64"

        def version(self) -> str:
            return self.version_str

    def test_returns_cli_version_stripped(self) -> None:
        # GIVEN a client stub that returns a version with surrounding whitespace
        client = JubilantClientStub(client=self.VersionStub(version_str="  3.6.1-ubuntu-amd64  "))
        backend = JubilantBackend(client)

        # WHEN
        result = backend.cli_version()

        # THEN the version is parsed and returned as a JujuVersion
        assert result == JujuVersion(3, 6, 1)

    def test_passes_none_model_to_client(self) -> None:
        # GIVEN a client stub that records which model was requested
        requested_models: list[JujuModelHandle | None] = []
        version_stub = self.VersionStub()

        class TrackingClient(JubilantClientStub):
            def model(self, model: JujuModelHandle | None) -> Any:
                requested_models.append(model)
                return version_stub

        backend = JubilantBackend(TrackingClient(client=version_stub))

        # WHEN
        backend.cli_version()

        # THEN model(None) was called (no specific model - CLI-level version)
        assert None in requested_models


class TestJubilantBackendDebugLog:
    def test_debug_log_calls_client_debug_log(self) -> None:
        # GIVEN a client stub that returns a debug log message
        class ModelStub:
            def __init__(self, model: JujuModelHandle) -> None:
                self.model = model.model

            def debug_log(self) -> str:
                return f"this is a debug log for model {self.model}"

        class DebugClient(JubilantClientStub):
            def model(self, model: JujuModelHandle | Any) -> Any:
                return ModelStub(model=model)

        client = DebugClient(client=None)
        backend = JubilantBackend(client)

        # WHEN we call debug_log on the backend
        log = backend.debug_log(MY_MODEL)

        # THEN the client's debug_log message from the client is returned
        assert log == "this is a debug log for model my-model"


class TestJubilantBackendListOffers:
    @dataclass
    class CliStub:
        result: str = ""

        def cli(self, *args: str) -> str:
            return self.result

    def test_returns_empty_set_when_no_offers(self) -> None:
        # GIVEN a backend whose CLI returns an empty string
        stub = self.CliStub(result="")
        backend = JubilantBackend(JubilantClientStub(client=stub))

        # WHEN list_offers is called
        result = backend.list_offers(MY_MODEL)

        # THEN an empty set is returned
        assert result == set()

    def test_parses_offer_names_from_json(self) -> None:
        # GIVEN a backend whose CLI returns a JSON object with offer names as keys
        stub = self.CliStub(result='{"my-offer": {}, "other-offer": {}}')
        backend = JubilantBackend(JubilantClientStub(client=stub))

        # WHEN list_offers is called
        result = backend.list_offers(MY_MODEL)

        # THEN the offer names are returned as a set
        assert result == {"my-offer", "other-offer"}


class TestJubilantBackendCreateOffer:
    @dataclass
    class OfferStub:
        calls: list[tuple[str, list[str], str]] = field(default_factory=list)
        raise_stderr: str | None = None

        def offer(self, app: str, endpoint: list[str], name: str) -> None:
            self.calls.append((app, endpoint, name))
            if self.raise_stderr is not None:
                raise jubilant.CLIError(1, ["juju", "offer"], "", self.raise_stderr)

    def test_delegates_to_jubilant_offer(self) -> None:
        # GIVEN a backend with a stub that records offer() calls
        stub = self.OfferStub()
        backend = JubilantBackend(JubilantClientStub(client=stub))

        # WHEN create_offer is called
        backend.create_offer(MY_MODEL, "myapp", ["endpoint1"], "my-offer")

        # THEN the underlying offer() was called with the correct arguments
        assert stub.calls == [("myapp", ["endpoint1"], "my-offer")]

    def test_idempotent_when_offer_already_exists(self) -> None:
        # GIVEN a backend whose offer() raises the Juju 4 "already exists" error
        stub = self.OfferStub(raise_stderr='offer "my-offer" already exists, updating offers is not supported')
        backend = JubilantBackend(JubilantClientStub(client=stub))

        # WHEN create_offer is called
        # THEN no exception is raised (treated as a no-op)
        backend.create_offer(MY_MODEL, "myapp", ["endpoint1"], "my-offer")

    def test_reraises_unrelated_cli_errors(self) -> None:
        # GIVEN a backend whose offer() raises an unrelated CLIError
        stub = self.OfferStub(raise_stderr="permission denied")
        backend = JubilantBackend(JubilantClientStub(client=stub))

        # WHEN create_offer is called
        # THEN the CLIError is re-raised
        with pytest.raises(jubilant.CLIError):
            backend.create_offer(MY_MODEL, "myapp", ["endpoint1"], "my-offer")


class TestMigrationTolerance:
    """Tests for status()'s string-matched tolerance of known post-migration transient
    errors (see #874, #931). New Juju wording variants are added to the match list in
    `_is_transient_model_unavailability_error` as they're discovered."""

    def test_status_tolerates_migrated_to_controller_error(self) -> None:
        stub = ModelExistsStub(
            error_stderr='ERROR Model "my-model" has been migrated to controller "dst-ctrl".\n',
            max_errors=1,
        )
        backend = JubilantBackend(JubilantClientStub(client=stub))

        with pytest.raises(TransientModelUnavailabilityError):
            backend.status(JujuModelHandle(controller="src-ctrl", model="my-model"))

    def test_status_tolerates_migration_in_progress_error(self) -> None:
        stub = ModelExistsStub(error_stderr="ERROR model migration in progress\n", max_errors=1)
        backend = JubilantBackend(JubilantClientStub(client=stub))

        with pytest.raises(TransientModelUnavailabilityError):
            backend.status(JujuModelHandle(controller="src-ctrl", model="my-model"))

    def test_status_tolerates_model_cache_timeout_error(self) -> None:
        # GIVEN status() raises the "model cache" variant (see #931)
        stub = ModelExistsStub(
            error_stderr='ERROR model cache: model "<uuid>" did not appear in cache timeout\n',
            max_errors=1,
        )
        backend = JubilantBackend(JubilantClientStub(client=stub))
        model = JujuModelHandle(controller="dst-ctrl", model="my-model")

        # WHEN/THEN status() converts it to TransientModelUnavailabilityError
        with pytest.raises(TransientModelUnavailabilityError):
            backend.status(model)

        # AND wait_for_model_to_exist retries on that and succeeds
        with patch("juju_jubilant.backend.time.sleep"):
            backend.wait_for_model_to_exist(model, timeout=timedelta(seconds=10))
        assert stub.call_count == 2  # direct call + wait_for_model_to_exist

    def test_status_does_not_tolerate_unrecognized_cli_error(self) -> None:
        # GIVEN status() raises an error that doesn't match any known transient pattern
        stub = ModelExistsStub(error_stderr="ERROR something unrelated\n", max_errors=1)
        backend = JubilantBackend(JubilantClientStub(client=stub))

        # WHEN/THEN the unrecognized CLIError propagates unconverted
        with pytest.raises(jubilant.CLIError) as exc_info:
            backend.status(JujuModelHandle(controller="dst-ctrl", model="my-model"))
        assert not isinstance(exc_info.value, TransientModelUnavailabilityError)


class WorkloadKubernetesClientStub:
    def __init__(self) -> None:
        self.ready_pods = {"app/0": CharmPod(unit="app/0", name="app-0", uid="old-uid")}
        self.restart_result = "app-0-replacement"
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def get_ready_charm_pods_by_unit(
        self, application: str, namespace: str, units: Collection[str], timeout: timedelta
    ) -> dict[str, CharmPod]:
        self.calls.append(("ready-by-unit", (application, namespace, units, timeout), {}))
        return self.ready_pods

    def get_charm_pod_uids(self, application: str, namespace: str) -> set[str]:
        self.calls.append(("instance-ids", (application, namespace), {}))
        return {"old-uid"}

    def wait_for_charm_pods_ready(
        self, application: str, namespace: str, expected_count: int, timeout: timedelta
    ) -> None:
        self.calls.append(("wait-ready", (application, namespace, expected_count, timeout), {}))

    def restart_pod(
        self,
        namespace: str,
        pod_name: str,
        uid: str,
        timeout: timedelta,
        *,
        application: str,
        unit: str,
        existing_uids: Collection[str],
    ) -> str:
        self.calls.append(
            (
                "restart",
                (),
                {
                    "namespace": namespace,
                    "pod_name": pod_name,
                    "uid": uid,
                    "timeout": timeout,
                    "application": application,
                    "unit": unit,
                    "existing_uids": existing_uids,
                },
            )
        )
        return self.restart_result

    def wait_for_charm_pods_replaced(
        self,
        application: str,
        namespace: str,
        expected_count: int,
        previous_uids: Collection[str],
        timeout: timedelta,
    ) -> None:
        self.calls.append(("wait-replaced", (application, namespace, expected_count, previous_uids, timeout), {}))

    def delete_pod(self, namespace: str, pod_name: str) -> None:
        self.calls.append(("delete", (namespace, pod_name), {}))


class WorkloadOperationsBackend(JubilantBackend):
    def kubernetes_cloud_for_model(self, model: JujuModelHandle) -> str | None:
        return "test-cloud"


def test_workload_operations_use_registry_client_and_delegate_arguments(tmp_path: Path) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    client = WorkloadKubernetesClientStub()
    factory_calls: list[Path] = []

    def create_client(path: Path) -> KubernetesClient:
        factory_calls.append(path)
        return cast(KubernetesClient, client)

    backend = WorkloadOperationsBackend(
        kubernetes_client_registry=KubernetesClientRegistry(
            {"test-cloud": kubeconfig},
            client_factory=create_client,
        )
    )
    timeout = timedelta(seconds=30)
    units = {"app/0"}
    instance = JujuWorkloadInstance(unit="app/0", name="app-0", identifier="old-uid")
    previous_ids = {"old-uid", "other-uid"}

    assert backend.ready_workload_instances_by_unit(TEST_MODEL, "app", units, timeout) == {"app/0": instance}
    assert backend.workload_instance_ids(TEST_MODEL, "app") == {"old-uid"}
    backend.wait_for_workload_instances_ready(TEST_MODEL, "app", 1, timeout)
    assert backend.restart_workload_instance(TEST_MODEL, "app", instance, previous_ids, timeout) == "app-0-replacement"
    backend.wait_for_workload_instances_replaced(TEST_MODEL, "app", 1, previous_ids, timeout)
    backend.delete_workload_instance(TEST_MODEL, "app-0")

    assert factory_calls == [kubeconfig]
    assert client.calls == [
        ("ready-by-unit", ("app", "test-model", units, timeout), {}),
        ("instance-ids", ("app", "test-model"), {}),
        ("wait-ready", ("app", "test-model", 1, timeout), {}),
        (
            "restart",
            (),
            {
                "namespace": "test-model",
                "pod_name": "app-0",
                "uid": "old-uid",
                "timeout": timeout,
                "application": "app",
                "unit": "app/0",
                "existing_uids": previous_ids,
            },
        ),
        ("wait-replaced", ("app", "test-model", 1, previous_ids, timeout), {}),
        ("delete", ("test-model", "app-0"), {}),
    ]


FOLLOWER_MODEL = JujuModelHandle(controller="controller", model="model")
FOLLOWER_RESTART_TIMEOUT = timedelta(seconds=10)
FOLLOWER_BOOT_ID = "11111111-1111-1111-1111-111111111111"
FOLLOWER_NEW_BOOT_ID = "22222222-2222-2222-2222-222222222222"


def follower_status() -> jubilant.Status:
    return jubilant.Status(
        model=ModelStatus(name="model", type="iaas", controller="controller", cloud="cloud", version="3.6"),
        machines={},
        apps={
            "target": AppStatus(
                charm="target",
                charm_origin="charmhub",
                charm_name="target",
                charm_rev=1,
                exposed=False,
                units={
                    "target/0": UnitStatus(leader=True, machine="0"),
                    "target/1": UnitStatus(machine="1"),
                    "target/2": UnitStatus(machine="2"),
                },
            )
        },
    )


class FollowerRestartKubernetesStub:
    def __init__(self) -> None:
        self.pods = [
            V1Pod(metadata=V1ObjectMeta(name="target-1", uid="old", annotations={"unit.juju.is/id": "target/1"}))
        ]
        self.calls: list[tuple[object, ...]] = []

    def get_charm_pods(self, application: str, namespace: str) -> list[V1Pod]:
        return self.pods

    def restart_pod(
        self,
        namespace: str,
        name: str,
        uid: str,
        timeout: timedelta,
        *,
        application: str,
        unit: str,
        existing_uids: set[str],
    ) -> None:
        assert application == "target"
        assert unit == "target/1"
        assert existing_uids == {pod.metadata.uid for pod in self.pods}
        self.calls.append((namespace, name, uid, timeout))


class FollowerRestartSshStub:
    def __init__(self) -> None:
        self.boots: list[str | Exception] = [FOLLOWER_BOOT_ID, FOLLOWER_NEW_BOOT_ID]
        self.calls: list[tuple[str, str]] = []
        self.timeouts: list[float] = []

    def ssh(self, model: JujuModelHandle, machine: str, command: str, timeout: float) -> str:
        self.calls.append((machine, command))
        self.timeouts.append(timeout)
        if command.startswith("cat "):
            result = self.boots.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return ""


class FollowerRestartBackendStub(JubilantBackend):
    def __init__(self, kube: FollowerRestartKubernetesStub | None = None) -> None:
        self.stub = FollowerRestartSshStub()
        self.kube = kube
        registry = KubernetesClientRegistry(
            {"fake-cloud": Path("fake-kubeconfig")} if kube is not None else {},
            client_factory=lambda _: cast(KubernetesClient, kube),
        )
        super().__init__(kubernetes_client_registry=registry)
        self.snapshots = [follower_status(), follower_status()]

    def ssh(
        self, model: JujuModelHandle, application: str, command: str, *, timeout: float | None = None
    ) -> str | None:
        assert timeout is not None
        return self.stub.ssh(model, application, command, timeout)

    def status(self, model: JujuModelHandle) -> jubilant.Status:
        return self.snapshots.pop(0)

    def kubernetes_cloud_for_model(self, model: JujuModelHandle) -> str | None:
        return "fake-cloud" if self.kube is not None else None


def test_restarts_only_follower_pod() -> None:
    kube = FollowerRestartKubernetesStub()
    kube.pods.append(
        V1Pod(metadata=V1ObjectMeta(name="target-2", uid="sibling", annotations={"unit.juju.is/id": "target/2"}))
    )
    backend = FollowerRestartBackendStub(kube)
    assert backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT) == "target/1"
    assert kube.calls == [("model", "target-1", "old", FOLLOWER_RESTART_TIMEOUT)]


@pytest.mark.parametrize("change", ["leader", "membership", "no-leader"])
def test_rechecks_leadership_before_deletion(change: str) -> None:
    kube = FollowerRestartKubernetesStub()
    backend = FollowerRestartBackendStub(kube)
    units = backend.snapshots[1].apps["target"].units
    if change == "leader":
        units["target/0"] = replace(units["target/0"], leader=False)
        units["target/1"] = replace(units["target/1"], leader=True)
    elif change == "membership":
        del units["target/2"]
    else:
        units["target/0"] = replace(units["target/0"], leader=False)
    with pytest.raises(RuntimeError, match="changed"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert kube.calls == []


@pytest.mark.parametrize("leaders", [0, 2])
def test_rejects_ambiguous_leadership(leaders: int) -> None:
    backend = FollowerRestartBackendStub(FollowerRestartKubernetesStub())
    units = backend.snapshots[0].apps["target"].units
    for index, name in enumerate(units):
        units[name] = replace(units[name], leader=index < leaders)
    with pytest.raises(RuntimeError, match="exactly one"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)


def test_missing_target_pod_does_not_delete_another_unit() -> None:
    kube = FollowerRestartKubernetesStub()
    kube.pods[0].metadata.annotations = {"unit.juju.is/id": "target/0"}
    with pytest.raises(RuntimeError, match="single live Pod"):
        FollowerRestartBackendStub(kube).restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert kube.calls == []


def test_machine_reboot_waits_for_changed_boot_id(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FollowerRestartBackendStub()
    backend.stub.boots = [FOLLOWER_BOOT_ID, FOLLOWER_BOOT_ID, FOLLOWER_NEW_BOOT_ID]
    monkeypatch.setattr("juju_jubilant.backend.time.sleep", lambda _: None)
    assert backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT) == "target/1"
    assert all(target == "1" for target, _ in backend.stub.calls)
    assert len(backend.stub.calls) == 4
    assert "systemctl reboot" in backend.stub.calls[1][1]


@pytest.mark.parametrize("placement", ["1", "1/lxd/0"])
def test_shared_machine_is_not_rebooted(placement: str) -> None:
    backend = FollowerRestartBackendStub()
    backend.snapshots[0].apps["other"] = replace(
        backend.snapshots[0].apps["target"], units={"other/0": UnitStatus(machine=placement)}
    )
    with pytest.raises(NotImplementedError, match="also restart"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert backend.stub.calls == []


def test_unassigned_unit_does_not_prevent_follower_reboot() -> None:
    backend = FollowerRestartBackendStub()
    # Simulate a null placement from status despite Jubilant's str annotation.
    unassigned = UnitStatus(machine=cast(str, None))
    for snapshot in backend.snapshots:
        snapshot.apps["other"] = replace(snapshot.apps["target"], units={"other/0": unassigned})

    assert backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT) == "target/1"
    assert all(target == "1" for target, _ in backend.stub.calls)
    assert len(backend.stub.calls) == 3
    assert "systemctl reboot" in backend.stub.calls[1][1]


def test_machine_without_reboot_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FollowerRestartBackendStub()
    ticks = iter([0.0, 0.0, 0.0, 11.0])
    monkeypatch.setattr("juju_jubilant.backend.time.monotonic", lambda: next(ticks))
    with pytest.raises(TimeoutError, match="did not reboot"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)


def test_placement_change_prevents_reboot() -> None:
    backend = FollowerRestartBackendStub()
    units = backend.snapshots[1].apps["target"].units
    units["target/1"] = replace(units["target/1"], machine="3")
    with pytest.raises(RuntimeError, match="placement changed"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert len(backend.stub.calls) == 1


def test_nested_container_is_not_rebooted() -> None:
    backend = FollowerRestartBackendStub()
    units = backend.snapshots[0].apps["target"].units
    units["target/1"] = replace(units["target/1"], machine="1/lxd/0")
    with pytest.raises(NotImplementedError, match="nested container"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert backend.stub.calls == []


def test_ssh_failure_during_reboot_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FollowerRestartBackendStub()
    backend.stub.boots = [FOLLOWER_BOOT_ID, jubilant.CLIError(1, ["ssh"], "", "disconnected"), FOLLOWER_NEW_BOOT_ID]
    monkeypatch.setattr("juju_jubilant.backend.time.sleep", lambda _: None)
    assert backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT) == "target/1"


def test_invalid_boot_id_prevents_reboot() -> None:
    backend = FollowerRestartBackendStub()
    backend.stub.boots = [""]
    with pytest.raises(RuntimeError, match="Invalid boot ID"):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert len(backend.stub.calls) == 1


def test_client_delegates_without_adding_an_abstract_backend_requirement() -> None:
    kube = FollowerRestartKubernetesStub()
    client = JujuClient(FollowerRestartBackendStub(kube), logging.getLogger(__name__))
    assert client.restart_follower("target", FOLLOWER_MODEL, FOLLOWER_RESTART_TIMEOUT) == "target/1"
    with pytest.raises(NotImplementedError, match="does not support"):
        JujuBackend.restart_follower(client.backend, FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)


class FollowerRestartExtension(JujuExtension):
    def __init__(self, kube: FollowerRestartKubernetesStub, *, fail: bool = False) -> None:
        self.kube = kube
        self.fail = fail
        self.calls: list[tuple[JujuModelHandle, str]] = []

    def post_restart_unit(self, model: JujuModelHandle, unit: str) -> None:
        assert self.kube.calls == [("model", "target-1", "old", FOLLOWER_RESTART_TIMEOUT)]
        self.calls.append((model, unit))
        if self.fail:
            raise RuntimeError("restart hook failed")


def test_client_runs_hook_after_restart() -> None:
    kube = FollowerRestartKubernetesStub()
    extension = FollowerRestartExtension(kube)
    client = JujuClient(FollowerRestartBackendStub(kube), logging.getLogger(__name__), [extension])
    client.restart_follower("target", FOLLOWER_MODEL, FOLLOWER_RESTART_TIMEOUT)
    assert extension.calls == [(FOLLOWER_MODEL, "target/1")]


def test_restart_failure_does_not_run_hook() -> None:
    kube = FollowerRestartKubernetesStub()
    kube.pods = []
    extension = FollowerRestartExtension(kube)
    client = JujuClient(FollowerRestartBackendStub(kube), logging.getLogger(__name__), [extension])
    with pytest.raises(RuntimeError, match="single live Pod"):
        client.restart_follower("target", FOLLOWER_MODEL, FOLLOWER_RESTART_TIMEOUT)
    assert extension.calls == []


def test_hook_failure_is_not_hidden() -> None:
    kube = FollowerRestartKubernetesStub()
    client = JujuClient(
        FollowerRestartBackendStub(kube), logging.getLogger(__name__), [FollowerRestartExtension(kube, fail=True)]
    )
    with pytest.raises(RuntimeError, match="restart hook failed"):
        client.restart_follower("target", FOLLOWER_MODEL, FOLLOWER_RESTART_TIMEOUT)


def test_each_ssh_call_uses_remaining_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FollowerRestartBackendStub()
    ticks = iter([0.0, 1.0, 2.0, 3.0, 4.0])
    monkeypatch.setattr("juju_jubilant.backend.time.monotonic", lambda: next(ticks))
    backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert backend.stub.timeouts == [9.0, 8.0, 6.0]


def test_ssh_timeout_during_reboot_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FollowerRestartBackendStub()
    backend.stub.boots = [FOLLOWER_BOOT_ID, subprocess.TimeoutExpired("juju ssh", 1), FOLLOWER_NEW_BOOT_ID]
    monkeypatch.setattr("juju_jubilant.backend.time.sleep", lambda _: None)
    assert backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT) == "target/1"


def test_ssh_timeout_before_reboot_fails() -> None:
    backend = FollowerRestartBackendStub()
    backend.stub.boots = [subprocess.TimeoutExpired("juju ssh", 1)]
    with pytest.raises(subprocess.TimeoutExpired):
        backend.restart_follower(FOLLOWER_MODEL, "target", FOLLOWER_RESTART_TIMEOUT)
    assert len(backend.stub.calls) == 1


SSH_MODEL = JujuModelHandle(controller="controller", model="model", owner="owner")


class MachineSshBackend(JubilantBackend):
    def is_k8s_model(self, model: JujuModelHandle) -> bool:
        return False


@pytest.mark.parametrize(
    ("requested_timeout", "command_timeout", "expected_timeout"),
    [(7.5, 300, 7.5), (600, 300, 300), (600, 2, 2)],
)
def test_ssh_bounds_process_and_preserves_model(
    monkeypatch: pytest.MonkeyPatch,
    requested_timeout: float,
    command_timeout: float,
    expected_timeout: float,
) -> None:
    def run(
        args: list[str], *, check: bool, capture_output: bool, encoding: str, input: str | None, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        assert args == ["juju", "ssh", "--model", SSH_MODEL.uri, "1", "cat /proc/sys/kernel/random/boot_id"]
        assert check and capture_output and encoding == "utf-8"
        assert input is None
        assert timeout == expected_timeout
        return subprocess.CompletedProcess(args, 0, stdout="boot-id\n", stderr="")

    monkeypatch.setattr("juju_jubilant.backend.subprocess.run", run)
    backend = MachineSshBackend(JubilantClient(command_timeout=timedelta(seconds=command_timeout)))
    result = backend.ssh(SSH_MODEL, "1", "cat /proc/sys/kernel/random/boot_id", timeout=requested_timeout)
    assert result == "boot-id\n"


@pytest.mark.parametrize("timed_out", [False, True])
def test_ssh_preserves_errors(monkeypatch: pytest.MonkeyPatch, timed_out: bool) -> None:
    def run(
        args: list[str], *, check: bool, capture_output: bool, encoding: str, input: str | None, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        if timed_out:
            raise subprocess.TimeoutExpired(args, timeout)
        raise subprocess.CalledProcessError(255, args, output="", stderr="connection refused")

    monkeypatch.setattr("juju_jubilant.backend.subprocess.run", run)
    with pytest.raises(subprocess.TimeoutExpired if timed_out else jubilant.CLIError):
        MachineSshBackend().ssh(SSH_MODEL, "1", "command", timeout=1)


@pytest.mark.parametrize("change", ["none", "membership", "leader", "no-leader"])
def test_follower_check_uses_explicit_snapshot(change: str) -> None:
    # GIVEN the selected follower and the original membership
    current = follower_status()
    units = current.apps["target"].units
    expected = set(units)
    if change == "membership":
        del units["target/1"]
    elif change == "leader":
        units["target/0"] = replace(units["target/0"], leader=False)
        units["target/1"] = replace(units["target/1"], leader=True)
    elif change == "no-leader":
        units["target/0"] = replace(units["target/0"], leader=False)

    # WHEN checking a fresh snapshot, THEN only unchanged membership and leadership pass
    if change == "none":
        JubilantBackend._check_follower(current, "target", expected, "target/1")
    else:
        with pytest.raises(RuntimeError, match="membership or leadership changed"):
            JubilantBackend._check_follower(current, "target", expected, "target/1")


@pytest.mark.parametrize("other_machine", [None, "3", "1", "1/lxd/0"])
def test_placement_check_uses_explicit_snapshot(other_machine: str | None) -> None:
    # GIVEN another application's unit with an optional machine placement
    current = follower_status()
    current.apps["other"] = replace(
        current.apps["target"], units={"other/0": UnitStatus(machine=cast(str, other_machine))}
    )

    # WHEN checking placement, THEN shared machines and their nested containers are rejected
    if other_machine in {"1", "1/lxd/0"}:
        with pytest.raises(JujuRestartNotSupportedError, match="also restart"):
            JubilantBackend._check_follower_placement(current, "target", "target/1", "1")
    else:
        JubilantBackend._check_follower_placement(current, "target", "target/1", "1")


@dataclass
class RefreshClockStub:
    now: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class RefreshModelStub:
    def __init__(
        self,
        clock: RefreshClockStub,
        results: list[Exception | None],
        call_duration: float = 0.0,
    ) -> None:
        self.clock = clock
        self.results = results
        self.call_duration = call_duration
        self.calls: list[tuple[float, str, int | None, str | None]] = []

    def refresh(self, *, app: str, revision: int | None = None, channel: str | None = None) -> None:
        self.calls.append((self.clock.now, app, revision, channel))
        self.clock.now += self.call_duration
        error = self.results.pop(0)
        if error is not None:
            raise error


class TestRefreshDeployIncomplete:
    @dataclass(frozen=True)
    class Params:
        label: str
        call_duration: float
        expected_times: list[float]
        expected_sleeps: list[float]

    timeout_cases = [
        Params(
            label="instant-failure",
            call_duration=0.0,
            expected_times=[float(i) for i in range(0, 600, 30)],
            expected_sleeps=[30.0] * 20,
        ),
        Params(
            label="slow-origin-lookup",
            call_duration=7.0,
            expected_times=[float(i) for i in range(0, 600, 37)],
            expected_sleeps=[30.0] * 16 + [1.0],
        ),
    ]

    @staticmethod
    def _incomplete_error() -> jubilant.CLIError:
        return jubilant.CLIError(
            1,
            ["juju", "refresh", "target"],
            "",
            'ERROR "target" deploy incomplete, please try refresh again in a little bit.\n',
        )

    def test_recovers_with_unchanged_arguments(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # GIVEN an origin that resolves after two failed refresh preflight checks
        clock = RefreshClockStub()
        stub = RefreshModelStub(clock, [self._incomplete_error(), self._incomplete_error(), None])
        backend = JubilantBackend(JubilantClientStub(stub))
        monkeypatch.setattr("juju_jubilant.backend.time", clock)

        # WHEN refreshing to the requested revision and channel
        backend.refresh_application(TEST_MODEL, "target", revision=205, channel="6/stable")

        # THEN retries are 30 seconds apart and success stops further attempts
        assert stub.calls == [
            (0.0, "target", 205, "6/stable"),
            (30.0, "target", 205, "6/stable"),
            (60.0, "target", 205, "6/stable"),
        ]
        assert clock.sleeps == [30.0, 30.0]

    @pytest.mark.parametrize("params", timeout_cases, ids=lambda params: params.label)
    def test_deadline_includes_failed_calls(self, monkeypatch: pytest.MonkeyPatch, params: Params) -> None:
        # GIVEN an origin that remains unresolved throughout the retry budget
        clock = RefreshClockStub()
        errors = [self._incomplete_error() for _ in params.expected_times]
        stub = RefreshModelStub(clock, [*errors, None], call_duration=params.call_duration)
        backend = JubilantBackend(JubilantClientStub(stub))
        monkeypatch.setattr("juju_jubilant.backend.time", clock)

        # WHEN the ten-minute deadline expires
        with pytest.raises(jubilant.CLIError) as raised:
            backend.refresh_application(TEST_MODEL, "target", revision=205)

        # THEN no attempt starts at the deadline and the last CLI diagnostics are preserved
        assert raised.value is errors[-1]
        assert clock.now == 600.0
        assert [call[0] for call in stub.calls] == params.expected_times
        assert clock.sleeps == params.expected_sleeps

    def test_unrelated_error_is_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # GIVEN a refresh failure unrelated to charm resolution
        clock = RefreshClockStub()
        error = jubilant.CLIError(1, ["juju", "refresh", "target"], "", "ERROR permission denied")
        stub = RefreshModelStub(clock, [error, None])
        backend = JubilantBackend(JubilantClientStub(stub))
        monkeypatch.setattr("juju_jubilant.backend.time", clock)

        # WHEN refreshing, THEN the original error propagates without delay
        with pytest.raises(jubilant.CLIError) as raised:
            backend.refresh_application(TEST_MODEL, "target")

        assert raised.value is error
        assert stub.calls == [(0.0, "target", None, None)]
        assert clock.sleeps == []

    def test_different_error_after_retry_is_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # GIVEN a transient preflight failure followed by a different CLI failure
        clock = RefreshClockStub()
        error = jubilant.CLIError(1, ["juju", "refresh", "target"], "", "ERROR cannot refresh application")
        stub = RefreshModelStub(clock, [self._incomplete_error(), error, None])
        backend = JubilantBackend(JubilantClientStub(stub))
        monkeypatch.setattr("juju_jubilant.backend.time", clock)

        # WHEN retrying, THEN only the recognized preflight failure is retried
        with pytest.raises(jubilant.CLIError) as raised:
            backend.refresh_application(TEST_MODEL, "target")

        assert raised.value is error
        assert stub.calls == [(0.0, "target", None, None), (30.0, "target", None, None)]
        assert clock.sleeps == [30.0]
