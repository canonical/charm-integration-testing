# Charm test reporter

`charm_test_reporter.ReportContext` is the public Pydantic model for the
[ReportContext v1 contract](../docs/reference/report-context.rst).
It provides strict validation, safe YAML loading and deterministic environment names.

Follow the [contribution guide](../CONTRIBUTING.md#setup-groups) for checkout setup.
Run `mise run setup -- --group development` after dependency changes and
`mise run test:charm-test-reporter` for schema tests.
