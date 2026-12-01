Prompt the development agent on GitHub Actions
==============================================

The ``Prompt development agent`` workflow runs a task on a disposable
GitHub-hosted Ubuntu runner. It checks out this repository and installs its
development, integration and agent tools. The agent can clone public
repositories and use the existing setup tasks to prepare a local Kubernetes or
LXD substrate when the task needs one.

Before running it, configure the repository Actions secret
``GH_SANDBOX_OPENROUTER_API_KEY`` with an OpenRouter API key.

Run a task
----------

In the repository's Actions tab, select ``Prompt development agent`` and
choose **Run workflow**. Enter a prompt and optionally change the model.
The default is the ``openrouter/auto-code`` router from OpenRouter; a fixed model
can be selected instead. Models must support tool calling and streaming.
The router can select different models and prices between requests.

For example, ask the agent to investigate a problem, or to implement a fix and
save a Git patch as an output artifact. The workflow appends the instructions
in ``.github/prompts/github-actions-agent.md`` to the supplied prompt and sets
``AGENT_ARTIFACTS_DIR`` to the output directory.

Retrieve the output
-------------------

The agent's response appears on the workflow run's summary page. Download
``development-agent-output`` from the run for:

* ``response.md``, the agent's final response.
* ``artifacts/``, any files the agent saved there, such as a ``.patch`` file.

The workflow attempts to upload available output even after an agent failure.
An interrupted run or a setup failure may produce no artifact. Check the run
status and logs as well as the response. The workflow does not itself publish
branches or open pull requests. GitHub limits each step's summary to 1 MiB;
longer responses remain available in the artifact.

Security
--------

The agent runs with unrestricted permissions on the runner. Only select trusted
branches and submit trusted tasks. Review the response and artifacts before
sharing them: prompts, source files, logs and generated files can contain
sensitive information.
The workflow strips the OpenRouter key from agent shell and MCP environments,
but this is not a security boundary against an untrusted task or branch.
