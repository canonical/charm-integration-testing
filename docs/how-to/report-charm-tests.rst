Report charm tests
==================

Use the reporter to upload a JUnit file to Test Observer (TO). It does not need
Juju or the charm test suite.

Install and authenticate
------------------------

With ``uv`` installed, run this from a checkout to install the CLI:

.. code-block:: shell

   uv tool install ./charm_test_reporter

Set ``TEST_OBSERVER_API`` to the TO API URL and ``TEST_OBSERVER_TOKEN`` to an
application token with ``view_test`` and ``change_test`` permissions.

Upload a report
---------------

For example, report a charm's unit tests from CI:

.. code-block:: shell

   charm-test-reporter report \
     --charm postgresql-k8s --revision 495 --channel 16/edge \
     --arch amd64 --test-plan unit --test-source my-ci \
     --junit junit.xml --link "CI=$CI_JOB_URL"

The command prints the execution ID. TO receives the XML unchanged and
extracts test results and suite properties. Upload warnings and truncation
counts appear on standard error; a successful upload is still completed.

Useful options:

* Add ``--link "Logs=$LOG_URL"`` for another relevant link. ``CI`` is the
  special label for the CI link in TO. Links must be HTTP(S).
* Repeat ``--metadata KEY=VALUE`` to attach caller-owned metadata. TO merges
  values and removes duplicates.
* Add ``--juju 3/stable``, ``--base ubuntu@24.04``, a legacy
  ``--topology cmr/kubernetes/lxd`` token, or ``--env python=3.12`` to
  describe the environment. Environment keys are sorted; tokens cannot
  contain spaces or colons. ``source``, ``juju`` and the base OS are reserved
  environment keys.
* External applications must provide ``--test-source``. The ``solutions-qa``
  application must omit it to preserve the existing SQA environment name.

Use from Python
---------------

Add ``charm_test_reporter`` from the checkout to your project's dependencies
with ``uv add /path/to/checkout/charm_test_reporter``, then pass the same
context and XML bytes to the Python API:

.. code-block:: python

   from charm_test_reporter import ExecutionContext, Link, Reporter

   result = Reporter.connect(api_url, token).report(
       ExecutionContext(
           charm="postgresql-k8s", revision=495, channel="16/edge",
           architecture="amd64", test_plan="unit", test_source="my-ci",
           metadata={"suite": ["unit", "smoke"]},
       ),
       junit_xml_bytes,
       links=(Link("CI", ci_url),),
   )

``result`` contains the ``execution_id``, ``warnings`` and ``truncated`` count.
The metadata is sent unchanged.

Resume after an error
---------------------

1. Inspect the execution in TO. An error after creation includes its ID, but
   a failed request may already have written metadata, results, links or
   status.
2. To resume, run the same report with the same context and XML and add
   ``--execution-id ID``. In Python, pass ``execution_id=ID`` to ``report``.
3. Check TO and any warnings again. Existing matching links are skipped, and
   TO merges metadata and updates results by test case. Different XML can
   replace results; concurrent writes or differently formatted URLs can still
   produce duplicate links.

If start fails without returning an ID, it may still have created an execution.
Inspect TO before retrying. Without a CI link, each start creates a new
execution and there is no unique key for finding it; do not blindly retry.

Choose a unique CI link
-----------------------

Use a distinct CI URL for every matrix leg, artefact and risk. TO matches
``ci_link`` globally, so the reporter checks the returned execution's
artefact, build, environment and test plan before uploading. It compares CI
links exactly as stored by TO.

Two attempts with the same link and visible context cannot be distinguished.
In particular, the shared artefact stage in TO does not identify an execution's
risk. Distinguishing such attempts requires trusted metadata or TO support.

These checks are not atomic. Start-test can create records or delete a rerun
request before a mismatch is detected; concurrent changes can also cause
verification to fail or duplicate writes. Only server-side validation can
close these races.

External ``source:`` names are grouping guards, not security boundaries. TO
does not restrict a token to its own source, and external environments may
appear in artefact-level views. Protect tokens accordingly.
