# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path

import yaml

ENVIRONMENTS_FILE = Path(__file__).parents[3] / "static" / "environments.yaml"
CMR_SLOT_SHARING_VALUES = {"required", "forbidden", "allowed"}


def test_static_environments_have_valid_feature_and_cmr_metadata() -> None:
    environments = yaml.safe_load(ENVIRONMENTS_FILE.read_text(encoding="utf-8"))["environments"]
    groups: dict[str, list[tuple[str, str]]] = {}

    for name, environment in environments.items():
        features = environment["features"]
        assert isinstance(features, list), name
        assert all(isinstance(feature, str) and feature for feature in features), name
        assert len(features) == len(set(features)), name
        assert sum(feature.startswith("arch=") for feature in features) <= 1, name
        if "arch" in environment:
            assert [feature for feature in features if feature.startswith("arch=")] == [
                f"arch={environment['arch']}"
            ], name

        group = environment["cmr-group"]
        assert isinstance(group, str) and group, name

        sharing = environment["cmr-slot-sharing"]
        assert sharing in CMR_SLOT_SHARING_VALUES, name
        if name.startswith(("ps6-", "ps7-")):
            expected_group = "ps6-stg" if name.startswith("ps6-sqa-stg_") else name.split("-", maxsplit=1)[0]
            assert group == expected_group, name
            assert sharing == "forbidden", name
        groups.setdefault(group, []).append((name, sharing))

    for group, members in groups.items():
        required_members = [name for name, sharing in members if sharing == "required"]
        assert not required_members or len(members) == 1, (group, required_members)
