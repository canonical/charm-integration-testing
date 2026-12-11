Test environments
=================

``static/environments.yaml`` maps environment names to their runner, Juju cloud,
credentials, setup options, and scheduler-facing capabilities. Names are
workflow inputs. YAML anchors and aliases share declarations between slots;
individual entries may override fields.

The top-level ``environments`` mapping contains these fields on each entry.
Every entry must define ``github-runner``, ``platform``, ``setup-mode``,
``cloud``, ``arch``, ``features``, and ``cmr-slot-sharing``.
Other fields may be omitted when they are not needed. Secret fields name
GitHub Actions secrets; credential values do not belong in this file.

``github-runner``
   Runner configuration key from ``static/github-runners.yaml``. A dispatcher
   can pass its labels as the workflow's ``runner_labels`` JSON array; when
   omitted, the workflow looks them up in a separate job.

``platform``
   Deprecated substrate type: ``kubernetes`` or ``machine``. Features such as
   ``k8s-api`` and ``lxd-api`` replace it. Retained until setup and scheduler
   consumers stop reading it; removal is tracked in #1414.

``setup-mode``
   ``local`` provisions local services on the runner; ``remote`` connects to a
   configured cloud using credentials.

``cloud``
   Juju cloud name used during setup.

``kubeconfig-secret``, ``novarc-secret``, ``lxd-secret``, ``s3-secret-name``
   GitHub Actions secret names for Kubernetes, OpenStack, LXD, and S3
   credentials, respectively. Include the names needed by the selected cloud.

``arch``
   Deprecated architecture field. Use the ``arch=<value>`` feature instead.
   Retained until setup and scheduler consumers stop reading it; removal is
   tracked in #1414.

``features``
   Capabilities offered by the environment, using Juju ``assumes``-style
   feature strings. Juju API names include Kubernetes (``k8s-api``), LXD
   (``lxd-api``), and OpenStack (``o7k-api``); suite-defined names include
   ``s3-api``. Single-value properties use ``key=value``, for example
   ``arch=amd64``. Feature names must be registered by the suite; the registry
   and its CI check are tracked in #1431.

``cmr-group``
   Optional group of environments compatible for cross-model relation (CMR)
   placement. Members must have compatible network connectivity, runner type,
   and cross-controller support. When omitted, the environment cannot pair
   with any other environment.

``cmr-slot-sharing``
   CMR placement mode: ``required`` puts both roles on one slot, ``forbidden``
   requires separate slots, and ``allowed`` permits either. A group containing
   an environment with ``required`` sharing must contain no other environment.

``bootstrap-config``, ``bootstrap-constraints``
   Juju controller bootstrap configuration and constraints.

``model-config``
   Juju configuration applied to models created for the environment.

``remote-logging``
   Optional remote logging endpoint used by test runs.
