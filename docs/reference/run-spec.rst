Run spec option
===============

The suite takes a run spec with ``--run-spec FILE``. The spec format and an
example are in :doc:`run-inputs`. The suite reads the charms and model topology
from the spec. Test names that are not in the suite are rejected.

Without ``--run-spec``, the individual charm options (``--target-charm``,
``--target-application``, ``--neighbor-endpoint`` and so on) and
``--same-controller`` are converted to a spec. They cannot be combined with
``--run-spec``. A ``cross-model`` or ``cross-controller`` spec requires
``--neighbor-cloud``.

The ``charm-testing.yaml`` workflow takes the spec contents as the
``run_spec`` input, in place of the charm inputs and ``same_controller``, and
stores it in the run logs as ``run-spec.yaml``.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).
