# Optional one-way comparison

Disabled by default. No service, user, permission or configuration is
installed. In an approved isolated test only, set OCPP_SHADOW_STATION to
one exact station ID. Start the matching ocpp-blood P6.2 reader before
that station connects. An existing session is never forced to reconnect.
Each newly admitted matching connection makes one attempt. There is no
polling or retry loop. Remove the override for subsequent normal starts.

The separate reader owns /run/ocpp-blood-shadow/in (0620, ocpp-shadow,
group ocpp-shadow-feed). Only the approved writer should share this
group. Provide the reader with a protected byte-identical copy of the
classic rfid.csv via its systemd credential. Missing, invalid or changed
policy prevents a completed capture. Never log the stream, which includes
identifiers. Use local, trusted data directories only.

The publisher writes an RFID SHA-256 header, then newline-delimited
JSON arrays of sequence, station, inbound CALL and already-sent reply,
and finally END plus count. Limit one window to 600 seconds, 4096 pairs,
2 MiB and atomic 4096-byte writes. Only paired responses are observed.
Queue pressure, a missing reader or policy drift ends mirroring without
changing the charger response. A publisher completion only confirms
delivery to the pipe. Require a matching successful consumer summary.
No control messages or callback path are accepted from the reader.
