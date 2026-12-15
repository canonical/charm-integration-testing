# Charm test reporter

`charm_test_reporter.ReportContext` is the public Pydantic model for the
[ReportContext v1 contract](../docs/reference/report-context.rst).
This layer contains only validation, safe YAML loading and deterministic
projections, not a reporter, client or CLI.

Standalone consumers can install this package with `pip install ./charm_test_reporter`
from a checkout. Repository contributors should use
`mise run setup -- --group development` after dependency changes, then
`mise run test:charm-test-reporter`.
