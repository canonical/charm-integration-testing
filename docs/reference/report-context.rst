Report context v1 (proposal)
============================

.. warning::

   Proposed contract for ``SQT-1506``, not an available feature. This page does not
   imply that the reporter, its Python model, or ``--context`` is implemented.

Boundary and ownership
----------------------

The reporter accepts a separate, versioned ``ReportContext`` describing how to
group a report in Test Observer (TO). The proposed CLI accepts YAML through
``--context report-context.yaml`` and JUnit separately through ``--junit junit.xml``.
The same contract must be available as a public Pydantic ``BaseModel`` named
``charm_test_reporter.ReportContext`` for Python callers, with identical validation
and serialization semantics. Validation errors identify the field path and
must stop reporting before TO mutations. Dumping the model to a plain mapping
and loading it again must preserve the rendered TO fields and metadata.
No CIT or Juju dependency is needed to validate it.

CIT owns ``RunSpec`` and any conversion from run intent to reporting context.
``ReportContext`` is neither a ``RunSpec`` nor a replacement for it: it does
not resolve charms, plan deployments, infer integrations, or reconstruct a
``RunSpec``.
``metadata`` is caller-owned, not a required CIT spec encoding.
Credentials and API configuration, JUnit content, links (including the CI link),
and a recovery execution ID are separate reporter inputs, not context fields.

This revises the direction in `Architecture proposal #1458`_ and requires adapting
`reporter proposal #1467`_. In particular, use ``origin``, not ``test_source``;
put ``topology`` inside ``environment``, not at the top level; and use a
versioned YAML/Pydantic contract rather than the draft ``ExecutionContext``
dataclass and individual context flags. Do not inherit the earlier proposal's fixed
``source:external`` value, inferred CIT test plans, role policy, or publication
instructions as part of this contract. Distribution and lifecycle behavior
remain separate decisions.

Document shape
--------------

.. code-block:: yaml

   schema_version: 1
   charm: postgresql-k8s
   revision: 495
   channel: 16/edge
   architecture: amd64
   test_plan: unit
   # Optional fields:
   version: '495'  # TO artefact version; defaults to revision as a string
   origin: my-ci  # External provenance/grouping; SQA omits
   juju: 3/stable
   base: ubuntu@24.04
   environment:
     topology: cmr/kubernetes/lxd
     python: '3.12'
   metadata:
     suite: [unit, smoke]

The wire document is one ``UTF-8`` YAML mapping with string keys. Reject duplicate
keys at every level, multiple documents, custom YAML tags, unknown top-level
fields, and incorrectly typed values before reporting. Do not silently coerce,
trim, lowercase, or discard input. Reject ``RunSpec`` input rather than guessing
its meaning. The Python API applies the same rules to native values.

``schema_version`` is required and must be the integer ``1``. Reject missing
or unsupported versions, including ``"1"``, ``1.0`` and ``true``. This is the
wire-contract version, not the reporter package version or artefact ``version``.
Readers must explicitly support a schema version. Changes to accepted fields,
types, defaults, or rendering require a new version; do not silently reinterpret
v1 documents when a package is upgraded. Later implementations may support
multiple versions with explicit conversion, but v1 defines no conversion now.

Fields and validation
---------------------

In the table, ``key`` means an ASCII string matching
``[A-Za-z0-9][A-Za-z0-9._-]*``; ``token`` additionally permits ``/`` after the
first character: ``[A-Za-z0-9][A-Za-z0-9._/-]*``. Match the entire string.
Neither permits whitespace, colons, control characters, or escaping.
Quoting YAML does not make otherwise invalid token characters valid.

Unless stated otherwise, strings have 1 to 200 characters. Lengths count Unicode
code points; ASCII rendering makes the environment's byte length identical.

.. list-table::
   :header-rows: 1
   :widths: 18 23 59

   * - Field
     - Type / presence
     - Rule
   * - ``schema_version``
     - ``int``, required
     - Exactly ``1``; Boolean values are not integers for this contract.
   * - ``charm``
     - ``str``, required
     - ``key``; Charmhub charm name, for example ``postgresql-k8s``.
   * - ``revision``
     - ``int``, required
     - Zero or a positive Charmhub revision; reject Boolean values, floats and strings.
       No synthetic revision for an unpublished commit is defined.
   * - ``channel``
     - ``str``, required
     - Exactly ``<track>/<risk>[/<branch>]``. Track and branch are ``key``
       strings, each at most 200 characters. Risk is ``stable``, ``candidate``,
       ``beta`` or ``edge``. No empty segments or implicit ``latest`` track.
   * - ``architecture``
     - ``str``, required
     - ``key``, at most 100 characters; for example ``amd64`` or ``arm64``.
       Not a closed architecture enumeration.
   * - ``test_plan``
     - ``str``, required
     - Opaque TO plan name, for example ``unit`` or an existing
       ``integration/<provider>:<endpoint>/<interface>/<requirer>:<endpoint>``.
       Preserve verbatim; do not infer it from metadata or reserve it to CIT.
   * - ``version``
     - ``str | None``, optional
     - Omitted or null means ``str(revision)``. Otherwise a nonempty TO
       artefact version string, excluding the literal ``"null"``.
   * - ``origin``
     - ``str | None``, optional
     - ``token`` identifying external provenance/grouping, for example
       ``my-ci``. Omitted or null emits no source token. SQA must omit it.
   * - ``juju``
     - ``str | None``, optional
     - Channel with the same grammar as ``channel``; omitted or null emits
       no Juju token. No channel resolution is performed.
   * - ``base``
     - ``str | None``, optional
     - Exactly ``<os>@<series>`` with two ``key`` components, for example
       ``ubuntu@24.04``. OS must not be ``source``, ``juju`` or ``topology``.
       Omitted or null emits no base token.
   * - ``environment``
     - ``dict[str, str]``, optional
     - Defaults to ``{}``; keys are ``key`` strings, values are ``token``
       strings. ``topology`` is special only for rendering. Reserve ``source``
       and ``juju``, plus the OS key when ``base`` is supplied, to prevent
       conflicting tokens.
   * - ``metadata``
     - ``dict[str, list[str]]``, optional
     - Defaults to ``{}``. Arbitrary caller-owned categories and values,
       each 1 to 200 characters; not restricted to the token grammar.
       Spaces, colons and Unicode are allowed. No reporter-owned namespace
       or interpretation as ``RunSpec`` is implied.

For ``test_plan`` and explicit ``version``, allow printable text (including
internal spaces and punctuation), but reject control characters and leading or
trailing whitespace. Map fields must be mappings, not null. Environment values
must be strings, not nested mappings or lists; null and empty strings are
invalid, not omission. ``environment: {}`` is valid.
``metadata: {}`` and empty metadata lists are valid and add no values; null
lists, scalar values and empty strings in lists are invalid. Metadata is data,
not part of the rendered environment.

Use quoted YAML for strings that a loader might interpret as numbers, Boolean values,
nulls or dates: ``version: '495'``, ``python: '3.12'`` and
``metadata: {revision: ['495']}``. In particular ``version: 495`` is invalid;
only the omitted/null default converts the integer revision to text. Values
with delimiters permitted in metadata use ordinary YAML quoting, not a
reporter-specific escaping scheme.

TO projection and deterministic rendering
-----------------------------------------

Project ``family="charm"``, ``name=charm``, ``revision=revision``,
``version`` (the explicit string or the revision-string default),
``arch=architecture``, and ``test_plan=test_plan``. Split ``channel`` into ``track``,
``execution_stage`` (risk), and ``branch`` (``""`` when absent).
Architecture is also the TO environment architecture, not a name suffix.
``schema_version`` is a reader selector, not a TO field.
Send metadata as TO ``execution_metadata`` without renaming its keys or values;
TO merges values and removes duplicates, so list ordering and multiplicity are not
durable identity. Context metadata and JUnit suite properties may accumulate
under the same categories; callers must coordinate their meaning.

Build an ordered list of environment tokens:

1. If ``origin`` is set, append ``source:<origin>``.
2. If ``juju`` is set, append ``juju:<juju>``.
3. If ``base`` is set, append ``<os>:<series>``.
4. If ``environment.topology`` is present, append its value **bare**.
   This is an explicit legacy CIT compatibility exception to ``key:value``
   rendering, not a general rule for other environment keys. Preserve the
   caller's topology string; do not map or rewrite it.
5. Append remaining environment entries as ``<key>:<value>``, sorted by
   case-sensitive ASCII key order, excluding ``topology``.

Join tokens with exactly one ASCII space, with no leading or trailing space.
No tokens renders ``""``, not ``"default"``. Never add a schema, suite,
architecture, CI provider or other implicit suffix. Reject a rendered environment
longer than 200 characters before any TO mutation; never truncate or hash it.
Reject overlong bounded fields too. These are proposed reporter limits aligned
with TO storage, not permission to silently rewrite input.

Reproducible examples (each change below is relative to the YAML above):

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Input
     - Exact TO environment name
   * - Full example
     - ``source:my-ci juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd python:3.12``
   * - Omit ``origin``; keep only ``topology`` in ``environment``
     - ``juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd``
   * - Omit ``origin``; use ``environment: {topology: k8s-to-lxd}``
     - ``juju:3/stable ubuntu:24.04 k8s-to-lxd``
   * - Omit ``juju`` and ``base``; use
       ``environment: {z: last, python: '3.12', a: first}``
     - ``source:my-ci a:first python:3.12 z:last``
   * - Omit ``origin``, ``juju`` and ``base``; use ``environment: {}``
     - ``""`` (the empty string)

SQA compatibility and evidence
------------------------------

SQA callers must omit ``origin`` and pass only the historical topology entry in
``environment``, not new diagnostics such as ``python``. Put such diagnostics
in metadata instead. The full example is external reporting, not the SQA
migration payload. Corresponding legacy SQA inputs must produce byte-identical
TO environment names, artefact version, architecture and test plan, preserving
history, reviews, attachment matching and rerun parsing. Do not replace an
existing ``k8s-to-lxd`` with ``cmr/kubernetes/lxd`` just because both describe a
similar arrangement.

Evidence checked for this proposal:

* `Scheduler environment formatting and parsing`_ at commit
  ``f9024f17578a71da4d57e23fdff90e5412a034b1`` use exactly
  ``"{juju} {base} {topology_name}"``. Its `serialization tests`_ include
  ``juju:3/stable ubuntu:22.04 kubernetes``,
  ``juju:3/stable ubuntu:22.04 lxd`` and
  ``juju:3/stable ubuntu:22.04 k8s-to-lxd``. All are reproduced by omitting
  origin and using that Juju channel, base and unmodified topology in v1.
* The scheduler `charm projection`_ uses ``version=str(revision)`` and passes
  the architecture, risk, environment and `integration plan formatting`_ output
  separately. The existing `CIT create-test-execution action`_ at this proposal's
  base commit ``9cd841fc954ed0eeda8524947ea552ae6ce51b0d`` likewise sends revision
  as both a string version and an integer revision.
* The TO `start-test model`_ at commit
  ``37cad4535f61625ceac14dee67f3522ef84f1e75`` requires a charm revision and
  rejects empty or literal ``"null"`` artefact versions. Its `metadata model`_
  accepts string categories mapping to lists of strings, bounded to 200
  characters per category/value. Its `storage models`_ bound environment names
  to 200 characters and architectures to 100.

These are source comparisons, not evidence of a deployed migration. The
implementation layer must add golden rendering cases for the names above
and compare real SQA input/output before migration, including existing topology
aliases. This proposal changes no workflow, scheduler, TO endpoint or data.

Risks and decisions still owned elsewhere
-----------------------------------------

``origin`` is an untrusted label, not authentication, authorisation, tenancy,
or security isolation. External callers should supply a stable origin; missing
origin is schema-valid and cannot prove a report is SQA. A client policy check
could prevent mistakes, but cannot stop direct API writes or guarantee
server-side isolation. Names can still appear in shared artefact views and
reviews.

Parent review must assign ownership of origin naming/collisions, external
origin requirements and authenticated SQA policy, token permissions, and TO
server/UI/review/rerun scoping (``SQT-1397``). This contract does not establish those
policies or promise that the client enforces them.

``ReportContext`` is not an attempt identifier. CI-link reuse, context verification,
partial writes, concurrency and recovery-by-ID remain reporter lifecycle work;
do not derive retry safety or write authorisation from matching context alone.
Unpublished/local charm identity and package publication are outside this v1
proposal; an arbitrary ``version`` does not remove the TO revision requirement.
Before implementation, parent review should confirm strict typing, null/empty
handling, token restrictions and the empty environment result as v1 decisions.

.. _Architecture proposal #1458: https://github.com/canonical/charm-integration-testing/pull/1458
.. _reporter proposal #1467: https://github.com/canonical/charm-integration-testing/pull/1467
.. _Scheduler environment formatting and parsing: https://github.com/canonical/test-scheduler/blob/f9024f17578a71da4d57e23fdff90e5412a034b1/test_scheduler/charm_qa/environment.py
.. _serialization tests: https://github.com/canonical/test-scheduler/blob/f9024f17578a71da4d57e23fdff90e5412a034b1/tests/unit/test_scheduler/charm_qa/test_environment.py
.. _charm projection: https://github.com/canonical/test-scheduler/blob/f9024f17578a71da4d57e23fdff90e5412a034b1/test_scheduler/charm_qa/charm_test.py
.. _integration plan formatting: https://github.com/canonical/test-scheduler/blob/f9024f17578a71da4d57e23fdff90e5412a034b1/test_scheduler/charm_qa/integration.py
.. _CIT create-test-execution action: https://github.com/canonical/charm-integration-testing/blob/9cd841fc954ed0eeda8524947ea552ae6ce51b0d/.github/actions/test-observer/create-test-execution/action.yaml
.. _start-test model: https://github.com/canonical/test_observer/blob/37cad4535f61625ceac14dee67f3522ef84f1e75/backend/test_observer/controllers/test_executions/models.py
.. _metadata model: https://github.com/canonical/test_observer/blob/37cad4535f61625ceac14dee67f3522ef84f1e75/backend/test_observer/controllers/execution_metadata/models.py
.. _storage models: https://github.com/canonical/test_observer/blob/37cad4535f61625ceac14dee67f3522ef84f1e75/backend/test_observer/data_access/models.py
