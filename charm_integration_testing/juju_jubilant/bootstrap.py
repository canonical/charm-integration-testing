# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Diagnostics for an incomplete Kubernetes bootstrap, without a Juju API."""

import json
import tarfile
import tempfile
from pathlib import Path

from kubernetes_client import KubernetesClient
from resource_registry import sanitize_path_segment


def collect_bootstrap_logs(kubernetes: KubernetesClient, namespace: str, output: Path, error: Exception) -> None:
    """Save command output, Pod status/logs, PVC status and events before deletion.

    This is a limited bootstrap diagnostic archive, not a full Juju crashdump.
    Missing/unstarted containers are recorded rather than stopping collection.
    Secret objects, ConfigMaps and Pod specs are deliberately not exported.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    api = kubernetes.backend.core_v1_api
    errors: list[str] = []
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        (directory / "bootstrap-error.txt").write_text(str(error))
        for name in ("stdout", "stderr"):
            value = getattr(error, name, None)
            if isinstance(value, bytes):
                value = value.decode(errors="replace")
            if value:
                (directory / f"bootstrap-{name}.txt").write_text(str(value))
        for kind, read in (
            ("pods", api.list_namespaced_pod),
            ("pvcs", api.list_namespaced_persistent_volume_claim),
            ("events", api.list_namespaced_event),
        ):
            try:
                items = read(namespace=namespace, _request_timeout=30).items
                records = []
                for item in items:
                    records.append(
                        item.to_dict()
                        if kind == "events"
                        else {
                            "name": item.metadata.name,
                            "uid": item.metadata.uid,
                            "status": item.status.to_dict(),
                        }
                    )
                    if kind != "pods":
                        continue
                    for container in (item.spec.init_containers or []) + (item.spec.containers or []):
                        filename = sanitize_path_segment(f"{item.metadata.name}-{container.name}")
                        try:
                            log = api.read_namespaced_pod_log(
                                name=item.metadata.name,
                                namespace=namespace,
                                container=container.name,
                                timestamps=True,
                                limit_bytes=1_000_000,
                                _request_timeout=30,
                            )
                            (directory / f"{filename}.log").write_text(log)
                        except Exception as exc:
                            errors.append(f"{filename}: {exc}")
                (directory / f"{kind}.json").write_text(json.dumps(records, default=str, indent=2))
            except Exception as exc:
                errors.append(f"{kind}: {exc}")
        (directory / "collection-errors.txt").write_text("\n".join(errors))
        with tarfile.open(output, "w:gz") as archive:
            for path in directory.iterdir():
                archive.add(path, arcname=path.name)
