# OCPP CSMS

A deliberately small, permissive Python OCPP 1.6J central system intended to be operated as an appliance. The default objective is to **accept chargers, avoid unnecessary charging interruptions, preserve evidence, and provide simple diagnostics and controls**.

## Operating model

- Unknown charge-point identities can connect by default; local policy and public authentication must be configured appropriately.
- RFID is accepted by default unless an explicit `rfid.csv` allow list is configured.
- SQLite records observations and transactions; diagnostics should never invent physical charger state.
- OCPP request acceptance is not proof of physical execution.

## Install

Run as a non-root operator on the target host:

```sh
./deploy.sh
ocpp-csms status
ocpp-csms --help
```

Installation uses `ansible/playbooks/install.yml`. Starting with 0.2.0, CSMS no longer provisions or removes Discover; configure the charger and satellite network independently. Existing Discover units and state are left untouched pending individual manual retirement. The companion Python package and command have been retired; manually qualify and retire legacy Discover units before upgrading an affected node. Public WSS exposure is **a separate authenticated deployment step**. See [operations](docs/installation.md) before exposing a port or enrolling a production charger.

## First diagnostics

```sh
ocpp-csms status
ocpp-csms inspect --all --offline
ocpp-csms events --since 1h
ocpp-csms --help
```

Use `ocpp-csms COMMAND --help` for the current command-specific syntax. Investigate a particular charger with `inspect --cp ID --offline` and review transaction evidence before intervening. For field response procedures see [operations](docs/operations.md#evidence-first-incident-workflow).

## Documentation

- [Operator handbook](docs/operations.md): start here for quick checks and task-oriented procedures.
- [Architecture](docs/architecture.md): persisted evidence, transaction semantics, schema lifecycle and deployment invariants.
- [Export cursor contract](docs/export-cursor-contract.md): read-only integration and historical SoC metadata.
- [MCP provider](docs/mcp-provider.md): provider capabilities and authorization boundaries.
- [Deployment validation](docs/deployment-validation-contract.md): verification and recovery invariants.
- [Development](docs/development.md): source layout, local tests, CI, and documentation verification.

The running service and source code are authoritative for exact flags and runtime behavior; these documents provide context and recovery knowledge. Never substitute a historical CLI example for `--help` on the deployed version.
