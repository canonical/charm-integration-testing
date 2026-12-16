# Report External Results to Test Observer

**Status**: Proposed.

## Context

Charm maintainers want to report Charm QA, functional and unit tests from their CI to the shared
Test Observer (TO), with regression history and shared issue attachment rules. External reports need
separate histories and must not enter official reruns or affect SQA artefact approval.

The existing JUnit conversion is in CIT's GitHub Actions, while scheduler-specific environment and
test-plan formatting is not reusable by other callers.

## Decision

Use TO's generic JUnit endpoint and a standalone charm reporter
([ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458)). Callers supply a
versioned reporting context, JUnit and any CI or log links. The reporter does not infer a provider
or log host. The CIT integration module translates suite concepts to the generic context; arbitrary
JUnit does not require the suite.

The reporter obtains the authenticated application from `GET /v1/applications/me`. For
`solutions-qa`, it omits `source:` from the legacy SQA environment even when `origin` is supplied.
Other applications provide an `origin`, rendered as `source:<origin>` before the remaining tokens.
Different origins can keep separate external histories. This is a caller-supplied grouping
convention, not verified provenance or server-enforced isolation.

Before external rollout, TO must protect official executions and approval decisions from
unauthorized writes and exclude external reports from SQA approval requirements. The mechanism
must not trust a caller-controlled environment prefix as proof of role. `charm_qa:*` metadata is
reserved by convention, but arbitrary JUnit can spoof it; server enforcement remains open.

### JUnit and context

TO maps JUnit test cases to results and testsuite properties to additive execution metadata.
Repeated property values are deduplicated and their order is not guaranteed. Default upload mode is
merge; a zero-testcase file adds no results but can contribute testsuite properties. TO ignores
testcase properties and `system-err`.

The context is a flat mapping of string keys to string values. The reporter rejects unknown keys
until TO supports saving arbitrary context. It owns legacy environment and test-plan formatting:
`suite: charm-qa` and integration fields render the existing integration plan; other suite names
are used directly. Decoding the integration plan does not recover the target side for every
self-integration. The reporter's context is not a suite spec. Storing the full spec in TO metadata is deferred.
Suite `spec.yaml` expresses unresolved intent, `plan.yaml` records resolved suite work, and
runtime `environment.yaml` carries connections separately. Callers record and verify pinned
implementation artifacts outside the plan. Neither secrets nor private connection configuration
belong in TO metadata or public artifacts.

For managed reruns, use the original spec and provenance when available. A temporary CIT-owned
legacy decoder may use existing TO columns and topology names for known scheduler defaults; it
must reject ambiguity instead of fabricating intent. Self-integration target orientation can be
unrecoverable ([canonical/test-scheduler#188](https://github.com/canonical/test-scheduler/issues/188)).

### Identity and lifecycle

Each CI attempt and matrix leg needs an appropriately distinct execution identity. TO currently
reuses an execution by `ci_link`, and the reporter can verify only the available projected context
after start-test. An identity and canonical serialization sufficient for safe automatic reuse are
not yet defined. An uncertain create without a `ci_link` must not be blindly retried; recovery
and reconciliation are prerequisites for safely dispatching after uncertain creation.

The scheduler must exclude external `source:` and non-integration reruns before admission,
including catch-up queries. Managed workers provide evidence;
[ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469) owns fenced
single-writer finalization and reruns. Reporting failure must not retain capacity after cleanup.
Maintainer CI may report directly when it is the sole writer.

## Migration

1. Use TO's JUnit endpoint. Before switching, verify metadata parity for every producer, including
   setup failures: the existing action also reads testcase properties, but the endpoint does not.
1. Introduce the reporter and CIT integration separately. Preserve official SQA environment names
   and validate the same results, metadata, links and failure behavior before replacing the
   existing reporting path.
1. Update scheduler integration using the verified pinned implementation and preserve external
   rerun filtering. Resolve safe identity and uncertain-create recovery before depending on them.
1. Enable external reporting only after the TO authorization and approval protections above exist.

## Out of scope

- Unpublished charm identity ([SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398)).
- TO's globally shared test-case names
  ([canonical/test_observer#1014](https://github.com/canonical/test_observer/issues/1014)).
- Native TO reporter provenance, CI auto-detection and maintainer failure explanation.

## Consequences

- The generic reporter works for arbitrary JUnit without a dependency on CIT.
- External origin separates grouping but cannot guarantee authorization or approval isolation.
- Without a saved spec, reruns cannot generally reproduce intent from reporting context alone.
