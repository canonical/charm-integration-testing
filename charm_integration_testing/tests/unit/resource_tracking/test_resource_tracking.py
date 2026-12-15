# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from juju import JujuControllerHandle, JujuModelHandle
from kubernetes.client import ApiException  # type: ignore[import-untyped]
from kubernetes_client import KubernetesClient, KubernetesClientRegistry
from resource_tracking import (
    CollectedResources,
    DiscrepancyEntry,
    KubernetesResourceCollector,
    ModelResourceDiscrepancy,
    QualifiedSnapshot,
    ResourceDiscrepancyError,
    StateResourceTracker,
    calculate_discrepancies,
    diff_snapshots,
)
from resource_tracking.snapshot import PvcSnapshot, ServiceSnapshot
from resource_tracking.sources import PvcSource
from resource_tracking.tracker import ResourceObservation
from test_suite.scheduler.states import State
from test_suite.test_resource_consistency_report import (
    test_resource_consistency_report as run_resource_consistency_report,
)

from ..extensions.shared import NullJujuBackend

pytest_plugins = ["pytester"]


def _pvc(name: str, storage: str = "1Gi", application: str = "", namespace: str = "test-model") -> PvcSnapshot:
    return PvcSnapshot(
        name=name,
        namespace=namespace,
        storage_class="csi-cephfs",
        requested_storage=storage,
        phase="Bound",
        application=application,
    )


def _qs(snapshot: PvcSnapshot, baseline: PvcSnapshot | None = None) -> QualifiedSnapshot:
    return QualifiedSnapshot(snapshot=snapshot, baseline=baseline)


def _service(name: str, ports: str, service_type: str = "ClusterIP") -> ServiceSnapshot:
    return ServiceSnapshot(
        name=name,
        namespace="test-model",
        service_type=service_type,
        cluster_ip="10.1.2.3",
        ports=ports,
    )


def _raw_pvc(
    name: str,
    storage_class: str | None = "csi-cephfs",
    requested_storage: str | None = "1Gi",
    phase: str | None = "Bound",
    labels: dict[str, str] | None = None,
) -> SimpleNamespace:
    """Build a raw V1PersistentVolumeClaim-like object for PvcSource mapping."""
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels=labels),
        spec=SimpleNamespace(
            storage_class_name=storage_class,
            resources=SimpleNamespace(requests={"storage": requested_storage} if requested_storage else {}),
        ),
        status=SimpleNamespace(phase=phase),
    )


class _FakeKubernetesClient:
    """Minimal stand-in exposing only the method PvcSource depends on."""

    def __init__(self, pvcs: list[SimpleNamespace]) -> None:
        self._pvcs = pvcs
        self.requested_model: str | None = None

    def list_model_pvcs(self, model: str) -> list[SimpleNamespace]:
        self.requested_model = model
        return self._pvcs


class _RaisingKubernetesClient:
    """Stand-in whose PVC listing always raises, to exercise error handling.

    The model is Kubernetes-backed, so the collector runs the source; the failure
    models a transient per-kind list error that must drop only that model's
    observation.
    """

    def __init__(self, error: Exception) -> None:
        self._error = error

    def list_model_pvcs(self, model: str) -> list[SimpleNamespace]:
        raise self._error


class _FakeResourceRegistry:
    """Stand-in returning a fixed set of registered handles."""

    def __init__(self, handles: list[object]) -> None:
        self._handles = handles

    def registered_handles(self) -> list[object]:
        return self._handles


class _FakeJujuBackend(NullJujuBackend):
    """Stand-in exposing only the method KubernetesResourceCollector depends on."""

    def __init__(
        self, clients_by_controller: dict[str, object | None] | None = None, error: Exception | None = None
    ) -> None:
        self._clients_by_controller = clients_by_controller or {}
        self._error = error

    def kubernetes_cloud_for_model(self, model: JujuModelHandle) -> str | None:
        if self._error is not None:
            raise self._error
        return f"cloud-{model.controller}" if self._clients_by_controller.get(model.controller) is not None else None


def _kubernetes_client_registry(backend: _FakeJujuBackend) -> KubernetesClientRegistry:
    clients = backend._clients_by_controller
    kubeconfigs = {f"cloud-{controller}": Path(controller) for controller, client in clients.items() if client}
    return KubernetesClientRegistry(
        kubeconfigs,
        client_factory=lambda kubeconfig: cast(KubernetesClient, clients[kubeconfig.name]),
    )


class _FakeCollector:
    """Stand-in ResourceCollector returning fixed collected resources."""

    def __init__(self, collected: list[CollectedResources]) -> None:
        self._collected = collected

    def collect(self, logger: logging.Logger) -> list[CollectedResources]:
        return self._collected


_LOGGER = logging.getLogger("test-resource-tracking")


class TestPvcSource:
    def test_maps_raw_pvc_fields_to_snapshot(self) -> None:
        # GIVEN a client returning a single raw PVC
        client = _FakeKubernetesClient([_raw_pvc("data-postgresql-0")])

        # WHEN the source collects snapshots for a model
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN each field is mapped onto a PvcSnapshot scoped to the model namespace
        assert snapshots == [
            PvcSnapshot(
                name="data-postgresql-0",
                namespace="test-model",
                storage_class="csi-cephfs",
                requested_storage="1Gi",
                phase="Bound",
            )
        ]
        assert client.requested_model == "test-model"

    def test_missing_storage_class_and_request_default_to_empty(self) -> None:
        # GIVEN a raw PVC without a storage class or storage request
        client = _FakeKubernetesClient([_raw_pvc("data-0", storage_class=None, requested_storage=None, phase=None)])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN the optional fields default to empty strings
        assert snapshots == [
            PvcSnapshot(
                name="data-0",
                namespace="test-model",
                storage_class="",
                requested_storage="",
                phase="",
            )
        ]

    def test_owning_application_is_read_from_the_name_label(self) -> None:
        # GIVEN a raw PVC labelled with its owning Juju application
        client = _FakeKubernetesClient([_raw_pvc("pgdata-target-0", labels={"app.kubernetes.io/name": "target"})])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN the snapshot records the owning application
        assert snapshots[0].application == "target"

    def test_missing_name_label_leaves_application_empty(self) -> None:
        # GIVEN a raw PVC without the owning-application label
        client = _FakeKubernetesClient([_raw_pvc("data-0", labels={"other": "label"})])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN the application defaults to empty
        assert snapshots[0].application == ""

    def test_volatile_volume_id_in_name_is_normalized(self) -> None:
        # GIVEN a Juju charm-storage PVC whose name embeds a volatile 8-hex volume id
        client = _FakeKubernetesClient([_raw_pvc("postgresql-k8s-pgdata-b0ba0188-postgresql-k8s-0")])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN the volume id is replaced with a placeholder, stabilising the name
        assert snapshots[0].name == "postgresql-k8s-pgdata-<volume-id>-postgresql-k8s-0"

    def test_different_volume_ids_normalize_to_the_same_identity(self) -> None:
        # GIVEN the same logical claim seen across two visits with different volume ids
        first = PvcSource().collect(
            _FakeKubernetesClient([_raw_pvc("postgresql-k8s-pgdata-b0ba0188-postgresql-k8s-0")]),  # type: ignore[arg-type]
            "test-model",
        )[0]
        second = PvcSource().collect(
            _FakeKubernetesClient([_raw_pvc("postgresql-k8s-pgdata-81a553d9-postgresql-k8s-0")]),  # type: ignore[arg-type]
            "test-model",
        )[0]

        # THEN the normalized identity matches, so it is not diffed as missing/extra
        assert first.identity == second.identity

    def test_name_without_a_volume_id_is_left_unchanged(self) -> None:
        # GIVEN a PVC name that carries no 8-hex volume id
        client = _FakeKubernetesClient([_raw_pvc("data-postgresql-0")])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN the name passes through untouched
        assert snapshots[0].name == "data-postgresql-0"

    def test_only_the_volume_id_segment_is_normalized_when_name_has_two_hex_segments(self) -> None:
        # GIVEN a name carrying an earlier hex-like segment as well as the real volume id
        first = PvcSource().collect(
            _FakeKubernetesClient([_raw_pvc("deadbeef-pgdata-b0ba0188-postgresql-k8s-0")]),  # type: ignore[arg-type]
            "test-model",
        )[0]
        second = PvcSource().collect(
            _FakeKubernetesClient([_raw_pvc("deadbeef-pgdata-81a553d9-postgresql-k8s-0")]),  # type: ignore[arg-type]
            "test-model",
        )[0]

        # THEN only the trailing volume id is replaced; the earlier hex segment is preserved
        assert first.name == "deadbeef-pgdata-<volume-id>-postgresql-k8s-0"
        # AND the same logical claim across visits still normalizes to one identity
        assert first.identity == second.identity

    def test_distinct_claims_sharing_a_volume_id_position_do_not_collapse(self) -> None:
        # GIVEN two claims that differ only in an earlier hex-like segment
        first = PvcSource().collect(
            _FakeKubernetesClient([_raw_pvc("deadbeef-pgdata-b0ba0188-postgresql-k8s-0")]),  # type: ignore[arg-type]
            "test-model",
        )[0]
        second = PvcSource().collect(
            _FakeKubernetesClient([_raw_pvc("cafed00d-pgdata-b0ba0188-postgresql-k8s-0")]),  # type: ignore[arg-type]
            "test-model",
        )[0]

        # THEN the preserved earlier segment keeps them as distinct identities
        assert first.identity != second.identity

    def test_none_spec_and_status_do_not_abort_collection(self) -> None:
        # GIVEN a raw PVC whose optional spec/status subtrees are entirely None
        raw = SimpleNamespace(
            metadata=SimpleNamespace(name="data-0", labels=None),
            spec=None,
            status=None,
        )
        client = _FakeKubernetesClient([raw])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN the snapshot is produced with empty defaults instead of raising
        assert snapshots == [
            PvcSnapshot(
                name="data-0",
                namespace="test-model",
                storage_class="",
                requested_storage="",
                phase="",
            )
        ]

    def test_none_resources_default_requested_storage_to_empty(self) -> None:
        # GIVEN a raw PVC whose spec has no resources block
        raw = SimpleNamespace(
            metadata=SimpleNamespace(name="data-0", labels=None),
            spec=SimpleNamespace(storage_class_name="csi-cephfs", resources=None),
            status=SimpleNamespace(phase="Bound"),
        )
        client = _FakeKubernetesClient([raw])

        # WHEN the source collects snapshots
        snapshots = PvcSource().collect(client, "test-model")  # type: ignore[arg-type]

        # THEN requested_storage defaults to empty while other fields map through
        assert snapshots == [
            PvcSnapshot(
                name="data-0",
                namespace="test-model",
                storage_class="csi-cephfs",
                requested_storage="",
                phase="Bound",
            )
        ]


class TestStateResourceTracker:
    def test_record_accumulates_observations_in_order(self) -> None:
        # GIVEN a tracker
        tracker = StateResourceTracker()

        # WHEN two observations are recorded
        tracker.record(State.DEPLOYED, "controller-a", "model-a", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "controller-b", "model-b", frozenset())

        # THEN they are stored in order
        assert tracker.observations() == (
            ResourceObservation(State.DEPLOYED, "controller-a", "model-a", frozenset({_pvc("data-0")})),
            ResourceObservation(State.DEPLOYED, "controller-b", "model-b", frozenset()),
        )

    def test_collect_records_each_collectors_resources(self) -> None:
        # GIVEN two collectors each reporting resources for a model
        collector_a = _FakeCollector([CollectedResources("controller-a", "model-a", frozenset({_pvc("data-0")}))])
        collector_b = _FakeCollector([CollectedResources("controller-b", "model-b", frozenset())])
        tracker = StateResourceTracker()

        # WHEN the tracker collects for a state with a skip for one model
        tracker.collect(
            State.DEPLOYED,
            [collector_a, collector_b],
            _LOGGER,
            skips={("controller-a", "model-a", "target"): frozenset({"pvc"})},
        )

        # THEN every collector's resources are recorded under that state
        assert tracker.observations() == (
            ResourceObservation(
                State.DEPLOYED,
                "controller-a",
                "model-a",
                frozenset({_pvc("data-0")}),
                (("target", frozenset({"pvc"})),),
            ),
            ResourceObservation(State.DEPLOYED, "controller-b", "model-b", frozenset()),
        )


class TestKubernetesResourceCollector:
    def test_collects_snapshots_for_each_registered_model(self) -> None:
        # GIVEN a registry with a model handle (and a non-model handle to skip)
        registry = _FakeResourceRegistry(
            [
                JujuControllerHandle(controller="test-controller"),
                JujuModelHandle(controller="test-controller", model="test-model"),
            ]
        )
        client = _FakeKubernetesClient([_raw_pvc("data-0")])
        backend = _FakeJujuBackend({"test-controller": client})

        # WHEN the collector gathers resources
        collected = KubernetesResourceCollector(
            backend,
            _kubernetes_client_registry(backend),
            registry,  # type: ignore[arg-type]
        ).collect(_LOGGER)

        # THEN only the model handle yields a snapshot set
        assert collected == [CollectedResources("test-controller", "test-model", frozenset({_pvc("data-0")}))]

    def test_source_errors_drop_the_whole_model_observation(self) -> None:
        # GIVEN a model whose namespace exists but whose PVC listing transiently fails
        registry = _FakeResourceRegistry([JujuModelHandle(controller="test-controller", model="test-model")])
        client = _RaisingKubernetesClient(ApiException(status=404))
        backend = _FakeJujuBackend({"test-controller": client})

        # WHEN the collector gathers resources
        collected = KubernetesResourceCollector(
            backend,
            _kubernetes_client_registry(backend),
            registry,  # type: ignore[arg-type]
        ).collect(_LOGGER)

        # THEN no observation is recorded, so a partial snapshot is never diffed as drift
        assert collected == []

    def test_collects_every_snapshot_uniformly(self) -> None:
        # GIVEN two PVCs owned by different applications
        registry = _FakeResourceRegistry([JujuModelHandle(controller="test-controller", model="test-model")])
        client = _FakeKubernetesClient(
            [
                _raw_pvc("pgdata-target-0", labels={"app.kubernetes.io/name": "target"}),
                _raw_pvc("data-neighbor-0", labels={"app.kubernetes.io/name": "neighbor"}),
            ]
        )
        backend = _FakeJujuBackend({"test-controller": client})

        # WHEN the collector gathers resources
        collected = KubernetesResourceCollector(
            backend,
            _kubernetes_client_registry(backend),
            registry,  # type: ignore[arg-type]
        ).collect(_LOGGER)

        # THEN every snapshot is recorded; per-charm skips are applied at diff time
        assert collected == [
            CollectedResources(
                "test-controller",
                "test-model",
                frozenset(
                    {
                        _pvc("pgdata-target-0", application="target"),
                        _pvc("data-neighbor-0", application="neighbor"),
                    }
                ),
            )
        ]

    def test_each_controller_is_queried_against_its_own_cluster(self) -> None:
        # GIVEN a CMR-style registry with models on two different Kubernetes controllers
        registry = _FakeResourceRegistry(
            [
                JujuModelHandle(controller="target-controller", model="target-model"),
                JujuModelHandle(controller="neighbor-controller", model="neighbor-model"),
            ]
        )
        target_client = _FakeKubernetesClient([_raw_pvc("data-target-0")])
        neighbor_client = _FakeKubernetesClient([_raw_pvc("data-neighbor-0")])
        backend = _FakeJujuBackend({"target-controller": target_client, "neighbor-controller": neighbor_client})

        # WHEN the collector gathers resources, resolving a client per controller dynamically
        collected = KubernetesResourceCollector(
            backend,
            _kubernetes_client_registry(backend),
            registry,  # type: ignore[arg-type]
        ).collect(_LOGGER)

        # THEN each model is queried against its own controller's client
        assert target_client.requested_model == "target-model"
        assert neighbor_client.requested_model == "neighbor-model"
        assert set(collected) == {
            CollectedResources(
                "target-controller", "target-model", frozenset({_pvc("data-target-0", namespace="target-model")})
            ),
            CollectedResources(
                "neighbor-controller",
                "neighbor-model",
                frozenset({_pvc("data-neighbor-0", namespace="neighbor-model")}),
            ),
        }

    def test_models_on_a_controller_without_a_kubernetes_client_are_skipped(self) -> None:
        # GIVEN a CMR-style registry where the neighbor controller has no Kubernetes
        # client (e.g. it is bootstrapped on OpenStack, not Kubernetes)
        registry = _FakeResourceRegistry(
            [
                JujuModelHandle(controller="target-controller", model="target-model"),
                JujuModelHandle(controller="neighbor-controller", model="neighbor-model"),
            ]
        )
        target_client = _FakeKubernetesClient([_raw_pvc("data-target-0")])
        backend = _FakeJujuBackend({"target-controller": target_client})

        # WHEN the collector gathers resources with only the target controller resolvable
        collected = KubernetesResourceCollector(
            backend,
            _kubernetes_client_registry(backend),
            registry,  # type: ignore[arg-type]
        ).collect(_LOGGER)

        # THEN only the target model is recorded; the non-Kubernetes neighbor is skipped entirely
        assert collected == [
            CollectedResources(
                "target-controller", "target-model", frozenset({_pvc("data-target-0", namespace="target-model")})
            )
        ]

    def test_client_resolution_errors_are_skipped(self) -> None:
        # GIVEN a backend whose client resolution raises (e.g. the controller is unreachable)
        registry = _FakeResourceRegistry([JujuModelHandle(controller="test-controller", model="test-model")])
        backend = _FakeJujuBackend(error=RuntimeError("controller unreachable"))

        # WHEN the collector gathers resources
        collected = KubernetesResourceCollector(
            backend,
            _kubernetes_client_registry(backend),
            registry,  # type: ignore[arg-type]
        ).collect(_LOGGER)

        # THEN the model is skipped entirely, same as an unresolvable controller
        assert collected == []


class TestDiffSnapshots:
    def test_missing_and_extra_are_grouped_by_qualifier(self) -> None:
        # GIVEN a baseline PVC replaced by a differently-named one
        baseline = frozenset({_pvc("data-0")})
        current = frozenset({_pvc("data-1")})

        # WHEN the two snapshot sets are diffed
        qualifiers = diff_snapshots(baseline, current)

        # THEN the dropped PVC is 'missing' and the new one is 'extra'
        assert qualifiers == {"missing": (_qs(_pvc("data-0")),), "extra": (_qs(_pvc("data-1")),)}

    def test_identical_sets_yield_no_qualifiers(self) -> None:
        # GIVEN two identical snapshot sets
        snapshots = frozenset({_pvc("data-0")})

        # WHEN they are diffed
        qualifiers = diff_snapshots(snapshots, snapshots)

        # THEN no qualifier is present at all (empty qualifiers are omitted)
        assert qualifiers == {}

    def test_qualifiers_are_sorted_by_identity(self) -> None:
        # GIVEN a baseline that gains two extra PVCs out of identity order
        baseline: frozenset[PvcSnapshot] = frozenset()
        current = frozenset({_pvc("data-1"), _pvc("data-0")})

        # WHEN the sets are diffed
        qualifiers = diff_snapshots(baseline, current)

        # THEN the extra PVCs are returned sorted by identity
        assert qualifiers["extra"] == (_qs(_pvc("data-0")), _qs(_pvc("data-1")))

    def test_in_place_change_is_a_modification_not_missing_extra(self) -> None:
        # GIVEN a PVC that keeps its name but is resized in place
        baseline = frozenset({_pvc("data-0", storage="1Gi")})
        current = frozenset({_pvc("data-0", storage="2Gi")})

        # WHEN the sets are diffed
        qualifiers = diff_snapshots(baseline, current)

        # THEN it reads as a single 'resized' qualifier carrying its baseline,
        # never as a missing/extra pair
        assert qualifiers == {"resized": (_qs(_pvc("data-0", storage="2Gi"), baseline=_pvc("data-0", storage="1Gi")),)}

    def test_ports_appearing_from_empty_is_not_flagged(self) -> None:
        # GIVEN a Service first seen without ports (placeholder filtered out) then
        # observed with its real ports opened
        baseline = frozenset({_service("target", ports="")})
        current = frozenset({_service("target", ports="5432/TCP,8008/TCP")})

        # WHEN the sets are diffed
        qualifiers = diff_snapshots(baseline, current)

        # THEN the empty->real transition is not reported as ports_changed
        assert qualifiers == {}

    def test_ports_change_between_real_sets_is_flagged(self) -> None:
        # GIVEN a Service whose established port set changes
        baseline = frozenset({_service("target", ports="5432/TCP,8008/TCP")})
        current = frozenset({_service("target", ports="5432/TCP")})

        # WHEN the sets are diffed
        qualifiers = diff_snapshots(baseline, current)

        # THEN the real change is reported as ports_changed
        assert qualifiers == {
            "ports_changed": (
                QualifiedSnapshot(
                    snapshot=_service("target", ports="5432/TCP"),
                    baseline=_service("target", ports="5432/TCP,8008/TCP"),
                ),
            )
        }


class TestCalculateDiscrepancies:
    def test_first_visit_records_baseline_without_discrepancy(self) -> None:
        # GIVEN a single observation for a state
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))

        # WHEN discrepancies are calculated
        # THEN the first visit establishes a baseline and reports nothing
        assert calculate_discrepancies(tracker.observations()) == []

    def test_identical_revisit_reports_no_discrepancy(self) -> None:
        # GIVEN a state visited twice with the same resources
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))

        # WHEN discrepancies are calculated THEN nothing is reported
        assert calculate_discrepancies(tracker.observations()) == []

    def test_missing_resource_on_revisit_is_reported(self) -> None:
        # GIVEN a baseline with two PVCs revisited with one missing
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0"), _pvc("data-1")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN the missing PVC is reported and nothing is extra
        assert discrepancies == [
            ModelResourceDiscrepancy(
                state=State.DEPLOYED,
                controller="test-controller",
                model="test-model",
                qualified={"missing": (_qs(_pvc("data-1")),)},
            )
        ]

    def test_extra_resource_on_revisit_is_reported(self) -> None:
        # GIVEN a baseline with one PVC revisited with an unexpected extra
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0"), _pvc("data-1")}))

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN the extra PVC is reported and nothing is missing
        assert discrepancies[0].qualified == {"extra": (_qs(_pvc("data-1")),)}

    def test_missing_and_extra_reported_together(self) -> None:
        # GIVEN a baseline PVC replaced by a differently-named one on revisit
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-1")}))

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN both the missing and the extra PVC are reported in one discrepancy
        assert discrepancies[0].qualified == {
            "missing": (_qs(_pvc("data-0")),),
            "extra": (_qs(_pvc("data-1")),),
        }

    def test_resized_pvc_is_reported_as_a_modification(self) -> None:
        # GIVEN a baseline PVC resized in place on revisit
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0", storage="1Gi")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0", storage="2Gi")}))

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN a single 'resized' qualifier carries both baseline and current
        assert discrepancies[0].qualified == {
            "resized": (_qs(_pvc("data-0", storage="2Gi"), baseline=_pvc("data-0", storage="1Gi")),)
        }

    def test_phase_change_alone_is_not_a_discrepancy(self) -> None:
        # GIVEN a baseline PVC that reappears in a different phase
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))
        pending = PvcSnapshot(
            name="data-0",
            namespace="test-model",
            storage_class="csi-cephfs",
            requested_storage="1Gi",
            phase="Pending",
        )
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({pending}))

        # WHEN discrepancies are calculated
        # THEN identity (which excludes phase) matches and nothing is reported
        assert calculate_discrepancies(tracker.observations()) == []

    def test_different_states_have_independent_baselines(self) -> None:
        # GIVEN baselines recorded and revisited for two different states
        tracker = StateResourceTracker()
        tracker.record(State.EMPTY_MODEL, "test-controller", "test-model", frozenset())
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))
        tracker.record(State.EMPTY_MODEL, "test-controller", "test-model", frozenset())
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))

        # WHEN discrepancies are calculated THEN neither state reports one
        assert calculate_discrepancies(tracker.observations()) == []

    def test_same_state_different_models_are_independent(self) -> None:
        # GIVEN the same state tracked across two models
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "controller-a", "model-a", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "controller-b", "model-b", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "controller-a", "model-a", frozenset())
        tracker.record(State.DEPLOYED, "controller-b", "model-b", frozenset({_pvc("data-0")}))

        # WHEN discrepancies are calculated THEN only model-a reports one
        discrepancies = calculate_discrepancies(tracker.observations())
        assert len(discrepancies) == 1
        assert discrepancies[0].model == "model-a"

    def test_same_model_name_on_different_controllers_is_independent(self) -> None:
        # GIVEN a CMR run where two controllers each have a model with the same name
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "controller-a", "shared-name", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "controller-b", "shared-name", frozenset())
        tracker.record(State.DEPLOYED, "controller-a", "shared-name", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "controller-b", "shared-name", frozenset())

        # WHEN discrepancies are calculated
        # THEN each controller keeps its own baseline, so neither reads as drift of the other
        assert calculate_discrepancies(tracker.observations()) == []

    def test_skips_are_scoped_to_the_owning_application(self) -> None:
        # GIVEN two applications' PVCs where only the skipping one drifts
        tracker = StateResourceTracker()
        tracker.record(
            State.DEPLOYED,
            "test-controller",
            "test-model",
            frozenset({_pvc("data-target-0", application="target"), _pvc("data-neighbor-0", application="neighbor")}),
            {"target": frozenset({"pvc"})},
        )
        tracker.record(
            State.DEPLOYED,
            "test-controller",
            "test-model",
            frozenset({_pvc("data-neighbor-0", application="neighbor")}),
        )

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN the skipped application's dropped PVC is excluded, so nothing is reported
        assert discrepancies == []

    def test_skips_are_scoped_to_the_owning_model(self) -> None:
        # GIVEN the same application drifting a PVC in two models, skipped in only one
        tracker = StateResourceTracker()
        tracker.record(
            State.DEPLOYED,
            "controller-a",
            "model-a",
            frozenset({_pvc("data-0", application="target")}),
            {"target": frozenset({"pvc"})},
        )
        tracker.record(State.DEPLOYED, "controller-b", "model-b", frozenset({_pvc("data-0", application="target")}))
        tracker.record(State.DEPLOYED, "controller-a", "model-a", frozenset())
        tracker.record(State.DEPLOYED, "controller-b", "model-b", frozenset())

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN only model-b, which does not opt out, reports the dropped PVC
        assert len(discrepancies) == 1
        assert discrepancies[0].model == "model-b"

    def test_skip_excludes_kind_uniformly_across_visits(self) -> None:
        # GIVEN a skipped PVC observed before the skip was resolved for the model
        tracker = StateResourceTracker()
        tracker.record(
            State.DEPLOYED,
            "test-controller",
            "test-model",
            frozenset({_pvc("data-0", application="target")}),
        )
        tracker.record(
            State.DEPLOYED,
            "test-controller",
            "test-model",
            frozenset(),
            {"target": frozenset({"pvc"})},
        )

        # WHEN discrepancies are calculated
        discrepancies = calculate_discrepancies(tracker.observations())

        # THEN the recorded skip is applied uniformly to both visits, so no drift is reported
        assert discrepancies == []


class TestModelResourceDiscrepancyEntries:
    def test_missing_yields_structured_entry(self) -> None:
        # GIVEN a discrepancy with a missing PVC
        snapshot = _pvc("data-1")
        discrepancy = ModelResourceDiscrepancy(
            state=State.DEPLOYED,
            controller="test-controller",
            model="test-model",
            qualified={"missing": (_qs(snapshot),)},
        )

        # WHEN enumerating structured entries
        entries = list(discrepancy.entries())

        # THEN the entry carries generic selectable dimensions plus run context,
        # with no baseline counterpart for a presence qualifier
        assert entries == [
            DiscrepancyEntry(
                resource_type="pvc",
                qualifier="missing",
                state="deployed",
                controller="test-controller",
                model="test-model",
                snapshot=snapshot,
                baseline=None,
            )
        ]

    def test_extra_yields_structured_entry(self) -> None:
        # GIVEN a discrepancy with an extra PVC
        snapshot = _pvc("data-1")
        discrepancy = ModelResourceDiscrepancy(
            state=State.DEPLOYED,
            controller="test-controller",
            model="test-model",
            qualified={"extra": (_qs(snapshot),)},
        )

        # WHEN enumerating structured entries
        entries = list(discrepancy.entries())

        # THEN the extra PVC is reported with the 'extra' qualifier
        assert entries == [
            DiscrepancyEntry(
                resource_type="pvc",
                qualifier="extra",
                state="deployed",
                controller="test-controller",
                model="test-model",
                snapshot=snapshot,
                baseline=None,
            )
        ]

    def test_modification_entry_carries_baseline(self) -> None:
        # GIVEN a resized PVC discrepancy carrying both baseline and current
        baseline = _pvc("data-0", storage="1Gi")
        current = _pvc("data-0", storage="2Gi")
        discrepancy = ModelResourceDiscrepancy(
            state=State.DEPLOYED,
            controller="test-controller",
            model="test-model",
            qualified={"resized": (_qs(current, baseline=baseline),)},
        )

        # WHEN enumerating structured entries
        entries = list(discrepancy.entries())

        # THEN the entry exposes the drifted snapshot and its first-visit baseline
        assert entries == [
            DiscrepancyEntry(
                resource_type="pvc",
                qualifier="resized",
                state="deployed",
                controller="test-controller",
                model="test-model",
                snapshot=current,
                baseline=baseline,
            )
        ]


class TestResourceConsistencyReport:
    """The end-of-suite report test raises a structured error on discrepancies."""

    def test_passes_when_consistent(self) -> None:
        # GIVEN a tracker whose state re-entry is consistent
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))

        # WHEN the report runs THEN it does not raise
        run_resource_consistency_report(tracker)

    def test_raises_with_discrepancies_on_drift(self) -> None:
        # GIVEN a tracker whose revisit dropped a PVC
        tracker = StateResourceTracker()
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0"), _pvc("data-1")}))
        tracker.record(State.DEPLOYED, "test-controller", "test-model", frozenset({_pvc("data-0")}))

        # WHEN the report runs THEN it raises carrying the structured discrepancies
        with pytest.raises(ResourceDiscrepancyError) as excinfo:
            run_resource_consistency_report(tracker)

        assert excinfo.value.discrepancies == (
            ModelResourceDiscrepancy(
                state=State.DEPLOYED,
                controller="test-controller",
                model="test-model",
                qualified={"missing": (_qs(_pvc("data-1")),)},
            ),
        )


class TestTrackStateResources:
    def test_teardown_does_not_request_another_fixture(self, pytester: pytest.Pytester) -> None:
        pytester.makeconftest(
            """
            import logging
            from types import SimpleNamespace

            import pytest
            from juju import JujuModelHandle

            pytest_plugins = ["test_suite.fixtures.resource_tracking"]

            def pytest_addoption(parser):
                parser.addoption("--charm-overrides", default=None)

            def pytest_configure(config):
                config.addinivalue_line("markers", "state(requires, provides): test suite environment state")

            @pytest.fixture
            def session_resource_registry():
                model = JujuModelHandle(controller="test-controller", model="test-model")
                return SimpleNamespace(registered_handles=lambda: [model])

            @pytest.fixture(scope="session")
            def juju_client():
                backend = SimpleNamespace(kubernetes_cloud_for_model=lambda _: None)
                return SimpleNamespace(backend=backend)

            @pytest.fixture
            def kubernetes_client_registry():
                return object()

            @pytest.fixture
            def logger():
                return logging.getLogger("test")
            """
        )
        pytester.makepyfile(
            """
            import pytest
            from test_suite.scheduler.states import State

            @pytest.mark.state(requires=State.EMPTY_MODEL, provides=State.DEPLOYED)
            def test_state_marked_test(juju_client):
                pass
            """
        )

        result = pytester.runpytest("-q")

        result.assert_outcomes(passed=1)

    def test_resolves_skips_before_teardown_and_keeps_bundle_runs_lazy(self, pytester: pytest.Pytester) -> None:
        overrides_dir = pytester.path / "overrides"
        overrides_dir.mkdir()
        (overrides_dir / "postgresql-k8s.yaml").write_text(
            "overrides:\n"
            "  - criteria:\n"
            "      - track: '14'\n"
            "    resource_tracking:\n"
            "      skip:\n"
            "        - pvc\n",
            encoding="utf-8",
        )
        pytester.makeconftest(
            """
            import logging
            from types import SimpleNamespace

            import pytest
            from juju import JujuModelHandle

            pytest_plugins = ["test_suite.fixtures.resource_tracking"]
            client_requests = []

            @pytest.fixture
            def local_charm_context():
                return lambda *_: None

            def pytest_addoption(parser):
                parser.addoption("--charm-overrides", default=None)

            def pytest_configure(config):
                config.addinivalue_line("markers", "state(requires, provides): test suite environment state")

            @pytest.fixture
            def session_resource_registry(request):
                handles = []
                if request.node.name == "test_teardown":
                    handles.append(JujuModelHandle(controller="test-controller", model="test-model"))
                return SimpleNamespace(registered_handles=lambda: handles, handles=handles)

            @pytest.fixture(scope="session")
            def juju_client():
                client_requests.append(True)
                application = SimpleNamespace(
                    charm="postgresql-k8s", channel="14/stable", base="ubuntu@22.04", is_local=False
                )
                return SimpleNamespace(
                    backend=SimpleNamespace(kubernetes_cloud_for_model=lambda _: None),
                    list_applications=lambda model: {"postgresql": application},
                )

            @pytest.fixture
            def kubernetes_client_registry():
                return object()

            @pytest.fixture
            def logger():
                return logging.getLogger("test")

            @pytest.fixture
            def client_request_log():
                return client_requests
            """
        )
        pytester.makepyfile(
            """
            import pytest
            from test_suite.scheduler.states import State

            def test_bundle_only(resource_tracking_skips_by_application, client_request_log):
                assert resource_tracking_skips_by_application == {}
                assert not client_request_log

            @pytest.mark.state(requires=State.DEPLOYED, provides=State.EMPTY_MODEL)
            def test_teardown(resource_tracking_skips_by_application, session_resource_registry):
                assert resource_tracking_skips_by_application == {
                    ("test-controller", "test-model", "postgresql"): frozenset({"pvc"})
                }
                session_resource_registry.handles.clear()
            """
        )

        result = pytester.runpytest("--charm-overrides", str(overrides_dir), "-q")

        result.assert_outcomes(passed=2)

    @pytest.mark.parametrize(
        ("before", "after", "expected"),
        [
            pytest.param("published", "local", {"pvc", "secret"}, id="published-to-local"),
            pytest.param("local", "published", {"pvc", "secret"}, id="local-to-published"),
            pytest.param(None, "local", {"pvc"}, id="deploy-local"),
        ],
    )
    def test_post_test_skips_follow_live_target_origin(
        self, pytester: pytest.Pytester, before: str | None, after: str, expected: set[str]
    ) -> None:
        overrides_dir = pytester.path / "overrides"
        overrides_dir.mkdir()
        (overrides_dir / "postgresql-k8s.yaml").write_text(
            "overrides:\n"
            "  - criteria:\n"
            "      - track: '14'\n"
            "    resource_tracking:\n"
            "      skip: [pvc]\n"
            "  - criteria:\n"
            "      - track: '16'\n"
            "    resource_tracking:\n"
            "      skip: [secret]\n",
            encoding="utf-8",
        )
        pytester.makeconftest(
            f"""
            import json
            import logging
            from pathlib import Path
            from types import SimpleNamespace

            import pytest
            from juju import CharmChannel, JujuApplicationInfo, JujuModelHandle

            from bundle_builder_x import Charm

            pytest_plugins = ["test_suite.fixtures.resource_tracking", "test_suite.fixtures.integration_spec"]
            MODEL = JujuModelHandle(controller="test-controller", model="test-model")
            APPS = {{
                "local": JujuApplicationInfo("postgresql-k8s", 0, None, "22.04", is_local=True),
                "published": JujuApplicationInfo("postgresql-k8s", 495, CharmChannel.parse("16/edge"), "22.04"),
            }}
            LIVE = {{"origin": {before!r}}}
            HANDLES = [MODEL] if LIVE["origin"] else []

            def pytest_addoption(parser):
                parser.addoption("--charm-overrides", default=None)

            def pytest_configure(config):
                config.addinivalue_line("markers", "state(requires, provides): test suite environment state")

            @pytest.fixture
            def session_resource_registry():
                return SimpleNamespace(registered_handles=lambda: HANDLES)

            @pytest.fixture(scope="session")
            def juju_client():
                return SimpleNamespace(
                    backend=SimpleNamespace(kubernetes_cloud_for_model=lambda _: None),
                    list_applications=lambda model: {{"target": APPS[LIVE["origin"]]}},
                )

            @pytest.fixture(scope="session")
            def target_model_ref():
                return MODEL

            @pytest.fixture(scope="session")
            def target_application():
                return "target"

            @pytest.fixture(scope="session")
            def target_arch():
                return "amd64"

            @pytest.fixture(scope="session")
            def target_resolved_charm():
                return Charm(
                    name="postgresql-k8s",
                    source_path=Path("/tmp/local.charm"),
                    channel="14/stable",
                    revision=0,
                    ubuntu_version="22.04",
                    ubuntu_arch="amd64",
                    endpoints={{}},
                    platforms=["kubernetes"],
                )

            @pytest.fixture(scope="session")
            def state_resource_tracker():
                def collect(provides, collectors, logger, skips):
                    recorded = {{str(scope): sorted(kinds) for scope, kinds in skips.items()}}
                    Path("skips.json").write_text(json.dumps(recorded))
                return SimpleNamespace(collect=collect)

            @pytest.fixture
            def kubernetes_client_registry():
                return object()

            @pytest.fixture
            def logger():
                return logging.getLogger("test")
            """
        )
        pytester.makepyfile(
            f"""
            import pytest
            from conftest import HANDLES, LIVE, MODEL
            from test_suite.scheduler.states import State

            @pytest.mark.state(requires=State.DEPLOYED_WITH_OLD_REVISION, provides=State.DEPLOYED)
            def test_transition():
                LIVE["origin"] = {after!r}
                HANDLES[:] = [MODEL]
            """
        )

        result = pytester.runpytest("--charm-overrides", str(overrides_dir), "-q")

        result.assert_outcomes(passed=1)
        recorded = json.loads((pytester.path / "skips.json").read_text())
        scope = str(("test-controller", "test-model", "target"))
        assert set(recorded.get(scope, [])) == expected
