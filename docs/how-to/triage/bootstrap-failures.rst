Investigate controller bootstrap failures
=========================================

A controller bootstrap failure happens before charm deployment. Investigate the
bootstrap error and the environment first; it does not demonstrate a defect in
the charm under test.

Identify the execution
----------------------

From Test Observer and the linked CI run, record the execution ID, bootstrap
start and failure times (including timezone), controller name, target or
neighbor environment, and Juju version. Read the first bootstrap error in the
runner log separately from later diagnostic collection or cleanup errors.

Use Grafana MCP when available
----------------------------------------

If Grafana MCP is configured for the environment, use it to query the retained
logs even when the controller API is unavailable or the controller has already
been removed. This depends on logs having reached the logging service before
the failure and still being within its retention period.

The repository's ``development-sandbox/mcp.json.sample`` contains a PS7 Grafana
MCP configuration example. Use the Grafana instance and credentials appropriate
to the failed execution's environment; the PS7 example is not a source for
every environment.

1. Discover the available Loki data sources and select the one covering the
   affected environment.
2. Query a bounded time window around bootstrap, allowing some time before the
   first error. Discover the available labels rather than assuming that the
   Test Observer execution ID is indexed.
3. Narrow the search using the controller name and the environment's available
   labels. For Kubernetes, the controller namespace is
   ``controller-<controller-name>``; look for its logs if namespace labels are
   available. Check surrounding entries, not only lines containing ``error``.
4. Record the data source, time range, query and relevant log excerpts with the
   execution. Distinguish the initial failure from retries and cleanup errors.

For example, ask the agent connected to Grafana MCP:

.. code-block:: text

   Investigate controller <controller-name> in <environment> between
   <start UTC> and <end UTC>. Discover the relevant Loki data source and
   labels, then find bootstrap-related logs. Report the queries used,
   the earliest relevant error and surrounding context. Keep observations
   separate from possible causes. Do not modify resources.

If no logs are found, check the data source, timezone, labels and retention.
Bootstrap may fail before log forwarding is initialised. Missing remote logs
are not evidence that bootstrap created no resources; retain the CI bootstrap
output and state which evidence is unavailable.

Interpret cleanup separately
----------------------------

CIT registers controller cleanup after bootstrap succeeds. A bootstrap failure
can therefore leave resources outside the registered cleanup. Check the CI
output for Juju's own bootstrap cleanup outcome.

Local registration does not prove the controller API is reachable. Diagnostic
collection and Juju cleanup can still fail, and absence from the local registry
does not prove the underlying infrastructure is gone. Record any cleanup
failure separately and arrange environment-specific investigation of leftover
resources. CIT does not directly delete Kubernetes namespaces as a fallback
for failed bootstrap.
