# Connection watchdog and power reset

## On the Pi

- MQTT uses a 20 s keepalive and a retained last will `offline`.
- Every 20 s the app sends a random probe that an ioBroker script must echo back on
  `health/reply`. Only then are `availability=online` and `health/heartbeat` published.
- Commands run in a bounded worker queue; commands older than 30 s are dropped so a
  late door command is never executed.
- systemd restarts the service if the main loop hangs, or if the MQTT round trip fails
  for three minutes while the broker is reachable. The local doorbell keeps working
  when the broker is down.
- `GET /api/health` returns only a minimal liveness status without login.

## ioBroker watchdog

Paste `iobroker-nexusentry-watchdog.js` as one regular JavaScript script. Its states live
under `0_userdata.0.NexusEntryRecovery`. Adjust the relay states, Pi URL, MQTT root and
push recipient in `CFG` at the top of the script.

As a last resort the script power-cycles the Pi through a relay with a 5 s pulse.
All conditions must hold:

- 10 minutes since script start and at least one heartbeat received since then.
- No heartbeat for 3 minutes and HTTPS unreachable for 5 minutes (3+ failed checks).
- MQTT and relay adapters running, relay online and Pi power confirmed on.
- Enabled, last attempt at least 30 minutes ago, at most two attempts per 24 hours.

Set the Caddy root CA in `caPem` (certificate errors never trigger a reset). A
device-side timer on the relay is recommended so power returns even if ioBroker fails.

Jarvis push notifications are sent when a reset is triggered, when recovery fails after
10 minutes, and when restoring power fails. Set `testNotification=true` to test the push path.

## Tests

```bash
python -m unittest discover -s tests -v
node tests/test_iobroker_watchdog.cjs
```

The tests never switch a real relay.
