# Report External Results to Test Observer

**Status**: Proposed.

## Context

Charm maintainers want to report Charm QA, functional and unit tests from their CI to the shared
Test Observer (TO), with regression history and shared issue attachment rules. External reports need
separate histories and must not enter official reruns or affect SQA artefact approval.

## Decision

Prefix the environment name with `source:<origin>` for non-SQA reports. Different origins have
separate histories. Official SQA reports retain their existing environment names without `source:`,
even when an origin is supplied.

The prefix is a caller-supplied grouping convention, not verified provenance or an authorization
boundary. Before external rollout, TO must protect official executions and approval decisions from
unauthorized writes and exclude external reports from SQA approval requirements. It must not trust
the prefix as proof of role. Arbitrary JUnit can also spoof `charm_qa:*` metadata; server
enforcement remains open.

The scheduler must exclude external `source:` and non-integration reruns before admission,
including catch-up queries.

[ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458) defines the charm test
reporter, its use of TO's JUnit endpoint, and the reporting and recovery contracts.

## Consequences

- Official environment names and histories remain unchanged, while external origins are grouped
  separately in the same TO instance.
- Shared issue attachment rules can apply to both official and external results.
- The prefix alone does not provide authorization or approval isolation.
- Unpublished charm identity is deferred to
  [SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398).
