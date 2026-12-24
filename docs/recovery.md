# Data maintenance and recovery

[Operator handbook](operations.md)

Preserve genuine evidence. Destructive resets are for verified test data only. Confirm active storage, source identity, backup and downstream replication.

## Before modifying evidence

- Confirm installed release, running writer, active data directory and source identity. Use that exact directory for offline commands.
- Verify test-only scope, no active transaction, and no concurrent maintenance.
- Preserve verified backups and coordinate downstream ingestion/forwarding. Never restore source and collector cursors independently.
- Follow pre-writer rollback versus forward-repair rules in [architecture](architecture.md). Never force a historical schema active.
- Preserve unknown firewall rules and durable Discover receipts; escalate ambiguous ownership.

After maintenance verify revision, service state, database integrity,
unaffected records and downstream cursor continuity.

### Resetting a dedicated test delegate before Vendor commissioning

After the remote simulator acceptance tests, reset **only a confirmed
test-only data directory**, and only after stopping the CSMS service and
confirming no real Vendor charger or active transaction is present:

```bash
sudo systemctl stop ocpp-csms
ocpp-csms data reset --all --dry-run
ocpp-csms data reset --all
sudo systemctl start ocpp-csms
ocpp-csms status
```

For a single disconnected test charge point, keep CSMS running and use the
active service's control socket:

```bash
ocpp-csms data reset --cp NAME --dry-run
ocpp-csms data reset --cp NAME
```

The first command displays the intended scope only; it does not prove that
the subsequent reset is safe. The live request requires a local root or service-owner
identity, refuses connected chargers and open transactions,
and gates new connections for that identity during reset. It archives
evidence first, rejects ambiguous cross-charger ownership, removes dependent
session links before parent rows, and preserves other chargers, source
identity and transaction allocator. SQLite failures roll back the deletion
and return a structured error. Inspect the outcome before retrying; do not
remove the socket or bypass the server on a failed request.

Full-directory reset and archive undo are offline operations; stop the CSMS
and confirm the storage belongs exclusively to the test environment.
A dry-run never creates a reset archive or modifies evidence. The `--all` operation moves
the data directory into its sibling `ocpp-csms-data-test-backups/` folder and
initializes fresh SQLite/transaction storage. It rejects active services,
recorded active charges, or inconsistent persistence state. **It does not**
change deployment identity, nginx, certificates, firewall or Basic-auth
credentials stored outside the data directory. Rotate/re-enroll test
credentials separately before real Vendor commissioning. Do not run this command
on a production data directory or use it to conceal genuine charge history.


### Mandatory pre-reset archive

All executing `data reset` modes now create and verify a portable `.tar.gz` archive outside the active data directory before modifying evidence. The archive includes a manifest with SHA-256 checksums, scope, schema version, and a consistent SQLite backup captured with the SQLite backup API. The command reports `archive` in its structured result. Preserve the archive separately before restoring or retiring the host. Archive creation or verification failure aborts the reset. `--dry-run` does not create an archive or modify evidence.

### Undoing a data reset

Use the exact archive path returned by the reset command. Undo restores the **entire pre-reset snapshot**, even if the reset targeted one charge point. It is not a selective merge. Stop the CSMS first; undo refuses to run on an active service and rejects any changed or newly recorded evidence since the reset.

```bash
sudo systemctl stop ocpp-csms
ocpp-csms data reset --undo /path/to/backup.tar.gz --dry-run
ocpp-csms data reset --undo /path/to/backup.tar.gz
sudo systemctl start ocpp-csms
```

Undo requires the matching post-reset verification record beside the archive, checks every archived file against its SHA-256 manifest, and verifies SQLite integrity and the expected schema. It preserves the displaced post-reset data directory as a separate sibling `-undo-displaced` directory instead of deleting it. If any evidence has changed since reset, **undo fails rather than overwriting it**; recover manually using a separate copy and compare the evidence. Never restore a snapshot into another host or schema without an independent recovery plan.

### Client-only PostgreSQL hosts (GWay Box owner contract)

A reviewed host that has only the PostgreSQL client and no local server, data
or local-server consumers can select the explicit CSMS-only charging group.
The owner must independently establish those three absence facts, inventory
the consumers, and prove CSMS schema, source heads and export/replay across
the isolated restore and final target. The consumer inventory digest must
match. Unknown or mixed roles are not eligible; the existing logical
PostgreSQL profile and its globals, roles, extensions and database evidence
remain unchanged. The client-only profile never manufactures those facts or
declares a PostgreSQL dump present.
