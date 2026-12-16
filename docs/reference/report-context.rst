Report context v1
=================

``ReportContext`` describes a charm test run independently of CIT. It is a
flat mapping of string keys to string values. JUnit, links, credentials, API
configuration and recovery execution ID are separate inputs.

.. code-block:: yaml

   schema_version: '1'
   charm: postgresql-k8s
   revision: '495'
   channel: 16/edge
   architecture: amd64
   suite: charm-qa
   version: '495'
   origin: my-ci
   juju: 3/stable
   base: ubuntu@24.04
   topology: cmr/kubernetes/lxd
   provider.charm: postgresql-k8s
   provider.endpoint: database
   requirer.charm: data-integrator
   requirer.endpoint: postgresql
   interface: postgresql_client

Fields
------

``schema_version``, ``charm``, ``revision``, ``channel``, ``architecture``
and ``suite`` are required. The schema version is ``'1'``; the revision is a
non-negative decimal string and the channel is ``track/risk[/branch]``.
Optional ``version`` defaults to the revision. ``base`` is ``os@series``;
``juju`` and ``topology`` are optional environment dimensions.

``origin`` is required for applications other than ``solutions-qa``. That
application may supply it, but it does not appear in the SQA environment.

For ``suite: charm-qa``, all five integration fields shown above are required.
Other suites must omit them. Unknown keys are rejected: Test Observer and the
reporter do not yet support saving arbitrary report context. YAML nulls,
numbers and other non-string values are rejected; quote numeric strings.

TO projection
-------------

For ``charm-qa``, the reporter renders the test plan as
``integration/<provider.charm>:<provider.endpoint>/<interface>/<requirer.charm>:<requirer.endpoint>``.
For other suites, the suite name is the TO test plan. The legacy integration
form can be decoded into its reporting fields, but does not identify which
side was the target for a same-charm integration.

The reporter renders the environment in order: ``source:<origin>`` for
non-SQA applications, optional ``juju:<juju>``, optional ``<os>:<series>``
from ``base``, then the bare ``topology``. SQA omits ``source:`` even when
``origin`` is supplied, preserving its existing environment names. No
``source:`` identifies the official SQA grouping; an external application
must use ``source:<origin>``.

The environment decoder requires a separately known base OS to interpret a
base token; otherwise it rejects that token as ambiguous. Omitted values,
including an SQA origin, cannot be recovered.

These are grouping conventions, not authorisation. TO must enforce protection
of official executions and approval decisions before external rollout. The
context is not yet stored as execution metadata: in particular, an SQA origin
is not recoverable from the rendered environment. Callers must not place
secrets or private connection configuration in context.
