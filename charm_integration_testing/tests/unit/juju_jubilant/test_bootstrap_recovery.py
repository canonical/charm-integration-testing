# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from juju_jubilant.backend import JubilantBackend
from juju_jubilant.bootstrap import collect_bootstrap_logs
from kubernetes import client as k8s
from kubernetes.client import ApiException
from kubernetes_client import KubernetesClient
from resource_registry import ResourceTeardownWarning


def recovery_backend(tmp_path: Path, failure: Exception | None = None) -> tuple[JubilantBackend, MagicMock, MagicMock]:
    registry = MagicMock()
    kubernetes = registry.client_for_cloud.return_value
    client = MagicMock()
    backend = JubilantBackend(client, registry, bootstrap_log_dir=tmp_path)

    def command(*args: str, **kwargs: object) -> str:
        if args[0] == "clouds":
            return '{"cloud": {"type": "k8s"}}'
        if args[0] == "controllers":
            return '{"controllers": {}}'
        if args[0] == "bootstrap" and failure is not None:
            raise failure
        return ""

    client.model.return_value.cli.side_effect = command
    kubernetes.namespace_uid.return_value = None
    return backend, kubernetes, client.model.return_value


@pytest.mark.parametrize("registered", [True, False])
def test_failed_bootstrap_collects_before_deletion_and_preserves_error(tmp_path: Path, registered: bool) -> None:
    backend, kubernetes, cli = recovery_backend(tmp_path)
    failure = subprocess.TimeoutExpired("juju bootstrap", 8, stderr=b"bootstrap interrupted")
    events = []
    kubernetes.namespace_uid.side_effect = [None, "owned-uid", None]
    kubernetes.delete_namespace.side_effect = lambda *args, **kwargs: events.append("delete")

    def command(*args: str, **kwargs: object) -> str:
        if args[0] == "clouds":
            return '{"cloud": {"type": "k8s"}}'
        if args[0] == "controllers":
            return json.dumps({"controllers": {"test": {}} if registered and events else {}})
        if args[0] == "bootstrap":
            assert "--keep-broken" in args
            assert "--no-switch" in args
            raise failure
        assert args == ("unregister", "test", "--no-prompt")
        events.append("unregister")
        return ""

    cli.cli.side_effect = command
    with patch("juju_jubilant.backend.collect_bootstrap_logs", side_effect=lambda *args: events.append("logs")):
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            backend.bootstrap_controller("cloud", "test", {}, {})
    assert caught.value is failure
    assert events == (["logs", "delete", "unregister"] if registered else ["logs", "delete"])
    kubernetes.delete_namespace.assert_called_once_with("controller-test", uid="owned-uid")


def test_existing_namespace_is_not_claimed(tmp_path: Path) -> None:
    backend, kubernetes, cli = recovery_backend(tmp_path)
    kubernetes.namespace_uid.return_value = "preexisting"
    with pytest.raises(ValueError, match="already exists"):
        backend.bootstrap_controller("cloud", "test", {}, {})
    assert not any(call.args[0] == "bootstrap" for call in cli.cli.call_args_list)
    kubernetes.delete_namespace.assert_not_called()


def test_cleanup_conflict_preserves_bootstrap_error_and_registration(tmp_path: Path) -> None:
    failure = RuntimeError("bootstrap failed")
    backend, kubernetes, cli = recovery_backend(tmp_path, failure)
    kubernetes.namespace_uid.side_effect = [None, "old-uid"]
    kubernetes.delete_namespace.side_effect = ApiException(status=409, reason="UID changed")
    with patch("juju_jubilant.backend.collect_bootstrap_logs"):
        with pytest.warns(ResourceTeardownWarning, match="Bootstrap cleanup failed"):
            with pytest.raises(RuntimeError) as caught:
                backend.bootstrap_controller("cloud", "test", {}, {})
    assert caught.value is failure
    assert not any(call.args[0] == "unregister" for call in cli.cli.call_args_list)
    with pytest.raises(RuntimeError, match="inspect its cleanup warning"):
        backend.kill_controller("test")
    assert not any(call.args[0] == "kill-controller" for call in cli.cli.call_args_list)


def test_log_failure_does_not_prevent_cleanup(tmp_path: Path) -> None:
    backend, kubernetes, _ = recovery_backend(tmp_path, RuntimeError("original"))
    kubernetes.namespace_uid.side_effect = [None, "owned", None]
    with patch("juju_jubilant.backend.collect_bootstrap_logs", side_effect=OSError("disk full")):
        with pytest.warns(ResourceTeardownWarning, match="log collection failed"):
            with pytest.raises(RuntimeError, match="original"):
                backend.bootstrap_controller("cloud", "test", {}, {})
    kubernetes.delete_namespace.assert_called_once_with("controller-test", uid="owned")


def test_archive_contains_failure_logs_without_pod_spec(tmp_path: Path) -> None:
    backend = MagicMock()
    api = backend.core_v1_api
    pod = k8s.V1Pod(
        metadata=k8s.V1ObjectMeta(name="controller-0", uid="pod-uid"),
        spec=k8s.V1PodSpec(
            containers=[k8s.V1Container(name="api-server", env=[k8s.V1EnvVar(name="PRIVATE", value="not-for-export")])]
        ),
        status=k8s.V1PodStatus(phase="Running"),
    )
    api.list_namespaced_pod.return_value.items = [pod]
    api.list_namespaced_persistent_volume_claim.return_value.items = []
    api.list_namespaced_event.return_value.items = []
    api.read_namespaced_pod_log.return_value = "controller starting\n"
    archive_path = tmp_path / "bootstrap.tar.gz"
    collect_bootstrap_logs(
        KubernetesClient(backend),
        "controller-test",
        archive_path,
        subprocess.TimeoutExpired("bootstrap", 8, stderr=b"timed out"),
    )
    with tarfile.open(archive_path) as archive:
        contents = {name: archive.extractfile(name).read().decode() for name in archive.getnames()}
    assert contents["controller-0-api-server.log"] == "controller starting\n"
    assert contents["bootstrap-stderr.txt"] == "timed out"
    assert "not-for-export" not in "".join(contents.values())
    assert json.loads(contents["pods.json"])[0]["status"]["phase"] == "Running"


def test_namespace_deletion_uses_uid_precondition() -> None:
    backend = MagicMock()
    KubernetesClient(backend).delete_namespace("owned", uid="original-uid")
    kwargs = backend.core_v1_api.delete_namespace.call_args.kwargs
    assert kwargs["body"].preconditions.uid == "original-uid"


def test_successful_bootstrap_leaves_controller_for_normal_teardown(tmp_path: Path) -> None:
    backend, kubernetes, cli = recovery_backend(tmp_path)
    backend.bootstrap_controller("cloud", "test", {}, {})
    kubernetes.delete_namespace.assert_not_called()
    assert not list(tmp_path.iterdir())
    assert not any(call.args[0] == "unregister" for call in cli.cli.call_args_list)
    assert any(call.args[0] == "bootstrap" and "--keep-broken" in call.args for call in cli.cli.call_args_list)


def test_namespace_absence_and_lookup_errors_are_distinguished() -> None:
    backend = MagicMock()
    client = KubernetesClient(backend)
    backend.core_v1_api.read_namespace.side_effect = ApiException(status=404)
    assert client.namespace_uid("missing") is None
    backend.core_v1_api.read_namespace.side_effect = ApiException(status=403)
    with pytest.raises(ApiException):
        client.namespace_uid("forbidden")


def test_unavailable_diagnostics_are_recorded_in_archive(tmp_path: Path) -> None:
    backend = MagicMock()
    api = backend.core_v1_api
    api.list_namespaced_pod.side_effect = ApiException(status=403, reason="forbidden")
    api.list_namespaced_persistent_volume_claim.return_value.items = []
    api.list_namespaced_event.return_value.items = []
    archive_path = tmp_path / "failure.tar.gz"
    collect_bootstrap_logs(KubernetesClient(backend), "controller-test", archive_path, RuntimeError("bootstrap"))
    with tarfile.open(archive_path) as archive:
        errors = archive.extractfile("collection-errors.txt").read().decode()
        assert "pods:" in errors and "forbidden" in errors
        assert archive.extractfile("bootstrap-error.txt").read() == b"bootstrap"
