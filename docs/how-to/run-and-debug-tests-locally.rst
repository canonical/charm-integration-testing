.. _build:

Run and debug tests locally
===========================
Use the development sandbox to run and debug charm tests without installing the
test toolchain or substrates on your host. The project checkout is mounted into
the VM, so host-side edits are available inside it.

The examples below test one endpoint of a target charm against one endpoint of a
neighbor charm. Run all test commands inside the sandbox VM.

Reproduce a recorded execution
------------------------------

From Copilot CLI in this checkout, ask ``/reproduce-test EXECUTION_ID``. The shared
skill gathers execution evidence, establishes the baseline, compares the sandbox
with the original environment and uses the execution task below. Reload newly
added skills with ``/skills reload`` and check ``/skills get reproduce-test``.
See `Copilot CLI skills
<https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills>`_.
Other agents can follow ``.agents/skills/reproduce-test/SKILL.md`` directly.

For a fresh session, run ``copilot --name reproduction`` from this checkout,
without ``--continue`` or ``--resume``, then enter
``/reproduce-test EXECUTION_ID``. The agent asks which reproduction mode to use.
Copilot CLI discovers ``.agents/skills/`` directly; do not duplicate the skill
in another directory to refresh an older session's discovery.

Provide the execution ID, choose original saved-bundle replay or current-code
generation, and answer the agent's questions. The agent gathers the inputs,
prepares the preview and constructs the command; you do not need to assemble CLI
flags or send a follow-up prompt to advance each step.

The agent checks the actual model topology before preparing an environment.
For cross-model relations (CMR), preserve both bundles and the original
same-controller or separate-controller topology. Use unique local controller
and model names rather than attaching to the original CI resources.

Before execution, the agent separates **required prerequisites** from
**differences you may accept**. Missing artefacts, incompatible dependencies,
unavailable cloud access, insufficient capacity for known requests, unresolved
resource ownership and missing required
tools block execution. Version, topology, configuration and selection differences
may instead be acceptable for a viable comparison; the agent explains their
specific impact. Existing constraints, such as no version substitutions, remain
in force unless you explicitly change them.

Blocker classification must follow the selected runner's behavior and evidence,
not just the setup catalogue. A conservative disk-space estimate is not a fixed
minimum; actual requests, reported capacity and transient usage determine the
assessment. Missing diagnostic tooling may reduce evidence or produce a teardown
warning without preventing deployment. The agent explains that limitation and
its mitigation separately from genuine execution prerequisites.

The agent asks whether to proceed with the disclosed differences, prepare a
closer environment, or stop and save findings. Proceed is offered only when
prerequisites are resolved, not as a conditional choice while blockers remain.
Unsupported alternatives that retain the same blocker are not offered as
workarounds. For validation-only or pre-deployment-stop requests, the agent
reports findings and prerequisites without asking for execution or preparation
authorisation or a choice of another mode or topology. Missing measurements and
unavailable original hashes remain unverified, not demonstrated differences.
Preparation choices describe their feasibility and
scope; preparation-only approval does not authorise deployment or unspecified
changes to shared infrastructure. After preparation, the agent rechecks readiness
and resumes the decision step itself, requesting execution permission if it was
not already granted. It does not repeat questions about accepted differences.

The agent waits for your answer and records it with the execution ID, mode,
preview path/hash, accepted differences and authorised scope in the existing
investigation notes or run summary. Silence is not approval. Once execution is
authorised, only new material differences require another consent question;
new blockers suspend execution. The agent refreshes changed previews and reviews
them against your recorded decision, without asking you to manage flags.
It adds ``--accept-differences`` only when your answer covers all remaining
listed gaps. This flag records consent, not readiness, and cannot waive a
required prerequisite.

.. _saved-bundles:

Saved bundles
~~~~~~~~~~~~~

CI copies ``generated-target-bundle.yaml`` and
``generated-neighbor-bundle.yaml`` into the execution's logs, uploaded to the
``charm-qa`` Swift bucket under ``<test_observer_environment>/<execution_id>``;
the Test Observer MCP ``download_and_extract_juju_logs`` tool fetches them. If
they are unavailable, the CI job log prints both bundles after
``Bundle content:``
(``gh api repos/canonical/charm-integration-testing/actions/jobs/<job_id>/logs``).
That is logged text rather than the saved file, so record which source you
used.

Execution task reference
~~~~~~~~~~~~~~~~~~~~~~~~~

The following commands describe the existing task used by the skill; they are
also available to callers who prefer to operate the CLI directly.

``mise run reproduce-test`` validates inputs and prints a JSON preview by default.
Save it with ``--plan-output /absolute/preview.json``. After reviewing it, replace
that option with ``--execute --reviewed-plan /absolute/preview.json`` and
``--output-dir /absolute/new/run-directory`` before the suite arguments to invoke
the selected checkout's existing ``scripts/run-tests.sh``. The task supports
single-model and CMR runs through that runner; environment preparation is separate.
Choose ``original-saved-bundle`` for a retained bundle, or
``current-code-generation`` to generate a new bundle from the selected commit.

For a saved-bundle replay, obtain the original CIT commit and bundle checksum from
the execution evidence and prepare a clean checkout of that commit.
Keep run-specific bundles, configuration files, diagram outputs, previews and
logs in a separate working directory outside the selected checkout. Tracked
changes and Git-reported untracked files block collection and execution; do not
delete user files to satisfy this check. Ignored files, such as virtual
environments and caches, are not checked, so this is not full environment isolation.
For example:

.. code:: bash

   mise run reproduce-test -- \
     --mode original-saved-bundle \
     --execution-id "$EXECUTION_ID" \
     --checkout "$ORIGINAL_CHECKOUT" --commit "$ORIGINAL_COMMIT" \
     --bundle-sha256 "$ORIGINAL_BUNDLE_SHA256" \
     --plan-output "$REPLAY_PREVIEW" \
     --difference "Local Juju patch version differs from CI" \
     --missing "Original CPU load" \
     -- --current-state no_controller --target-bundle "$SAVED_BUNDLE" \
     --target-cloud local-k8s -k 'test_deploy and not old_revision'

Supply the remaining suite options from the original execution after ``--``.
For CMR, also supply ``--neighbor-cloud``, an absolute ``--neighbor-bundle``,
``--target-controller``, ``--target-model`` and ``--neighbor-model``. Preserve
``--same-controller`` when applicable; otherwise specify ``--neighbor-controller``.
Keep these names identical between bundle generation and deployment.
Replay requires both ``--bundle-sha256`` and ``--neighbor-bundle-sha256`` before
``--``. Generation omits both hashes and requires two distinct, unused output
paths. Both bundles are recorded and checked after execution.

Bootstrap metadata source directories for either controller are also recorded:
relative paths and file hashes are compared again before execution. These
directories must exist and contain only regular files and directories;
symbolic links and special files are rejected.
Bundle paths must not alias the same file, including through hard links.
The Mermaid output must also use a distinct, unused path so it cannot overwrite
either generated bundle or an existing diagram.

Saved CMR bundles may contain ``saas`` offer URLs naming the original CI models.
Preserve the originals and prepare separate working copies mapping those URLs
to your local controller/model names, including offers in both directions.
Pass the originals with ``--input-file`` and the working copies' hashes with the
bundle hash options. Record the exact mapping with ``--difference`` for review.
The helper does not rewrite or validate offer URLs: inspect them before running.
If unchanged bundle bytes are required, stop rather than silently remapping them.

Bundle paths must be absolute. For current-code generation, supply the selected
current commit, omit ``--bundle-sha256``, use ``--current-state no_bundle`` and
choose a bundle output path that does not yet exist. Select only the bundle
generation test, for example with ``-k test_build_bundle``. The selected checkout's
pytest interprets the options; the helper rejects any resulting schedule containing
other tests. If the selected test uses the ``bundle_mermaid_output`` fixture,
also supply ``--mermaid-output /absolute/bundle-diagram.mmd`` after ``--``.
This is the diagram output, separate from the bundle YAML. The helper rejects
a missing diagram path before execution; the supplied path is recorded in the
preview's parsed options and execution arguments. Historical tests that do not
use this fixture do not require the option.
Review and execute this generation step separately.
Inspect the resulting bundle, then prepare a new preview with the same current
commit and mode, the generated bundle's ``--bundle-sha256``,
``--current-state no_controller`` and the desired test selection. Deployment uses
that artefact without regeneration.

The plan records the selected checkout, commit, bundle hash, runner arguments and
reported differences or missing information. It also runs the selected checkout's
runner with an observer plugin that enforces collection-only mode after recording
the caller's parsed options. That checkout's pytest
parser and scheduler supply the parsed options, configuration settings and ordered test
list, including injected prerequisites. Python/pytest versions and collection
hook sources are recorded. No fixture or test body runs during preview.

The preview reports parser values separately from runtime unknowns and lists the
fixtures that have not run. A parsed ``null`` or ``default`` is not a resolved fixture
default. Generated names, live queries, deployment extensions, runtime skips and
recovery remain unresolved; the initial schedule is not a promise of the eventual
executed tests. Bundle completeness, dependency compatibility and environment
readiness still require review. Local commit/hash consistency does not establish
Test Observer provenance or equivalent environments.
The helper's ``not_verified`` list describes its own coverage; the agent must
reconcile it with independently recovered evidence.

Collection imports the selected checkout's code and plugins, so use a trusted
checkout with prepared dependencies. Preview suppresses JUnit/file logging and
disables the cache provider to avoid changing execution evidence; cache-dependent
selection is unsupported. Collection errors or unsupported options block execution.
There is no fallback to the current checkout's parser, scheduler or interpreter.
Historical checkouts may need Poetry rather than the current ``uv`` toolchain.

Resolve missing inputs and meaningful environment differences before execution.
Use a working copy of the retained bundle, prepare the selected checkout's
dependencies and configure the intended cloud credentials in the environment.
All suite arguments, including config/log paths, are interpreted from that checkout.
Use absolute paths and unique resource prefixes. The task inherits the prepared
environment; it does not install dependencies or substitute versions.

Files selected by target/neighbor model-config, controller-bootstrap-config and
controller-bootstrap-constraints options are hashed automatically, with relative
paths resolved from the selected checkout. Inline JSON remains inline.
Declare other external configuration and credential files with repeatable
``--input-file PATH`` arguments. Their contents are hashed rather than recorded.
Exported environment variables are also fingerprinted without retaining values;
any change requires another preview. This does not detect changes to undeclared
files, installed dependencies, or remote infrastructure. Move ``PYTEST_ADDOPTS``
and ``PYTEST_PLUGINS`` to explicit suite arguments before preparing the preview.
Do not supply ``--collect-only`` or ``--co`` through suite arguments or configuration settings.
The helper previews automatically and rejects these options so that collection
cannot be recorded as a completed execution.
When listed gaps or differences remain, obtain the user's consent and pass
``--accept-differences`` at execution only if that decision covers every remaining
entry. Keep the decision in the existing notes, not in an edited preview JSON.
The helper checks the supplied lists but does not classify execution blockers;
the agent must enforce the readiness gate described above.

The preview also lists detected ``material_gaps`` for selected fixtures: missing
cloud/charm/application/endpoint inputs, an unpinned downgrade revision, and
missing validator configuration. These are checked even when ``--missing`` and
``--difference`` are empty. Resolve required prerequisites; obtain explicit consent
for remaining viable limitations before execution. Generated names and possible
runtime skips/recovery are not blanket consent requirements. Detection is not
exhaustive: original-environment differences,
unpinned resources and other fixture behaviour not checked by the preview still need explicit
review and reporting; dynamically requested fixtures may not appear in collection.
Accepting a gap does not establish readiness or make an
invalid configuration usable.

Execution repeats collection and compares inputs, settings and the schedule against
the reviewed preview, creates a new output directory and writes
``execution.json`` before invoking the runner. Runner output goes to ``runner.log``;
the record is updated with timestamps, the runner exit code and the resulting
bundle checksum. Existing output directories are rejected. Suite-specific logs
and JUnit still require the corresponding suite options. Read those results to
identify the phase reached; exit code zero alone does not prove the original
failure fixed. No automatic retries or baseline changes are performed.

Arguments are recorded verbatim: use configuration file paths rather than inline
credentials. Review the receipt and logs for sensitive data before sharing them.

Start the development sandbox
-----------------------------

Follow the `development sandbox guide
<https://github.com/canonical/charm-integration-testing/blob/main/development-sandbox/README.md>`_
to start the VM and open a shell. Follow its Kubernetes or LXD setup steps,
including prerequisite installation, depending on your charms.

The Kubernetes setup task registers ``local-k8s`` with Juju, uses the
kubeconfig at ``$HOME/.kube/config``, and installs or verifies Chaos Mesh. LXD uses Juju's
``localhost`` cloud. Do not bootstrap a controller manually when starting the
suite from ``no_controller`` or ``no_bundle``; the suite handles that.

For the Kubernetes examples below, set:

.. code:: bash

   export K8S_CLOUD_NAME=local-k8s
   export KUBECONFIG_local_k8s=$HOME/.kube/config
   export VALIDATORS_PATH="${PWD}/validators"

Information you will need
-------------------------
This guide will reference variables that need to contain values specific to your use case. For convenience, they are treated as environment variables, so that you can simply copy and paste the commands as they are written (without any edits or substitutions), as long as you set the environment variables yourself beforehand. However, you may also substitute values directly into the commands if you prefer not to set environment variables.

``TARGET_CHARM``:
  The name of the primary charm under test on `Charmhub <https://charmhub.io/>`_. For example, ``grafana-k8s``.
``TARGET_ENDPOINT``:
  Endpoint of the charm being tested. For example, ``grafana-dashboard``.
``NEIGHBOR_CHARM``:
  The name on `Charmhub <https://charmhub.io/>`_ of the charm to test the primary charm against. For example, ``loki-k8s``.
``NEIGHBOR_ENDPOINT``:
  Endpoint for the neighbor charm being tested. For example, ``grafana-dashboard``.
``REVISION``:
  Revision number of the charm under test. For our example, ``143``.
``SERIES``:
  Series to run the charm tests under. This is one of ``20.04``, ``22.04`` and ``24.04``.
``SUBSTRATE``:
  Substrate to run the tests on. The only possible value at the moment is ``kubernetes``.
``K8S_CLOUD_NAME``:
  The name to use for the Kubernetes cloud that Juju will use for its controller and model. For example, ``k8s-cloud``.
``K8S_CONTROLLER_NAME``:
  The name to use for the Juju controller that is bootstrapped to the Kubernetes cloud and which will control the Juju model used in the testing. For example, ``k8s-controller``.
``MODEL_NAME``:
  The name to use for the Juju model that is created and used in the testing. For example, ``charm-testing``.
``OUTPUT_FILE``:
  Path to the model bundle produced by bundle builder X. For example, ``generated-bundles/charm-testing.yaml``.
``JUJU_MODEL_CONFIG_FILE``:
  Path to a JSON file containing Juju model configuration values passed at model creation time. For example, ``./static/juju-model-config.json``.

Optional environment variables
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The following environment variables are optional and only needed when testing specific charms that require them:

``UV_FILE``:
  Path to a pre-downloaded ``uv`` binary. Will be downloaded automatically if not provided. Used when injecting validators onto units to create the Python virtualenv.
``UBUNTU_PRO_TOKEN``:
  Ubuntu Pro token for configuring the livepatch server. Required when testing the `canonical-livepatch-server-k8s`` charms.
``KUBECONFIG_<cloud_name>``:
  Path to the kubeconfig for a Kubernetes cloud registered in Juju, one variable per cloud. Hyphens in the cloud name become underscores, for example ``KUBECONFIG_local_k8s=/home/user/.kube/local-k8s.yaml``. Replaces the former single ``KUBECONFIG`` variable.
``VALIDATORS_PATH``:
  Path to a local directory containing the validator packages (each a sub-directory with its own ``pyproject.toml``). When set, the test framework will ``scp`` the directory to each unit under test, install the validators in a virtualenv, and run them after each validation phase. If not provided, validator injection is skipped. For example, ``${PWD}/validators``.

S3 storage
~~~~~~~~~~

For bundles whose ``s3-integrator`` has no endpoint configured, provide an S3 configuration
file via ``S3_CONFIG_<cloud>``. For example, ``S3_CONFIG_target_cloud`` points to
the config for Juju cloud ``target-cloud``. Use one config per logical cloud.

The file contains unquoted ``KEY=value`` entries:

.. code:: text

   S3_ENDPOINT=https://s3.example
   S3_ACCESS_KEY=...
   S3_SECRET_KEY=...
   S3_BUCKET_NAMESPACE=local

``S3_REGION`` defaults to ``us-east-1``. For shared QA storage, use a namespace
dedicated to disposable test buckets: scheduled cleanup removes matching harness
buckets older than four hours, regardless of which credentials created them. This
cleanup does not reach the local S3-compatible service. The test suite deletes its
registered local buckets at session teardown, but an interrupted run may leave
buckets in persistent service storage. Shared-QA cleanup secrets must
explicitly set ``S3_BUCKET_NAMESPACE``; the workflow rejects missing or empty
namespaces.
Use a dedicated S3 project/account
for test buckets. The integrator receives
``S3_ACCESS_KEY`` and ``S3_SECRET_KEY``. These same credentials must permit
bucket creation and deletion, as well as workload access.

For the local sandbox service, follow the `setup-s3 workflow
<https://github.com/canonical/charm-integration-testing/blob/main/.agents/skills/setup-s3/SKILL.md>`_,
including loading its config path into the test shell.

For Kubernetes, also map this config to the selected Juju cloud in the same Bash
shell before starting tests:

.. code:: bash

   export "S3_CONFIG_${K8S_CLOUD_NAME//-/_}=$S3_CONFIG_localhost"

Controller sizing
-----------------

For the sandbox's 5 GB test-controller root disks, pass
``--target-controller-bootstrap-constraints '{"root-disk":"5G"}'`` to
``mise run test:suite``. For a separate neighbor controller, also pass
``--neighbor-controller-bootstrap-constraints '{"root-disk":"5G"}'``.
When reproducing a specific execution, preserve any other bootstrap constraints
from that execution's environment.

Chaos tools
-----------

Sandbox Kubernetes setup includes Chaos Mesh for CPU, memory, and disk I/O
pressure; do not install it a second time. On PS6 staging and PS7, the
infrastructure repositories manage the shared ``litmus-core`` Helm release.
See ``docs/how-to/install_litmus_core.rst`` in sqa-ops for installation steps
and chart versions.

Set ``KUBECONFIG_<cloud_name>`` to the kubeconfig path for each Kubernetes
cloud, replacing hyphens in the cloud name with underscores. For example:

.. code:: bash

   export KUBECONFIG_local_k8s=/path/to/kubeconfig

The combined tool report runs once per session, when a test first requests
``require_chaos_tool`` or ``chaos_tool_for_model``. Before models exist,
the report checks each configured Kubernetes cloud once. Detection does not
run automatically for unrelated tests. Installation checks run again for
each client request. Litmus requires its three CRDs and a ready ``litmus``
Deployment in ``litmus-system``.

For Litmus experiments, the Kubernetes credentials must allow creation and
cleanup of experiment resources, ServiceAccounts, Roles and RoleBindings in
the test model namespace, including granting the runner's required permissions.

Tests select a supporting tool automatically for each experiment. When both
tools are available, Litmus handles CPU and memory pressure and Chaos Mesh
handles Disk I/O latency. Chaos Mesh also handles CPU and memory pressure
when Litmus is unavailable. Disk fill and Kubernetes network isolation do
not require either tool. Native disk fill supports machine and Kubernetes models.
Native CPU and memory commands are not used as fallback for external pressure.

Chaos Mesh support is checked per experiment. CPU and memory pressure require
the ``stresschaos.chaos-mesh.org`` CRD, while Disk I/O latency requires
``iochaos.chaos-mesh.org``. Either CRD enables its corresponding experiments.
The former ``require_chaos_mesh`` fixture is replaced by ``require_chaos_tool``.

Only unsupported operations permit fallback. Tests skip when no available
implementation supports the requested experiment. Each test uses separate
clients with cleanup at teardown, including after failure or skip.
API, execution and cleanup errors fail the test. Cleanup retains resources for manual
investigation when their recorded creation identifier cannot be verified.

Litmus uses pinned Docker Hub images and waits for confirmed stress injection.
Its configured startup timeout covers all workload Engine submissions and
injection checks together (five minutes by default). Each Engine receives that
allowance in addition to the requested stress duration so early workloads remain
active throughout startup of the others. Cleanup stops any remaining injection.
An in-flight synchronous API call can return after the deadline; its late result
fails startup before the next poll or final active-stress check. The startup
deadline does not cancel in-flight requests, which have separate network timeouts.
Cleanup allows graceful termination and requires reversion evidence for observed
injections before deleting results and permissions; otherwise, it reports an
error and retains them for investigation.

Shared resources remain managed by the infrastructure repositories. Use
approved disposable workloads for experiments; the shared operator and
privileged helpers do not provide isolation between tenants.

Moderate memory stress
~~~~~~~~~~~~~~~~~~~~~~

``test_live_memory_stress_moderate`` requires Kubernetes and Litmus or Chaos
Mesh with ``StressChaos``. It skips without memory stress support or passing
simple validators for every selected target and neighbor endpoint. If any selected
endpoint has no passing simple validator, the test skips before injecting stress.

Defaults are one worker, 128 MB and five minutes. Per-charm settings
``memory_moderate_pressure_workers``, ``memory_moderate_pressure_size_mb`` and
``memory_moderate_pressure_duration_seconds`` override them. Tune these values
for the workload; container memory limits are unchanged.

After confirmed injection, the test repeatedly checks experiment status,
workload health and simple validators. Error/blocked workloads, disconnected
agents, lost validation coverage, experiment errors and early completion fail.
Non-idle states are allowed. Checks are sampled, so brief failures may be missed.
The observation budget starts after injection is confirmed, with a two-minute
allowance for the last validation round. Backend startup limits are separate;
early completion still fails the active-stress checks. Calls exceeding the
observation execution budget fail when they return.

Cleanup runs on failure too; failed cleanup remains registered for retry.
Chaos Mesh memory cleanup waits for resource deletion. After successful
observation and cleanup, a separate fifteen-minute timeout applies to the
active/idle wait, followed by simple validation without additional restarts.
These post-cleanup checks are outside the stress execution budget.
Select ``-k test_live_memory_stress_moderate`` to run it.

Lint the target charm's source
--------------------------------

``test_charmlint`` checks out the source revision recorded in the selected
Charmhub charm, so source-only files are included. The default case fails on
errors; ``test_charmlint_strict`` also fails on warnings. Both log full output.

Fresh runs share the synthesized target release across bundle export, lint,
and refresh tests. Resumed runs resolve from the existing ``--target-bundle``
without rebuilding. The target resolver returns ``None`` when expected
constraints or an unavailable Charmhub release prevent resolution.

The archive must declare one public HTTPS source repository and a clean commit,
tag, or ``git describe`` version. Missing or unavailable provenance fails the
test; it does not fall back to the packed charm or a default branch. The source
checkout must have the target charm at its root. Non-GitHub revisions are
fetched directly first; only unresolved abbreviated revisions require scanning
advertised refs, with blob filtering where supported by the Git server.
The source fixture returns ``None`` if Git or the target release cannot be
resolved, and the lint test decides to skip; source download and checkout errors
otherwise fail the test.
The refresh fixture returns ``None`` when the target or saved revision cannot be
resolved, and the consuming refresh tests decide to skip.

Internal build errors, malformed bundles, unexpected Charmhub errors, missing
provenance, source download, checkout, and lint failures remain failures.

Run both with ``--current-state no_bundle -k test_charmlint`` and the usual target
charm, revision, cloud, and endpoint options. This selection does not bootstrap
a controller or model, but it does synthesize the full integration bundle.
Select only the default case with ``-k 'test_charmlint and not strict'``, or
only the strict case with ``-k test_charmlint_strict``.

Generate dynamic bundles
------------------------

Follow :doc:`use-bundle-builder-x` to write a spec containing the ``target`` and
``neighbor`` applications and their integration, then generate the bundles with
``mise run bundle:build-x``. The :doc:`/reference/spec-file` reference describes
revision, base, and endpoint settings. Set ``OUTPUT_FILE`` to the generated model
bundle path.

Run tests
---------

Run all tests with the following command. The state-driven scheduler
automatically handles deploy, integration tests, and teardown in the
correct order:

.. code:: bash

   mise run test:suite -- \
     --juju-cloud "${K8S_CLOUD_NAME}" \
     --juju-controller "${K8S_CONTROLLER_NAME}" \
     --target-controller-bootstrap-constraints '{"root-disk":"5G"}' \
     --model "${MODEL_NAME}" \
     --current-state "no_controller" \
     --bundle "${OUTPUT_FILE}" \
     --juju-model-config "${JUJU_MODEL_CONFIG_FILE}" \
     --target-application "target" \
     --target-endpoint "${TARGET_ENDPOINT}" \
     --neighbor-application "neighbor" \
     --neighbor-endpoint "${NEIGHBOR_ENDPOINT}"

To increase test verbosity while debugging, pass ``--log-cli-level`` to stream
logs live to your terminal.

The ``--current-state`` option tells the scheduler the current state of
the environment so it knows which setup steps (if any) still need to run:

- ``no_controller`` — no Juju controller exists yet (default)
- ``no_model`` — a controller exists, but the model does not
- ``empty_model`` — controller and model are ready but nothing is deployed
- ``deployed`` — the charm bundle is already deployed; skip straight to
  integration tests and teardown
- ``neighbor_only`` — only the neighbor application remains after teardown
- ``deployed_with_old_revision`` — the charm bundle is deployed with the target on an
  old revision
- ``deployed_with_upgraded_controller`` — the charm bundle is deployed with an upgraded Juju controller

Use a non-default ``--current-state`` when resuming a partial run or
iterating locally against an already-deployed model to avoid re-running
expensive setup transitions.

The ``--juju-model-config`` file is optional. If omitted, tests create the model
without extra configuration; if provided, pass a JSON object of string keys and values
matching Juju model configuration options.

Moderate CPU pressure
---------------------

``test_live_cpu_stress_moderate`` requires Kubernetes and Litmus or Chaos Mesh.
It stresses one target unit's workload containers and skips if CPU stress support
or passing simple validators for any selected target or neighbor endpoint are
unavailable. Each selected endpoint must have at least one passing simple result
before injection.

Defaults are one worker and five minutes, overridden by
``cpu_moderate_pressure_workers`` and ``cpu_moderate_pressure_duration_seconds``.
Tune workers for the charm's CPU allocation; one worker is not universally
moderate pressure.

After initial active/idle and simple validation, the test confirms injection
and repeatedly checks stress status, workload health and simple validators.
The full observation period and its two-minute final-round allowance start
after injection is confirmed; Litmus startup has its own bounded allowance.
Error/blocked workloads, disconnected agents, experiment errors and lost
validation coverage fail. Non-idle states are allowed during stress; sampled
checks may miss brief failures.

Cleanup runs on failure too. After successful observation and cleanup, target
and neighbor models must recover to active/idle within fifteen minutes and pass
simple validation without additional restarts. Cleanup failures fail the test.
Select ``-k test_live_cpu_stress_moderate`` to run it.

Total memory stress
-------------------

``test_live_memory_stress_total`` supports StatefulSet-backed Kubernetes workloads
and skips when no memory stress tool is available. It applies a temporary ``1Gi``
workload limit and stresses one unit using Litmus or Chaos Mesh.

Defaults are one worker, ``2048`` MB and ``600`` seconds of observation after
confirmed injection. Per-charm ``memory_exhaustion_workers``,
``memory_exhaustion_size_mb`` and ``memory_exhaustion_duration_seconds`` override
these values. The experiment receives an additional two minutes after settings
are resolved. Set ``memory_exhaustion_limit`` to a positive Kubernetes memory
quantity (for example, ``2Gi``) to override the ``1Gi`` default; stress size must
cover the configured limit.

A new out-of-memory termination in the target container after confirmed injection
ends observation early, even before restart. Neither termination nor a status
change is required. Experiment errors, early completion without this evidence
and cleanup failures fail the test.

After cleanup, all bundle models must reach active/idle within fifteen minutes
and pass available deep validators while the limit remains applied. Missing or
skipped validators provide no functional coverage. Original memory settings are
restored on success or failure, with a final idle check on success.

Sustained CPU stress
--------------------

``test_live_cpu_stress_total`` requires Kubernetes and Litmus or the Chaos Mesh
``StressChaos`` CRD. It skips when no CPU stress tool is available. The historical
test name is retained for existing test selections.

It waits for all bundle units to become active/idle, then starts four stress
workers in each Juju workload container of one target unit, concurrently.
The charm-agent container is excluded. It does not change charm configuration,
CPU requests, or CPU limits, and does not trigger a rollout. Without an existing
CPU limit, this generates load rather than guaranteeing CPU saturation; it does
not increase the worker count to exhaust the entire node. Stress is held for
``cpu_stress_duration`` (ten minutes by default); a non-active transition is not
required. Chaos Mesh waits up to one minute for the controller to confirm target
selection and injection before the hold period starts. A startup timeout fails
the test and still triggers cleanup. The requested experiment duration includes
two extra minutes to allow for startup and polling. Injection must still be active
at the end of the observation period.
After cleanup, all bundle units, including a cross-model neighbor,
must become active/idle within ``cpu_recovery_timeout`` (fifteen minutes by
default). Available deep interface validators run for the target application and
its test neighbor, including validators implemented on the consumer side.
When no validator applies, logs report the missing validation coverage; only
status recovery is checked. Deployment validation supplies the initial baseline.

For PostgreSQL functional coverage, use ``postgresql-k8s:database`` against
``data-integrator:postgresql``. The ``postgresql_client`` validator runs on
data-integrator and checks database connectivity, a query, and a write/read cycle
at the deep level. The integration-test workflow includes this combination with
PostgreSQL revision 495, channel ``14/stable``, and base ``22.04``. For manual
workflow runs, use those same values and the branch containing your changes.
The existing ``certificates`` combination does not exercise this DB validator.
Confirm validation results for the neighbor in the live logs; an empty or skipped
validation result is not evidence of successful database recovery.

Network isolation recovery
--------------------------

``test_live_network_isolation`` requires Kubernetes and applies an ingress-only
``NetworkPolicy`` to all Pods of the target application. It leaves egress unrestricted
and retains the policy for ten minutes after the API accepts it. This interval
does not prove when the network plugin started enforcing the policy.

All bundle models must be active/idle before isolation. Remaining active/idle
during isolation is valid. After policy removal, all bundle models must return
to active/idle within fifteen minutes, without a test-driven restart. Deep
validators then run for every application in the target and neighbor models,
including consumer-side validators. Missing or skipped validators provide no
functional coverage; the status check alone only verifies Juju state recovery.
Policy creation, cleanup, recovery and validation errors fail the test.

The temporary connection probes have been removed. This test does not independently
measure packet blocking or continuously verify agent connectivity during the
observation interval. Network enforcement must be supported by the cluster.

Disk fill recovery
------------------

``test_live_disk_fill`` uses the shared native disk fill client on Kubernetes
and machine models. It finds persistent storage attached to unit 0 of the target
application through Juju's ``storage-list`` and ``storage-get`` commands. It skips
when the unit has no attached storage. Pod ephemeral storage is not targeted.

Each storage location must be a mounted file system. Lookup failures, missing
mounts and raw block storage fail the test rather than falling back to the
execution working directory. Locations on the same file system are filled once.
By default, a unique file allocates 98 percent of the available space reported
by ``df`` on each file system. This does not guarantee 98 percent total file system
usage or that the workload runs out of space. Per-charm disk fill size settings
override the allocation size for each file system.

All bundle models must be active/idle before allocation. All target file systems
are filled before the ten minute hold begins. No unhealthy status transition is
required and validators do not run during the hold. Cleanup attempts to remove
every test file, including partial allocations, even if another removal fails.
After cleanup succeeds, all bundle models must recover to active/idle within
fifteen minutes without a test-driven restart. Available deep validators run on
all applications in both target and neighbor models. Missing validators leave
functional coverage unverified. Allocation, file checks, cleanup, recovery and
validation errors fail the test.

Cross-model relations
---------------------

By default the target and neighbor applications are deployed into a single model. To
exercise a cross-model relation (CMR) instead, pass ``--neighbor-cloud``: the neighbor
application is deployed into a second model on that cloud. ``--neighbor-cloud`` is
required for any CMR variant; the same-platform case simply passes the same cloud as
``--target-cloud``.

``--same-controller`` is a modifier on top of ``--neighbor-cloud`` — it does not enable
CMR by itself and is rejected if passed without ``--neighbor-cloud``. There are two ways
to place the neighbor model:

- **Same controller** — pass ``--same-controller --neighbor-cloud <cloud>``. The
  neighbor model is created on the target controller (registering ``<cloud>`` there
  first if it differs from ``--target-cloud``), so only one controller is bootstrapped.
  This is the cheapest CMR variant and is what the same-platform/same-controller and
  multi-cloud-controller test matrix cells use.

  .. code:: bash

     mise run test:suite -- \
       --target-cloud "${CLOUD_NAME}" \
       --target-charm "mysql" \
       --target-endpoint "database" \
       --neighbor-charm "mysql-router" \
       --neighbor-endpoint "backend-database" \
       --same-controller \
       --neighbor-cloud "${CLOUD_NAME}" \
       --current-state "no_bundle" \
       --charm-overrides "./static/charm-overrides/" \
       --log-dir "./test-logs"

- **Cross controller** — pass ``--neighbor-cloud`` without ``--same-controller``. A
  second controller is bootstrapped on that cloud and the neighbor model is created
  there.

When a same-controller run names a different ``--neighbor-cloud`` than
``--target-cloud``, the suite registers that cloud on the target controller before
creating the neighbor model:

- For a Kubernetes ``--neighbor-cloud``, export its kubeconfig via
  ``KUBECONFIG_<cloud>`` (hyphens replaced with underscores, e.g.
  ``KUBECONFIG_local_k8s``); it is piped to ``juju add-k8s --controller`` so no
  client-only registration is needed.
- For any other ``--neighbor-cloud`` (e.g. OpenStack, LXD, manual), export the cloud
  definition and credentials YAML file paths via ``CLOUD_DEFINITION_<cloud>`` and
  ``CLOUD_CREDENTIALS_<cloud>``; they are passed to ``juju add-cloud --controller`` and
  ``juju add-credential --controller`` respectively.

In same-controller mode the neighbor model name is still generated separately, so the
two models remain distinct. ``--neighbor-controller`` must not be passed alongside
``--same-controller``.
