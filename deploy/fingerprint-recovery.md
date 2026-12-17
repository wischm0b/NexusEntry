# Fingerprint sensor diagnostics

## Manual soft reset

Settings → Expert mode → Hardware tests → Fingerprint sensor → **R503 soft reset**.
The reset re-checks the handshake, system parameters and template list. No templates
are deleted.

## Passive monitoring

A background check runs every 5 seconds (paused during scans, enrollment and tests)
and reports:

- three consecutive failed sensor checks,
- the ring active for 30 s while reporting no finger,
- at least three scan errors within 60 s (unknown fingers do not count),
- a sensor operation busy for more than 180 s.

The status is available in `/api/diagnostics` under `fingerprint.health` and as retained
JSON on `<root>/health/fingerprint`. It is a hint, not a diagnosis: moisture, wiring and
hardware faults cannot be told apart. There is no automatic countermeasure.

`iobroker-fingerprint-alerts.js` forwards alerts to a Jarvis push recipient, with one
message per fault type every 30 minutes at most.
