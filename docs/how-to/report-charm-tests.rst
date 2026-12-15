Report charm tests
==================

Use the reporter to upload a JUnit file to Test Observer (TO), including unit
tests from a charm maintainer's CI. TO owns the mapping from JUnit to test
results and suite properties; the reporter sends the XML unchanged.

Prepare the checkout with ``mise run setup -- --group runtime``, set
``TEST_OBSERVER_API`` to the TO API URL and ``TEST_OBSERVER_TOKEN`` to an
application token with ``view_test`` and ``change_test`` permissions.
Create a YAML context as described in :doc:`../reference/report-context`, then:

.. code-block:: shell

   mise run charm-test-reporter -- report \
     --context context.yaml --junit junit.xml \
     --link "CI=$CI_JOB_URL" --link "Logs=$LOG_URL"

The command prints the execution ID. Upload warnings and truncation counts
are written to standard error. ``CI`` is the special TO CI link label; all
links must be HTTP(S).

Python callers can use the same context and separate JUnit bytes:

.. code-block:: python

   from charm_test_reporter import Link, ReportContext, Reporter

   context = ReportContext.from_yaml(context_yaml)
   with Reporter.connect(api_url, token) as reporter:
       result = reporter.report(context, junit_bytes, links=(Link("CI", ci_url),))
   print(result.execution_id, result.warnings, result.truncated)

``report`` starts or resumes, uploads and finalizes in one operation. The
package also exports ``TestObserverClient`` for historical revision lookups.
Clients support configurable GET retries; writes, including connection errors,
are never automatically retried. Redirects are rejected.
HTTP failures include bounded, sanitized JSON diagnostics where safe; encoded
or otherwise unsafe details may be withheld.

Recovering and grouping
-----------------------

Use a distinct CI URL for every matrix leg, artefact and risk. TO can reuse
executions by CI link globally. After starting, the reporter checks the visible
execution context before result writes, but start-test can already mutate
rerun requests. Verification and subsequent writes are not atomic, and
attempts with the same link and visible context, including risk, cannot always
be distinguished.

If reporting fails, inspect TO before retrying: any request may have completed
despite an error. When an execution ID is available in the error, pass the
same context, XML and links with ``--execution-id ID`` (or the Python
``execution_id`` argument). The reporter verifies context again, skips matching
existing links, uploads and finalizes. TO merges metadata and updates results;
changed XML may replace results, and concurrent writes can duplicate links.
Without a CI link, start-test creates an execution without a unique recovery
key, so a retry may create another one. Neither path guarantees exactly-once
delivery.

The authenticated ``solutions-qa`` application must omit ``origin``; other
applications must provide it. Origin is grouping, not authorization or complete
isolation. Shared artefact views and external reviews can affect official
approval. Test case names are global and can collide
(``canonical/test_observer#1014``).
