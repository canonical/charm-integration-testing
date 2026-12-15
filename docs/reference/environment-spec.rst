Environment spec
================

An environment spec describes available host and model-role capabilities, not
the constraints requested by a run. It is separate from the
``static/environments.yaml`` slot catalogue. This schema is not yet connected
to the suite CLI or planner.

.. code-block:: yaml

   version: 1
   host:
     arch: amd64
   target:
     arch: amd64
     k8s-api: true
     s3-api: true
   neighbor:
     arch: amd64
     lxd-api: true

``version`` defaults to 1; other versions are rejected. ``host`` and ``target``
are required; ``neighbor`` is optional and may be null. Each requires an
``arch`` of ``amd64``, ``arm64``, ``ppc64el``, ``riscv64``, or ``s390x``.

Each role offers at least one of ``k8s-api``, ``lxd-api``, and ``o7k-api``.
It may offer multiple substrates and the ``s3-api`` service. Capability flags
are true or false and default to false. Unknown fields are rejected. No Juju or
charm versions or deployments are selected by this document.
