# Charm test reporter

Upload JUnit results from unit, integration or other CI tests to Test Observer
without depending on CIT or Juju. The public `ReportContext` model implements the
[ReportContext v1 contract](../docs/reference/report-context.rst).
See the [reporting guide](../docs/how-to/report-charm-tests.rst) for usage,
recovery and important Test Observer limitations.

Follow the [contribution guide](../CONTRIBUTING.md#setup-groups) for checkout setup.
Run `mise run setup -- --group development` after dependency changes and
`mise run test:charm-test-reporter` for unit tests.
