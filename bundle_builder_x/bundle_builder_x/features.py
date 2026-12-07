# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.


def valued_feature(key: str, value: str) -> str:
    """Format a feature with a value."""
    return f"{key}={value}"


def feature_value(features: frozenset[str], key: str) -> str:
    """Return the single non-empty value for a feature key."""
    prefix = f"{key}="
    values = [feature.removeprefix(prefix) for feature in features if feature.startswith(prefix)]
    if len(values) != 1 or not values[0]:
        raise ValueError(f"features must contain exactly one non-empty {key}= value")
    return values[0]
