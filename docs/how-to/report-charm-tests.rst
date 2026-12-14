Report charm tests
==================

Install the standalone reporter from a checkout. It has no Juju or test-suite
dependencies:

.. code-block:: shell

   python -m pip install ./charm_test_reporter

Set ``TEST_OBSERVER_API`` to the Test Observer API URL and
``TEST_OBSERVER_TOKEN`` to an application token. For example:

.. code-block:: shell

   charm-test-reporter report \
     --charm postgresql-k8s --revision 495 --channel 16/edge \
     --arch amd64 --test-plan unit --test-source my-ci \
     --env python=3.12 --junit junit.xml \
     --metadata 'suite=unit' --link "CI=$CI_JOB_URL" \
     --link "Logs=$LOG_URL"

The command prints the execution ID on success. A ``CI`` link populates
``ci_link``; all other labels create relevant links. Link URLs must be HTTP(S).
Repeat ``--metadata KEY=VALUE`` for multiple values. JUnit is uploaded as raw
XML; Test Observer extracts tests and suite properties. Warnings and truncation
counts returned by Test Observer are printed to standard error; a successful
upload is completed even if it has warnings.

``--juju``, ``--base`` (such as ``ubuntu@24.04``), and ``--topology`` are
optional. Topology is an opaque legacy token, for example
``cmr/kubernetes/lxd``. The name is composed from source, Juju, base, topology
and sorted ``--env`` keys. The ``solutions-qa`` application uses no source
prefix; other applications must provide ``--test-source`` and receive a
``source:<value>`` prefix. Tokens cannot contain spaces or colons, and
``source``, ``juju`` and the base OS are reserved environment keys.

The Python API accepts the same caller-owned context and metadata:

.. code-block:: python

   from charm_test_reporter import ExecutionContext, Link, Reporter

   reporter = Reporter.connect(api_url, token)
   result = reporter.report(
       ExecutionContext(
           charm="postgresql-k8s", revision=495, channel="16/edge",
           architecture="amd64", test_plan="unit", test_source="my-ci",
           metadata={"suite": ["unit", "smoke"]},
       ),
       junit_xml_bytes,
       links=(Link("CI", ci_url), Link("Logs", logs_url)),
   )

The result contains ``execution_id``, ``warnings`` and ``truncated``. Metadata
is passed unchanged to Test Observer, which merges values and removes duplicates.

Recovery and isolation
----------------------

The reporter looks up the authenticated application and refuses to proceed if
it is unavailable. The application needs TO's ``view_test`` and
``change_test`` permissions. The source prefix is a client-side grouping guard, not a
security boundary: Test Observer currently does not restrict a token's writes
to its own source. Token distribution and server-side authorisation remain
necessary. External environments may still appear in artefact-level views.

With a CI link, start-test creates an execution or reuses the execution with
that link, globally, regardless of artefact. Before writing results, the
reporter verifies the returned execution's artefact, build, environment and
test plan via TO's execution and paginated contextual search APIs. CI links
are compared exactly as stored by TO. A mismatch fails closed. Use a distinct
CI URL for every matrix leg and artefact:
different runs with the same link and identical visible context cannot be
distinguished. TO's shared artefact stage does not identify an execution's
risk and is not checked. Distinct risk attempts with otherwise identical
identity cannot be distinguished without separate trusted metadata or TO
server support.

Verification is not atomic with start-test or later writes. Start-test can
create artefact, build, environment and review records and delete a matching
rerun request even when it reuses an unrelated execution that is later
rejected. Concurrent changes can also shift search pages, causing verification
to fail closed. Only server-side atomic identity validation can close these
races.

Errors after creation include the execution ID. Inspect the execution first:
metadata, JUnit, links or even the final status might already have been
written. To resume, rerun the report with the same context and XML and
``--execution-id ID``; the Python API accepts ``execution_id=ID``. Existing
matching links are skipped, metadata is merged, and TO updates or creates JUnit
results by test case. Review warnings and TO's state before resuming; resubmitting
different XML can replace results. Concurrent writers can still duplicate
links or change state between verification and writes; differently formatted
equivalent URLs may also defeat link matching.

If start fails before returning an ID, creation may have succeeded. With a CI
link, inspect TO and reuse that link only after checking its execution. Without
a CI link every start creates a new execution, and there is no unique server
key for finding one; do not blindly retry.
