# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import os
import subprocess
from pathlib import Path

import pytest

TASK = Path(__file__).resolve().parents[3] / "mise-tasks" / "resolve-charm-revision"


def _release(track: str, risk: str, base: str, arch: str, revision: int) -> dict[str, object]:
    return {
        "channel": {
            "track": track,
            "risk": risk,
            "base": {"name": "ubuntu", "channel": base, "architecture": arch},
        },
        "revision": {"revision": revision},
    }


@pytest.mark.parametrize(
    ("releases", "expected_revision", "expected_error"),
    [
        (
            [
                _release("14", "stable", "22.04", "amd64", 960),
                _release("14", "stable", "22.04", "arm64", 959),
                _release("14", "edge", "22.04", "amd64", 980),
                _release("14", "stable", "24.04", "amd64", 961),
            ],
            "960",
            "",
        ),
        ([_release("14", "stable", "22.04", "arm64", 959)], "", "found 0"),
        (
            [_release("14", "stable", "22.04", "amd64", 960), _release("14", "stable", "22.04", "amd64", 961)],
            "",
            "found 2",
        ),
    ],
)
def test_resolve_charm_revision(
    tmp_path: Path, releases: list[dict[str, object]], expected_revision: str, expected_error: str
) -> None:
    # GIVEN a Charmhub response with multiple release variants
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nprintf "%s" "$CHARMHUB_RESPONSE"\n')
    curl.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CHARMHUB_RESPONSE": json.dumps({"channel-map": releases}),
    }

    # WHEN resolving the requested channel, base and architecture
    result = subprocess.run(
        [str(TASK), "postgresql-k8s", "14", "stable", "22.04", "amd64", ""],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    # THEN only an unambiguous match succeeds
    assert result.stdout.strip() == expected_revision
    assert (result.returncode == 0) == bool(expected_revision)
    assert expected_error in result.stderr


@pytest.mark.parametrize(("revision", "succeeds"), [("495", True), ("invalid", False), ("0", False)])
def test_explicit_revision(revision: str, succeeds: bool) -> None:
    # GIVEN an explicit revision, WHEN resolving it, THEN it is validated and preserved
    result = subprocess.run(
        [str(TASK), "postgresql-k8s", "14", "stable", "22.04", "amd64", revision],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == succeeds
    if succeeds:
        assert result.stdout.strip() == revision
