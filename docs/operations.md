# Operations

Operational procedures for the installed OCPP 1.6J CSMS. **Inspect actual CLI help and the installed service before acting**: examples may lag the current executable. A command acknowledgement does not prove a charger physically complied.

## Evidence-first incident workflow

1. Identify the host and installed application revision, then inspect `systemctl status ocpp-csms` and `journalctl -u ocpp-csms`.
2. Run `ocpp-csms status`, followed by `ocpp-csms inspect --cp ID --offline` for a non-interrogating investigation.
3. Review `ocpp-csms events --cp ID --since 1d` and relevant `txn` evidence. A time filter must not silently truncate the evidence under the current command contract.
4. Distinguish persisted observations from inferred charger state. Confirm physical outcomes separately before declaring repairs successful.
5. Before any reset, authorization change, firmware update, or data operation: establish impact, ensure a recovery path, and preserve evidence. Never reset a production data directory merely to clear an alert.

## Choose a procedure

| Task | Guide |
| --- | --- |
| Install, enroll, configure WSS or upgrade | [Installation and commissioning](installation.md) |
| Check a charger, inspect events, RFID, reports or operate a charger | [Everyday operation](commands.md) |
| Charger cannot connect through a fixed plaintext endpoint | [Installation and commissioning](installation.md) |
| Request or retrieve a diagnostic archive | [Diagnostic uploads](diagnostics.md) |
| Archive, reset verified test evidence or undo a reset | [Data maintenance and recovery](recovery.md) |
| Understand schema and storage ownership | [Architecture](architecture.md) |
| Integrate evidence with Reports or GWay | [Export](export-cursor-contract.md) / [MCP](mcp-provider.md) |

## Quick read-only checks

```sh
systemctl status ocpp-csms --no-pager
ocpp-csms status
ocpp-csms cps
ocpp-csms inspect --all --offline
ocpp-csms txn --active
ocpp-csms events --since 1h
ocpp-csms faults -n 5
```

| Symptom | First action | Do not assume |
| --- | --- | --- |
| Charger disconnected | Check service, last events, cable and network; see [Installation and commissioning](installation.md) | Restart repairs the charger |
| Charging appears stuck | Inspect transaction and connector evidence; use reconcile | Missing StopTransaction means a physical stop |
| Report appears stale | Check CSMS evidence and downstream source cursor; see [export](export-cursor-contract.md) | Reset or restore is safe |
| Diagnostics accepted but no file | Follow [upload verification](diagnostics.md) | TLS trust or upload success |
| Storage or deployment mismatch | Escalate using [recovery](recovery.md) and [architecture](architecture.md) | An old database is safe to reactivate |

Record unknown or contradictory evidence, node, installed revision, charger ID,
connector, time window and sanitized logs. Never include passwords, RFID values,
bearer URLs or private keys in incident reports.
