Run the suite on a local CI cloud
=================================

The public ``actions/setup`` composite action prepares this repository's pinned
mise version and exposes its directory as ``CHARM_QA_ROOT``. Use a full commit hash
for the action reference. The ``groups`` input is passed to the existing
``mise run setup`` task; use ``runtime local-k8s`` for a local Kubernetes run.
The action also exports ``VALIDATORS_PATH``, ``CHARM_OVERRIDES_PATH``,
``MISE_CEILING_PATHS``, and ``MISE_TRUSTED_CONFIG_PATHS`` for subsequent steps;
existing validator and override paths are preserved.

The example below is intended for an ephemeral Ubuntu runner. Kubernetes setup
changes host networking and installs packages; do not run it on a shared host.

.. code-block:: yaml

   steps:
     - uses: canonical/charm-integration-testing/actions/setup@<commit-sha>
       with:
         groups: runtime local-k8s
     - name: Prepare local Kubernetes
       working-directory: ${{ env.CHARM_QA_ROOT }}
       run: |
         mise run setup-k8s -- --cloud-name local-k8s --kubeconfig "$RUNNER_TEMP/kubeconfig"
         echo "KUBECONFIG_local_k8s=$RUNNER_TEMP/kubeconfig" >> "$GITHUB_ENV"
     - name: Run deployment tests
       working-directory: ${{ env.CHARM_QA_ROOT }}
       run: |
         mise run test:suite -- \
           --target-cloud local-k8s --target-controller charm-ci --target-model charm-ci \
           --target-charm postgresql-k8s --target-application postgresql-k8s \
           --target-endpoint database --neighbor-charm data-integrator \
           --neighbor-application data-integrator --neighbor-endpoint postgresql \
           -k 'test_deploy and not test_deploy_target_old_revision'

The existing suite scheduler adds the required build and setup transitions for
the selected deployment test. See :doc:`run-and-debug-tests-locally` for other
suite options.
