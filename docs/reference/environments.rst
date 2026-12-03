Environment features and CMR
============================

``static/environments.yaml`` is the source of truth for the capabilities and
cross-model relation (CMR) placement rules of each test environment. The
scheduler reads these fields when matching a topology to available capacity.

Each environment declares:

``features``
   A list of capabilities offered by the environment. Feature names follow
   Juju's ``assumes`` vocabulary, such as ``k8s-api``, ``lxd-api``, and
   ``o7k-api``. Project-specific capabilities include ``s3-api``. Properties
   with one value use ``key=value`` notation, for example ``arch=amd64``.

``cmr-group``
   A name for environments that can participate in the same CMR placement.
   Environments in a group must be compatible, including network connectivity,
   runner type, and cross-controller support.

``cmr-slot-sharing``
   One of ``required``, ``forbidden``, or ``allowed``. ``required`` places both
   CMR roles on one slot, ``forbidden`` requires separate slots, and ``allowed``
   permits either placement. A group containing an environment with
   ``required`` sharing must not contain any other environment.

These declarations complement existing setup fields; they do not replace
``platform``, ``setup-mode``, cloud names, or credentials. Feature names must
be registered by the suite before they can be checked against a registry; that
registry and its CI check are tracked in #1431.
