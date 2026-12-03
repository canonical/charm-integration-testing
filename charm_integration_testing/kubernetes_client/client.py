# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from time import monotonic, sleep
from typing import Any, Callable, Collection, TypeVar

from kubernetes import client as K8sClient  # type: ignore[import-untyped]
from kubernetes import watch
from kubernetes.client import ApiException  # type: ignore[import-untyped]
from urllib3.exceptions import ProtocolError, ReadTimeoutError

from kubernetes_client.backend import KubernetesBackend

T = TypeVar("T")


class PodStatus(Enum):
    PENDING = "Pending"
    RUNNING = "Running"
    SUCCEEDED = "Succeeded"
    FAILED = "Failed"
    UNKNOWN = "Unknown"


@dataclass(frozen=True)
class CharmPod:
    unit: str
    name: str
    uid: str


class KubernetesClient:
    backend: KubernetesBackend

    # `timeout_seconds` on a watch is only a server-side hint: the server is expected to close
    # the connection once it elapses, but nothing guarantees it will (e.g. a proxy or an
    # unresponsive API server can leave the connection open with no data and no error). These
    # bound the watch's underlying HTTP request itself so a stalled stream can't block past its
    # budget regardless of what the server does.
    _WATCH_CONNECT_TIMEOUT_SECONDS = 10
    _WATCH_READ_TIMEOUT_BUFFER_SECONDS = 30

    def __init__(
        self,
        backend: KubernetesBackend,
        logger: logging.Logger | None = None,
        default_timeout: timedelta = timedelta(minutes=5),
        default_delay: timedelta = timedelta(seconds=1),
        watch_factory: Callable[[], watch.Watch] = watch.Watch,
    ):
        self.backend = backend
        self.logger = logger or logging.getLogger(__name__)

        self.default_timeout = default_timeout
        self.default_delay = default_delay
        self.watch_factory = watch_factory

    def get_charm_pods(
        self, application_name: str, model: str
    ) -> list[K8sClient.V1Pod]:  # multiple pods per a charm, depends on charm name and unit number
        """
        Gets all pods in the specified namespace that belong to the given application.

        Filters server-side on Juju's standard Kubernetes name label
        (``app.kubernetes.io/name``), which Juju sets on every pod regardless of
        whether the charm's workload is deployed as a StatefulSet (pod names like
        ``<app>-0``) or a Deployment (pod names like ``<app>-<replicaset-hash>-<pod-hash>``).
        Matching on pod name patterns is unreliable across workload kinds; the label
        is the stable identifier.

        Args:
            application_name: Name of the application to filter pods by
            model: Model name the application is deployed in (used as the namespace name)
        Raises:
            ApiException: If there is an error communicating with the Kubernetes API
        Returns:
            List of pods that match the given application name in the specified namespace
        """
        pods = self.backend.core_v1_api.list_namespaced_pod(
            model,  # juju creates a namespace for each model
            label_selector=f"app.kubernetes.io/name={application_name}",
        )
        return list(pods.items)

    def get_ready_charm_pods_by_unit(
        self,
        application: str,
        namespace: str,
        units: Collection[str],
        timeout: timedelta,
    ) -> dict[str, CharmPod]:
        """Return each ready charm pod's stable identity, keyed by its Juju unit."""
        pods = self.wait_for_charm_pods_ready(
            application,
            namespace,
            expected_count=len(units),
            timeout=timeout,
        )
        if len(pods) != len(units):
            raise RuntimeError(
                f"Expected one workload pod per Juju unit for {application}, "
                f"found {len(pods)} pods for {len(units)} units."
            )

        unit_names = set(units)
        pods_by_unit: dict[str, CharmPod] = {}
        for pod in pods:
            metadata = pod.metadata
            if metadata is None or metadata.name is None or metadata.uid is None:
                raise RuntimeError("Kubernetes pod metadata is incomplete before unit rotation.")
            unit = (metadata.annotations or {}).get("unit.juju.is/id")
            if unit not in unit_names or unit in pods_by_unit:
                raise RuntimeError(f"Unable to uniquely map Kubernetes pod {metadata.name} to a Juju unit.")
            pods_by_unit[unit] = CharmPod(unit=unit, name=metadata.name, uid=metadata.uid)
        if set(pods_by_unit) != unit_names:
            raise RuntimeError(f"Unable to find a Kubernetes pod for every Juju unit in {application}.")
        return pods_by_unit

    def get_charm_pod_uids(self, application: str, namespace: str) -> set[str]:
        """Return UIDs for the application's currently observed pods."""
        return {
            pod.metadata.uid
            for pod in self.get_charm_pods(application, namespace)
            if pod.metadata is not None and pod.metadata.uid is not None
        }

    def list_model_pvcs(self, model: str) -> list[K8sClient.V1PersistentVolumeClaim]:
        """
        Lists every PersistentVolumeClaim in the model's namespace.

        Juju creates a namespace per model, so listing PVCs in that namespace captures
        all storage claimed by the applications deployed in the model.  Raw API objects
        are returned (as with ``get_charm_pods``); mapping them to snapshots is the
        responsibility of the resource-tracking layer.

        Args:
            model: Model whose PVCs should be listed (used as the namespace name)

        Raises:
            ApiException: If there is an error communicating with the Kubernetes API.
                The exception is propagated unlogged so best-effort callers (e.g. the
                resource-tracking collector, which tolerates missing namespaces) can
                decide how and at what level to record it.

        Returns:
            List of V1PersistentVolumeClaim objects, one per PVC in the namespace
        """
        pvcs = self.backend.core_v1_api.list_namespaced_persistent_volume_claim(model)
        self.logger.debug(f"Found {len(pvcs.items)} PVC(s) in namespace {model}")
        return list(pvcs.items)

    def wait(
        self,
        check: Callable[[], T | None],
        timeout_message: str,
        timeout: timedelta | None = None,
        delay: timedelta | None = None,
    ) -> T:
        """
        Generic polling loop that repeatedly calls a check function until it returns a non-None result.

        Args:
            check: A callable that returns a non-None value on success or None to keep polling
            timeout_message: Message for the TimeoutError if polling exceeds the timeout
            timeout: Maximum time to wait
            delay: Delay between checks

        Returns:
            The non-None result from the check function

        Raises:
            TimeoutError: If check does not succeed within timeout
        """
        timeout = timeout or self.default_timeout
        delay = delay or self.default_delay
        start_time = datetime.now()

        while True:
            if datetime.now() > start_time + timeout:
                self.logger.error(timeout_message)
                raise TimeoutError(timeout_message)

            result = check()
            if result is not None:
                return result

            sleep(delay.total_seconds())

    def wait_for_new_pod(
        self,
        application_name: str,
        namespace: str,
        existing_uids: Collection[str],
        timeout: timedelta | None = None,
        delay: timedelta | None = None,
    ) -> K8sClient.V1Pod:
        """
        Wait for a genuinely new pod of `application_name` to appear, and return it (in whatever
        status it currently has). Pair with `wait_for_pod_status` to also wait for that pod to
        reach a target status.

        Re-discovers pods via the same `app.kubernetes.io/name` label lookup as `get_charm_pods`,
        rather than re-reading a single fixed pod name. A StatefulSet-managed pod keeps a stable
        name across recreation (e.g. `app-0`), but a Deployment-managed pod is recreated by its
        ReplicaSet under an entirely new name (e.g. `app-<replicaset-hash>-<pod-hash>`), so waiting
        on the old name would hang forever for Deployment-backed workloads.

        A pod is considered "new" only if its UID is absent from `existing_uids`. Passing just the
        deleted pod's UID is not sufficient when the application has multiple replicas: an
        untouched sibling pod would trivially have a different UID and be returned immediately,
        even though no replacement for the deleted pod had actually appeared yet. Callers should
        pass the UIDs of *all* pods observed for this application before the deletion.

        Args:
            application_name: Name of the application whose pod was deleted
            namespace: Namespace where the pod is located
            existing_uids: UIDs of all pods for this application observed before the deletion
            timeout: Maximum time to wait
            delay: Delay between checks

        Returns:
            The new pod object

        Raises:
            TimeoutError: If no new pod appears within timeout
        """
        self.logger.info(
            f"Waiting for a new pod of application '{application_name}' in namespace '{namespace}' "
            f"to appear (existing UIDs: {sorted(existing_uids)})"
        )

        def check() -> K8sClient.V1Pod | None:
            try:
                pods = self.get_charm_pods(application_name, model=namespace)
            except ApiException as e:
                if e.status == 404:
                    return None
                raise

            for pod in pods:
                if pod.metadata.uid not in existing_uids:
                    self.logger.info(f"New pod {pod.metadata.name} in namespace {namespace} has UID {pod.metadata.uid}")
                    return pod
            return None

        return self.wait(
            check=check,
            timeout_message=(
                f"No new pod of application '{application_name}' in namespace '{namespace}' appeared within timeout"
            ),
            timeout=timeout,
            delay=delay,
        )

    def wait_for_pod_status(
        self,
        pod_name: str,
        namespace: str,
        target_status: PodStatus = PodStatus.RUNNING,
        timeout: timedelta | None = None,
        delay: timedelta | None = None,
    ) -> K8sClient.V1Pod:
        """
        Wait for the named pod to reach `target_status`, and return it.

        Reads the pod directly by name rather than re-listing by label, since by this point the
        caller (e.g. after `wait_for_new_pod`) already knows exactly which pod it cares about.

        Args:
            pod_name: Name of the pod to poll
            namespace: Namespace where the pod is located
            target_status: Desired pod status (default: RUNNING)
            timeout: Maximum time to wait
            delay: Delay between checks

        Returns:
            The pod object once it reaches the target status

        Raises:
            TimeoutError: If the pod does not reach the target status within timeout
        """

        def check() -> K8sClient.V1Pod | None:
            try:
                pod = self.backend.core_v1_api.read_namespaced_pod(pod_name, namespace)
            except ApiException as e:
                if e.status == 404:
                    return None
                raise
            if PodStatus(pod.status.phase) == target_status:
                self.logger.info(f"Pod {pod_name} in namespace {namespace} reached status {target_status.value}")
                return pod

            self.logger.debug(
                f"Pod {pod_name} in namespace {namespace} has status {pod.status.phase}, "
                f"waiting for {target_status.value}"
            )
            return None

        return self.wait(
            check=check,
            timeout_message=(
                f"Pod '{pod_name}' in namespace '{namespace}' did not reach {target_status.value} status "
                "within timeout"
            ),
            timeout=timeout,
            delay=delay,
        )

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
        """Delete this Pod instance and return the name of its Running replacement.

        ``existing_uids`` contains all application Pod UIDs observed before deletion.
        Deletion and replacement polling share one timeout budget.
        """
        deadline = monotonic() + timeout.total_seconds()
        old_uids = set(existing_uids) | {uid}

        def remaining() -> float:
            seconds = deadline - monotonic()
            if seconds <= 0:
                raise TimeoutError(f"Pod {namespace}/{pod_name} was not replaced within {timeout}.")
            return seconds

        def request_timeout() -> tuple[float, float]:
            # Share the remaining budget between connection and response reads.
            seconds = min(30, remaining()) / 2
            return seconds, seconds

        self.backend.core_v1_api.delete_namespaced_pod(
            name=pod_name,
            namespace=namespace,
            body=K8sClient.V1DeleteOptions(preconditions=K8sClient.V1Preconditions(uid=uid)),
            _request_timeout=request_timeout(),
        )
        self.logger.info(f"Waiting for replacement of Pod {namespace}/{pod_name} ({uid}).")

        while True:
            try:
                pods = self.backend.core_v1_api.list_namespaced_pod(
                    namespace,
                    label_selector=f"app.kubernetes.io/name={application}",
                    _request_timeout=request_timeout(),
                )
            except ApiException as error:
                if error.status != 404:
                    raise
            else:
                remaining()
                replacements = [
                    pod
                    for pod in pods.items
                    if (pod.metadata.annotations or {}).get("unit.juju.is/id") == unit
                    and pod.metadata.uid
                    and pod.metadata.uid not in old_uids
                    and pod.metadata.deletion_timestamp is None
                ]
                if (
                    len(replacements) == 1
                    and isinstance(replacements[0].metadata.name, str)
                    and replacements[0].status is not None
                    and replacements[0].status.phase == PodStatus.RUNNING.value
                ):
                    return replacements[0].metadata.name
            sleep(min(self.default_delay.total_seconds(), remaining()))

    def wait_for_pod_ready(
        self,
        pod_name: str,
        namespace: str,
        timeout: timedelta | None = None,
        delay: timedelta | None = None,
    ) -> K8sClient.V1Pod:
        """Wait for the named pod to be Running with its Kubernetes Ready condition true.

        Args:
            pod_name: Name of the pod to poll
            namespace: Namespace where the pod is located
            timeout: Maximum time to wait
            delay: Delay between checks

        Returns:
            The pod once it is ready

        Raises:
            TimeoutError: If the pod does not become ready within the timeout
            ApiException: If reading the pod fails for a reason other than it not existing yet
        """

        def check() -> K8sClient.V1Pod | None:
            try:
                pod = self.backend.core_v1_api.read_namespaced_pod(pod_name, namespace)
            except ApiException as e:
                if e.status == 404:
                    return None
                raise
            if pod.metadata is not None and pod.metadata.deletion_timestamp is not None:
                return None
            if pod.status is None or pod.status.phase != PodStatus.RUNNING.value:
                return None
            if any(
                condition.type == "Ready" and condition.status == "True" for condition in pod.status.conditions or []
            ):
                self.logger.info(f"Pod {pod_name} in namespace {namespace} is ready")
                return pod
            return None

        return self.wait(
            check=check,
            timeout_message=f"Pod '{pod_name}' in namespace '{namespace}' did not become ready within timeout",
            timeout=timeout,
            delay=delay,
        )

    def wait_for_charm_pods_ready(
        self,
        application_name: str,
        namespace: str,
        expected_count: int,
        timeout: timedelta | None = None,
        delay: timedelta | None = None,
    ) -> list[K8sClient.V1Pod]:
        """Wait until the application has the expected number of Running, Ready pods."""

        def check() -> list[K8sClient.V1Pod] | None:
            pods = self.get_charm_pods(application_name, model=namespace)
            return pods if len(pods) == expected_count and self._are_pods_running_and_ready(pods) else None

        return self.wait(
            check=check,
            timeout_message=(
                f"Application '{application_name}' in namespace '{namespace}' did not reach {expected_count} "
                "Running, Ready pods within timeout"
            ),
            timeout=timeout,
            delay=delay,
        )

    def wait_for_charm_pods_replaced(
        self,
        application_name: str,
        namespace: str,
        expected_count: int,
        previous_uids: Collection[str],
        timeout: timedelta | None = None,
        delay: timedelta | None = None,
    ) -> list[K8sClient.V1Pod]:
        """Wait until the ready application pods no longer include any previous pod UIDs."""

        def check() -> list[K8sClient.V1Pod] | None:
            pods = self.get_charm_pods(application_name, model=namespace)
            if len(pods) != expected_count or not self._are_pods_running_and_ready(pods):
                return None
            pod_uids = [pod.metadata.uid for pod in pods if pod.metadata is not None and pod.metadata.uid is not None]
            if len(pod_uids) != expected_count or set(pod_uids) & set(previous_uids):
                return None
            return pods

        return self.wait(
            check=check,
            timeout_message=(
                f"Application '{application_name}' in namespace '{namespace}' did not reach {expected_count} "
                "ready replacement pods within timeout"
            ),
            timeout=timeout,
            delay=delay,
        )

    @staticmethod
    def _are_pods_running_and_ready(pods: list[K8sClient.V1Pod]) -> bool:
        for pod in pods:
            if pod.metadata is not None and pod.metadata.deletion_timestamp is not None:
                return False
            if pod.status is None or pod.status.phase != PodStatus.RUNNING.value:
                return False
            if not any(
                condition.type == "Ready" and condition.status == "True" for condition in pod.status.conditions or []
            ):
                return False
        return True

    def delete_pod(
        self,
        namespace: str,
        pod_name: str,
        *,
        uid: str | None = None,
    ) -> None:
        """
        Deletes the specified pod.

        Args:
            namespace: Namespace where the pod is located
            pod_name: Name of the pod to delete
            uid: If provided, delete only the Pod instance with this UID.

        Raises:
            ApiException: If there is an error communicating with the Kubernetes API
        """
        try:
            if uid is None:
                self.backend.core_v1_api.delete_namespaced_pod(name=pod_name, namespace=namespace)
            else:
                self.backend.core_v1_api.delete_namespaced_pod(
                    name=pod_name,
                    namespace=namespace,
                    body=K8sClient.V1DeleteOptions(preconditions=K8sClient.V1Preconditions(uid=uid)),
                )
            self.logger.info(f"Pod {pod_name} in namespace {namespace} has been deleted.")
        except ApiException as e:
            self.logger.error(f"Failed to delete pod {pod_name} in namespace {namespace}: {e}")
            raise

    def restart_statefulset(self, namespace: str, statefulset_name: str) -> None:
        """
        Triggers a rollout restart of a StatefulSet by patching its pod template annotation.

        Equivalent to `kubectl rollout restart statefulset/<name>`. The restart is
        performed by setting the `kubectl.kubernetes.io/restartedAt` annotation on the
        pod template, which causes the controller to re-create all pods in the set.

        Args:
            namespace: Namespace where the StatefulSet is located.
            statefulset_name: Name of the StatefulSet to restart.

        Raises:
            ApiException: If the Kubernetes API call to patch the StatefulSet fails.
        """
        # Define the update timestamp
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # This updates the pod template's metadata annotations
        body = {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": now}}}}}
        self.logger.info(f"Rollout restart initiated for Statefulset: '{statefulset_name}' in namespace '{namespace}'")
        try:
            self.patch_statefulset_template(namespace, statefulset_name, body)
        except ApiException as e:
            self.logger.error(
                f"Failed to start rollout restart for Statefulset: '{statefulset_name}' in namespace '{namespace}': {e}"
            )
            raise

    def patch_statefulset_template(
        self, namespace: str, statefulset_name: str, body: dict[str, Any] | list[dict[str, Any]]
    ) -> None:
        """Patch a Pod template without invoking explicit restart hooks."""
        self.backend.apps_v1_api.patch_namespaced_stateful_set(
            name=statefulset_name, namespace=namespace, body=body, _request_timeout=30
        )

    def wait_for_statefulset_restart(self, namespace: str, statefulset_name: str, timeout_seconds: int = 300) -> None:
        """
        Blocks until a StatefulSet's rollout restart completes or the timeout is reached.

        Watches the StatefulSet for events and considers the restart complete when all
        replicas have been updated to the latest pod template and are in the Ready state.
        The expected generation is read once at call time; events whose
        `observed_generation` is below that threshold are skipped.

        A watch is a single long-lived HTTP connection, so unlike discrete requests it gets no
        automatic retry: a transient reset would otherwise abort the wait immediately. If the
        stream is reset before the rollout finishes, a new watch is opened with whatever time
        remains of `timeout_seconds`; a stream that ends on its own (internal timeout, no
        matching event) is still treated as a real timeout.

        `timeout_seconds` is only a hint the server is expected to honor by closing the
        connection; it is not enforced by the client. If the connection instead stalls (no
        data, no error, e.g. because of a silently dropped proxy or an unresponsive API
        server) the watch would otherwise block indefinitely. To bound this, the underlying
        HTTP request is also given its own read timeout (`timeout_seconds` plus a buffer), so
        a stalled stream is treated the same as a reset connection: reconnected if time
        remains, or surfaced as `TimeoutError` if not.

        Args:
            namespace: Namespace where the StatefulSet is located.
            statefulset_name: Name of the StatefulSet to watch.
            timeout_seconds: Maximum number of seconds to wait for the rollout to finish.
                Defaults to 300.

        Raises:
            ApiException: If the initial StatefulSet read or the watch stream fails.
            TimeoutError: If the rollout does not complete within `timeout_seconds`.
        """
        try:
            sts = self.backend.apps_v1_api.read_namespaced_stateful_set(name=statefulset_name, namespace=namespace)
            target_generation = sts.metadata.generation
        except ApiException as e:
            self.logger.error(f"Error fetching statefulset '{statefulset_name}' in namespace '{namespace}': {e}.")
            raise

        self.logger.info(f"Waiting for StatefulSet '{statefulset_name}' to reach generation '{target_generation}'.")

        deadline = datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)
        while True:
            remaining_seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
            server_timeout_seconds = max(0, math.ceil(remaining_seconds))
            watcher = self.watch_factory()
            try:
                for event in watcher.stream(
                    self.backend.apps_v1_api.list_namespaced_stateful_set,
                    namespace=namespace,
                    field_selector=f"metadata.name={statefulset_name}",
                    timeout_seconds=server_timeout_seconds,
                    _request_timeout=(
                        self._WATCH_CONNECT_TIMEOUT_SECONDS,
                        server_timeout_seconds + self._WATCH_READ_TIMEOUT_BUFFER_SECONDS,
                    ),
                ):
                    sts = event["object"]
                    status = sts.status

                    if status.observed_generation < target_generation:
                        self.logger.info("Waiting: K8s Controller hasn't processed the update yet.")
                        continue

                    # If we use RollingUpdate, check if all replicas are updated
                    # updated_replicas refers to pods running the latest pod template
                    updated = status.updated_replicas or 0
                    ready = status.ready_replicas or 0
                    replicas = sts.spec.replicas
                    total = int(replicas) if replicas is not None else 1

                    if updated < total:
                        self.logger.debug(f"Updating: {updated}/{total} pods are on the new version.")
                        continue

                    # Check if they are actually Ready (passing probes)
                    if ready < total:
                        self.logger.debug(f"Waiting: {ready}/{total} pods are Ready.")
                        continue

                    self.logger.info(f"Successfully rolled out generation '{target_generation}'.")
                    return
            except (ProtocolError, ReadTimeoutError) as exc:
                remaining_seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
                if remaining_seconds <= 0:
                    break
                self.logger.warning(
                    f"Watch stream for StatefulSet '{statefulset_name}' in namespace '{namespace}' was "
                    f"interrupted ({exc}); reconnecting with {math.ceil(remaining_seconds)}s remaining to "
                    "resume waiting."
                )
                continue
            finally:
                watcher.stop()

            # The stream ended on its own (its internal timeout elapsed) without the rollout
            # completing: that is a genuine timeout, not a reconnectable disconnect.
            break

        self.logger.error(
            f"Waiting for rollout restart on StatefulSet '{statefulset_name}' in namespace '{namespace}' timed out."
        )
        raise TimeoutError(
            f"Waiting for rollout restart on StatefulSet '{statefulset_name}' in namespace '{namespace}' timed out."
        )

    def ensure_namespace(self, name: str) -> None:
        """Create the namespace if it does not exist."""
        try:
            self.backend.core_v1_api.create_namespace(body={"metadata": {"name": name}}, _request_timeout=30)
        except ApiException as e:
            if e.status != 409:
                raise

    def namespace_uid(self, name: str) -> str | None:
        """Read namespace identity without a Juju controller connection."""
        try:
            namespace = self.backend.core_v1_api.read_namespace(name=name, _request_timeout=30)
        except ApiException as error:
            if error.status == 404:
                return None
            raise
        return str(namespace.metadata.uid)

    def delete_namespace(self, name: str, *, uid: str | None = None) -> None:
        """Delete the namespace, ignoring one that is already gone."""
        try:
            options = (
                {}
                if uid is None
                else {"body": K8sClient.V1DeleteOptions(preconditions=K8sClient.V1Preconditions(uid=uid))}
            )
            self.backend.core_v1_api.delete_namespace(name=name, _request_timeout=30, **options)
        except ApiException as e:
            if e.status != 404:
                raise

    def read_config_map_data(self, namespace: str, name: str) -> dict[str, str] | None:
        """Return the data of a ConfigMap, or None if it does not exist."""
        try:
            config_map = self.backend.core_v1_api.read_namespaced_config_map(
                name=name, namespace=namespace, _request_timeout=30
            )
        except ApiException as e:
            if e.status == 404:
                return None
            raise
        return dict(config_map.data or {})

    def apply_config_map(self, namespace: str, body: dict[str, Any]) -> None:
        """Create the ConfigMap, patching it if it already exists."""
        name = body["metadata"]["name"]
        try:
            self.backend.core_v1_api.create_namespaced_config_map(namespace=namespace, body=body, _request_timeout=30)
        except ApiException as e:
            if e.status != 409:
                raise
            self.backend.core_v1_api.patch_namespaced_config_map(
                name=name, namespace=namespace, body=body, _request_timeout=30
            )

    def apply_daemon_set(self, namespace: str, body: dict[str, Any]) -> None:
        """Create the DaemonSet, patching it if it already exists."""
        name = body["metadata"]["name"]
        try:
            self.backend.apps_v1_api.create_namespaced_daemon_set(namespace=namespace, body=body, _request_timeout=30)
        except ApiException as e:
            if e.status != 409:
                raise
            self.backend.apps_v1_api.patch_namespaced_daemon_set(
                name=name, namespace=namespace, body=body, _request_timeout=30
            )

    def restart_daemon_set(self, namespace: str, name: str) -> None:
        """Roll the DaemonSet's pods, like `kubectl rollout restart daemonset/<name>`."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": now}}}}}
        self.backend.apps_v1_api.patch_namespaced_daemon_set(
            name=name, namespace=namespace, body=body, _request_timeout=30
        )
