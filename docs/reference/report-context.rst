Report context v1
=================

``ReportContext`` describes reporting to Test Observer (TO), independently of
CIT-owned ``RunSpec``. The reporter accepts YAML via ``--context`` and
JUnit separately via ``--junit``, and exposes the same contract as the public
Pydantic model ``charm_test_reporter.ReportContext``.
Credentials, API configuration, links and recovery execution ID are separate
inputs. Metadata is arbitrary caller-owned data, not a CIT spec encoding.

Example
-------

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

Fields
------

.. csv-table::
   :header: "Field", "Type / presence", "Meaning / default"
   :widths: 20, 25, 55

   "``schema_version``", "``int``, required", "Exactly ``1``."
   "``charm``", "``str``, required", "Charmhub charm name."
   "``revision``", "``int``, required", "Charmhub revision, zero or positive."
   "``channel``", "``str``, required", "``<track>/<risk>[/<branch>]``."
   "``architecture``", "``str``, required", "Architecture, for example ``amd64``."
   "``test_plan``", "``str``, required", "TO plan name, passed verbatim."
   "``version``", "``str | None``, optional", "TO artefact version; omitted/null defaults to ``str(revision)``."
   "``origin``", "``str | None``, optional in schema", "External provenance; authenticated client policy requires it for non-SQA applications and forbids it for SQA."
   "``juju``", "``str | None``, optional", "Juju descriptor, for example ``3/stable``; no token when absent."
   "``base``", "``str | None``, optional", "``<os>@<series>``; no token when absent."
   "``environment``", "``dict[str, str]``, optional", "Defaults to ``{}``; ``topology`` has legacy rendering."
   "``metadata``", "``dict[str, list[str]]``, optional", "Defaults to ``{}``; sent as TO ``execution_metadata``."

Strings must have the stated types; quote numeric-looking YAML strings such as
``version: '495'`` and ``python: '3.12'``. Do not coerce numbers or Boolean values
into strings, or Boolean values into integers. Identity strings and environment
entries must be nonempty; explicit ``version`` cannot be ``"null"``.
Optional scalar nulls mean absence. Map fields cannot be null; empty maps and
empty metadata lists add nothing. Metadata categories and values are nonempty
strings of at most 200 characters; TO merges values and removes duplicates.

Environment values and origin use alphanumeric-first ASCII tokens containing
letters, digits, ``.``, ``_``, ``/`` or ``-``; environment keys omit ``/``.
The Juju descriptor and base series use the value alphabet; the base OS uses
the key alphabet and cannot be ``source`` or ``juju``.
Whitespace and colons cannot be escaped into these tokens. Reserve environment
keys ``source``, ``juju`` and the base OS when supplied, avoiding duplicate tokens.

Charm and architecture use the value alphabet; channel components use the key
alphabet.
Charm, effective version, test plan, channel track and branch are limited to
200 characters; architecture and channel risk are limited to 100. Version and
test plan are otherwise passed verbatim, not trimmed or split into tokens.

Python and YAML
---------------

For checkout setup and schema test commands, see the
`package README <https://github.com/canonical/charm-integration-testing/blob/main/charm_test_reporter/README.md>`_.

Construct ``ReportContext(...)`` or use ``ReportContext.model_validate(mapping)``
for strict Python validation.
``ReportContext.from_yaml(text)`` loads exactly one YAML document using the ``PyYAML``
safe loader and then validates it. Unknown fields, unsupported versions,
non-string or duplicate mapping keys (including conflicting merge keys), and
multiple documents are rejected. YAML syntax/constructor errors raise
``yaml.YAMLError``; schema errors raise ``pydantic.ValidationError``.

``PyYAML`` uses YAML 1.1 scalar resolution: quote string values such as ``on``,
``yes`` and numeric-looking strings. No custom scalar parser or coercion is
applied. Metadata strings spanning multiple lines are preserved within the
200-character limit; token values spanning multiple lines are rejected,
including the final newline of a block scalar. Omitted/null ``version`` remains
``None`` in the model;
``effective_version`` supplies the revision string without rewriting input, and
``environment_name`` renders the grouping described below.
``track``, ``execution_stage`` and ``branch`` expose channel components.

TO projection and environment rendering
---------------------------------------

Use ``family="charm"``, ``name=charm``, the revision and effective version,
``arch=architecture``, and ``test_plan`` unchanged. Split ``channel`` into
``track``, ``execution_stage`` (risk) and ``branch`` (empty when absent).
Architecture is a separate TO field, not an environment suffix.

Build the environment name in this exact order, omitting absent entries:

1. ``source:<origin>``
2. ``juju:<juju>``
3. ``<os>:<series>`` from ``base``
4. The **bare** ``environment.topology`` value, an explicit legacy CIT
   compatibility exception to ``key:value`` rendering.
5. Remaining environment entries as ``key:value``, sorted by ASCII key,
   excluding ``topology``.

Join with single ASCII spaces, without leading/trailing spaces; no tokens means
the empty string. Preserve topology values verbatim. Reject names longer than
200 characters rather than truncating them.

The full example renders exactly:

.. code-block:: text

   source:my-ci juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd python:3.12

For SQA, omit ``origin`` and all ``environment`` entries other than
``topology``; the name is exactly:

.. code-block:: text

   juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd

Compatibility, versioning and security
--------------------------------------

SQA must receive no new environment suffixes: preserve the existing
``juju:<juju> <os>:<series> <topology>`` bytes for corresponding inputs, including
legacy topology names such as ``k8s-to-lxd``. Put extra diagnostics in metadata.
``schema_version`` versions the wire contract, not the package or artefact.
Reject missing or unsupported versions; incompatible wire changes need a new
version, without silently reinterpreting existing v1 documents.

The client identifies SQA by the
authenticated application's name, ``solutions-qa``. SQA must omit ``origin``;
all other applications must provide it. For SQA, the client rejects
``environment`` entries other than ``topology``. Omitting ``source`` for SQA, like
rendering topology without its key, preserves the legacy environment name.
``source:<origin>`` is an interim grouping mechanism that should eventually be
replaced by Test Observer tracking the reporter explicitly. These client checks
do not provide authorisation or guarantee isolation: TO itself does not enforce
source isolation, and shared artefact views or reviews may still include
external reports.

The schema cannot identify the authenticated application; the client enforces
the conditional ``origin`` requirement, not a caller-supplied role flag.
