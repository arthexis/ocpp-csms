# Development and validation

## Working principles

Keep code changes separate from documentation-only work. PR CI is the intended validation gate; deployment into field equipment requires a distinct authorized operation. Do not assume a successful workflow dispatch means the new version is installed and healthy.

## Development and tests

Create an isolated development environment in the checkout. The appliance
installer builds production releases only; it does not install test dependencies.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
ocpp-csms --help
```

Use the installed `ocpp-csms` entry point (or `.venv/bin/ocpp-csms` without
activation). Appliance operations continue to use `/usr/local/bin/ocpp-csms`.

The main test boundaries are:

```bash
python -m pytest --collect-only -q tests
python -m pytest tests --ignore=tests/ocpp_discover --ignore=tests/ansible
python -m pytest tests/ocpp_discover
```

Required PR CI runs those suites on the deployed runtime families:

```text
Debian 12 / Python 3.11 / ARM64   primary appliance target
Ubuntu 24.04 / Python 3.12        collector target
```

The matrix is limited to the deployed runtime families. Package support metadata
is unchanged.

Tests cover current behavior, request validation, safety constraints, and machine-readable output contracts.

## Test organization

Select tests by behavior rather than the issue or implementation stage that
introduced them. The root `tests/conftest.py` supplies shared fixtures;
CLI, control and Discover retain their own scoped fixtures. Use
`tests/ocpp_discover/helpers.py` for independent synthetic redirect receipts
and `tests/support.py` for repository paths.

| Suite | Responsibility |
| --- | --- |
| `tests/cli`, `tests/control`, `tests/rfid` | Public commands and authorization |
| `tests/server`, `tests/session`, `tests/ocpp_csms` | Protocol, sessions and TLS |
| `tests/evidence`, `tests/storage`, `tests/transactions` | SQLite authority and lifecycle |
| `tests/status`, `tests/energy`, `tests/export`, `tests/reports` | Read models and integration contracts |
| `tests/mcp`, `tests/contracts` | Provider, packaging and compatibility |
| `tests/ocpp_discover` | Isolated network adaptation |
| `tests/deployment` | Installer, release and cross-service contracts |

Run Python tests against disposable paths only. The deployment shell scripts
in `tests/deployment` require the disposable CI runner; do not run those
scripts on an installed field appliance. Protected CI retains separate
CSMS and Discover suites and the installer/systemd integration gates.

## Source layout

```text
src/
  ocpp_csms/          OCPP server, evidence, transactions and control
  ocpp_discover/      resident discovery, adaptation and reconciliation

ansible/              canonical appliance convergence
deploy.sh              canonical deployment wrapper
```

See [README](../README.md) for entry points and the files in `docs/` for operational contracts.

## Compatibility and maintainability

Preserve installed CLI grammar, exit status and machine-readable contracts, not just ordinary Python import sites. Reports invokes the active CSMS interpreter to import `ocpp_csms.cli.cli_data_dir`, `ocpp_csms.export_contract.export_contract` and `ocpp_csms.transaction_soc.transaction_soc`; its bounded WAL readers and source-activation checks depend on read-only SQLite v8, source identity and cursor semantics. GWay consumes `ocpp-csms status --json` and older CLI forms. Simulator's offline evidence readers are not recovery authorities.

Keep import facades (`cli.parser`, `contracts`, `control`), object identity and supported patch seams, including `control.os`. The current schema must not retain inferred transaction recovery tables; preserve exact DDL and verify equivalence when cleaning obsolete constants. JSON archives are optional start projections and reset/backup evidence, not a second allocator. Meter and stop evidence is stored only through SQLite. Do not remove a compatibility method simply because its current callers are tests.

Before deleting private code, inspect static references, dynamic imports, subprocess snippets, console scripts, Ansible, tests and downstream repositories. Unknown external use is not negative proof. For test relocation preserve collected test IDs (apart from explicit path moves), assertions, fixture scopes, parametrization and pass/skip totals. Keep schema, export, TLS/auth, transaction identity, orphan/late evidence, Discover authorization and rollback regression coverage. Read-only reconciliation is distinct from retired inferred transaction recovery.

Use disposable databases and isolated network fixtures; never run tests against field storage or a live charger. CI systemd/Ansible tests exercise the actual roles on a disposable runner with a dummy interface; passing them is not physical charger acceptance.

## Validation for documentation changes

- Check every documented command against the current parser and `--help` before asserting exact flags/defaults.
- Check paths, systemd names, and schema constants against the source and deployment playbooks.
- Render Markdown to catch escaped fences and broken links.
- Keep environment-specific credentials, hostnames, and private operational details out of the repo.

See [Discover isolated laboratory reference](discover-maintainer.md) for
optional isolated synthetic tests. Those procedures are not
field recovery instructions.
