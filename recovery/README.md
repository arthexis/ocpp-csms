# Charging recovery evidence

Build group-charging-recovery.py with the offline GWay Box P2.3 release
tool and reviewed capacity bounds. The profile keeps PostgreSQL logical
restore under the database operator and SQLite export under CSMS.

Under the existing owner reservation, compare independent capture and
restored projections of schema, logical database contents, globals, roles
and extensions. Use normalized content digests, never a dump archive digest
as proof of restore. Measure the high watermark independently on the same
frozen CSMS generation. Feed export_witness the full validated export/v1
stream from zero for each restored source, including an empty final page
for a source with no events. A final nonempty page must set more to false.
Verify the restored witnesses with verify_roundtrip and bind them to the
reviewed generation before forwarding them to Reports.

The event digest starts with UTF-8 ocpp-events-v1, newline, lowercase
SHA-256 hex of the UTF-8 source ID, newline. Append each immutable event
as compact sorted-key UTF-8 JSON with unescaped Unicode and one newline.
IDs may skip values. Mutable transaction and energy projections require
separate owner checks. Never treat this witness as a database backup.
No live export, PostgreSQL commands, or service actions run here.
