# Report Charm Tests with `charm-test-reporter`

**Status**: Proposed.

## Context

SQA, charm maintainers running Charm QA, and maintainers running other tests need to report JUnit
to Test Observer (TO). The existing GitHub Actions parse JUnit and embed GitHub and Swift-specific
links. They are not reusable outside GitHub Actions.

TO accepts JUnit through `POST /v1/test-executions/{id}/junit`. Reporting identity, lifecycle and
links still need a client. External reports must not affect official results or artefact approval
([ADR 0003](https://github.com/canonical/charm-integration-testing/pull/1490)).

## Decision

Provide a standalone `charm-test-reporter` Python package and CLI. It accepts a
[`ReportContext`](https://github.com/canonical/charm-integration-testing/pull/1482), JUnit and
caller-provided links; it does not depend on the suite, planner or pytest. The context is a
versioned reporting contract, not a suite spec. Credentials, TO configuration, links and a
recovery execution ID are separate inputs. Callers must not place secrets or private connection
configuration in context metadata.

`ReportContext` contains the charm and published revision, channel, architecture, test plan,
optional version and origin, optional Juju and base descriptors, environment tokens and generic
metadata. The linked reference owns validation and TO v1 rendering. SQA omits `origin` and uses
only the legacy topology environment token, preserving existing names. Other applications supply
an `origin`, rendered as `source:<origin>`. The reporter identifies the authenticated application
through `GET /v1/applications/me` and enforces these client-side rules.

The source prefix groups histories; it is not an authorization boundary or a verified identity.
External rollout remains blocked until TO protects official executions and approval decisions from
unauthorized writes and excludes external reports from SQA approval requirements. Reserved
`charm_qa:*` metadata is not authenticated by this client; server-side enforcement remains open.

### CIT integration

A CIT-owned integration module translates suite inputs and resolved information into
`ReportContext`. The suite owns separate unresolved `spec.yaml` and resolved `plan.yaml` contracts;
the provisioner emits runtime `environment.yaml`. Reporting does not require the suite to emit
reporter-specific objects, and storing the full spec in TO metadata is deferred.

For managed reruns, recover the original spec and caller-recorded implementation provenance when
available. A temporary CIT-owned legacy decoder may reconstruct known scheduler defaults from TO
columns and topology names, but must reject missing or ambiguous information rather than invent
intent. In particular, a same-charm integration does not always identify the target side
([canonical/test-scheduler#188](https://github.com/canonical/test-scheduler/issues/188)). The
reporting projection is not a lossless inverse of the suite spec.

The scheduler can invoke the integration through its verified pinned CIT checkout; other callers
can use pinned distributions. Pinned implementation and dependency artifact identities are
caller-owned provenance outside `plan.yaml`. Executing a recorded bundle authoritatively also
requires [#1418](https://github.com/canonical/charm-integration-testing/issues/1418).

### Lifecycle

The reporter submits the supplied JUnit unchanged; TO maps testsuite properties to additive
execution metadata and accepts zero-testcase files. Callers supply CI and log links independently
of the CI provider or log host. TO derives the final result when an execution is completed.

TO may reuse an execution globally by `ci_link`. The reporter verifies available context before
uploading or resuming, but this is not an atomic authorization or identity check: start-test may
already have mutated state, and identical projected contexts do not necessarily identify the
same attempt. Callers must use distinct attempt and matrix-leg links. A complete identity and
canonical serialization for safe automatic reuse remain open.

Creates without `ci_link` are non-idempotent. Do not blindly retry an uncertain create; reconcile
the execution first. The client does not automatically retry writes. Link deduplication by
read-before-write is not atomic. Until TO provides stronger guarantees, recovery and concurrent
writers require explicit coordination.

Managed workers submit evidence and
[ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469) owns fenced,
single-writer finalization and reruns. Reporting outages must not retain already-clean capacity.
Direct maintainer CI may report without Temporal when it is the sole writer.

## Migration and consequences

- Verify metadata parity before replacing the current workflow: the old action also reads testcase
  properties, while TO's JUnit endpoint reads testsuite properties.
- Keep generic reporting independent of CIT; arbitrary unit-test JUnit needs no CIT spec or
  `charm_qa:*` properties. TO v1 still requires a published integer revision.
- Preserve existing official environment names and scheduler rerun filtering; external `source:`
  executions must not be admitted as official reruns.
- Verify live TO schemas, permissions, identity and recovery behavior before relying on the
  reporter in production. Safe matrix-leg reuse and uncertain-create reconciliation remain open.
- Unpublished charm identity is deferred to
  [SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398).
