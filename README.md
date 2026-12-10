# Overview

A collection of Pytest-based tests for Charm Integration Testing, focusing on
validating the deployment and interoperability of charms.

## Getting Started

For local charm testing, use the [development sandbox](development-sandbox/README.md).
It mounts your checkout and installs the tools inside a VM.

To install directly on your machine, install mise (on Ubuntu,
`sudo snap install mise --classic`; see
[getting started](https://mise.jdx.dev/getting-started.html) for other
platforms), then prepare the development environment:

```bash
mise run setup -- --group development
```

Setup installs Python, uv and project dependencies without changing system
packages. Run `mise tasks --extended` to discover tasks and aliases, and
`mise run setup -- --help` for setup groups and options.

See [tool ownership](CONTRIBUTING.md#what-goes-where) for locked tools,
machine-wide snap channels, and Python dependencies.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, linters, and tests.

## Usage

```bash
./scripts/run-test-suite.sh \ 
    --model {juju_model} \
    --requirer {application}:{endpoint} \
    --provider {application}:{endpoint}
```

For optional environment variables, see
[run and debug tests locally](docs/how-to/run-and-debug-tests-locally.rst#optional-environment-variables).

## Documentation

Run the documentation locally from the `docs` directory:

```bash
make run
```

For the current local test execution flow (including scheduler states and
Juju options like `--juju-cloud`, `--juju-controller`, and
`--juju-model-config`), see
[`docs/how-to/run-and-debug-tests-locally.rst`](docs/how-to/run-and-debug-tests-locally.rst).

See [CONTRIBUTING.md](CONTRIBUTING.md) for more information about the
documentation setup, and
[where documentation goes](CONTRIBUTING.md#where-documentation-goes) for
which files are written for humans and which for AI agents.
