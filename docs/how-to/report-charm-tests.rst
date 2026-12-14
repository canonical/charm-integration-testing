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
XML; Test Observer extracts tests and suite properties. A warning or truncation
from Test Observer is treated as a failed report, not a completed execution.

``--juju``, ``--base`` (such as ``ubuntu@24.04``), and ``--topology`` are
optional. Topology is an opaque legacy token, for example
``cmr/kubernetes/lxd``. The name is composed from source, Juju, base, topology
and sorted ``--env`` keys. The ``solutions-qa`` application uses no source
prefix; other applications must provide ``--test-source`` and receive a
``source:<value>`` prefix. Tokens cannot contain spaces or colons, and
``source``, ``juju`` and the base OS are reserved environment keys.

The Python API accepts the same caller-owned context and metadata:

.. code-block:: python

   from charm_test_reporter import Context, Link, Reporter

   reporter = Reporter.connect(api_url, token)
   execution_id = reporter.report(
       Context(
           charm="postgresql-k8s", revision=495, channel="16/edge",
           architecture="amd64", test_plan="unit", test_source="my-ci",
       ),
       junit_xml_bytes,
       metadata={"suite": ["unit", "smoke"]},
       links=(Link("CI", ci_url), Link("Logs", logs_url)),
   )

Recovery and isolation
----------------------

The reporter looks up the authenticated application and refuses to proceed if
it is unavailable. The source prefix is a client-side grouping guard, not a
security boundary: Test Observer currently does not restrict a token's writes
to its own source. Token distribution and server-side authorization remain
necessary. External environments may still appear in artefact-level views.

Each invocation creates a new execution without a CI link, then attaches the
requested CI link before uploading anything. Test Observer enforces global
uniqueness of that link; a collision fails instead of reusing another matrix
leg or artefact. The newly created execution may remain without a link. Use a
distinct CI URL per execution. Start-test can also create artefact, build,
environment and review records and delete a matching rerun request before a
later CI-link collision is detected. This does not make creation idempotent.

Errors after creation include the execution ID. Inspect that execution in Test
Observer before taking any recovery action: metadata, JUnit, links or even the
final status might already have been written when a request fails. Warnings
mean JUnit may have been partially accepted. Do not blindly retry links or
uploads. If start fails before an ID is returned, creation may nevertheless
have succeeded; inspect Test Observer before starting again. In particular,
without a CI link there is no unique server key for finding the execution.
