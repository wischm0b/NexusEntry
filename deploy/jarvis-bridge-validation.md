# Installation and validation, 2026-10-13

Active Pi release: `/opt/fingerprint-doorbell/releases/20261013-jarvis-bridge`.
Private backup: `/opt/fingerprint-doorbell/shared/jarvis-bridge-backup-20261013`.
Includes previous release pointer, prior Caddyfile and available identity/auth
configuration. No changes to Jarvis host/files or account policies from this task.

- 130 Python regression tests passed on the actual Pi runtime.
- ioBroker watchdog regression tests passed; app.js syntax checked.
- Caddy configuration validated before activation.
- CA-verified HTTPS on Pi443 `/api/status`: anonymous401.
- CA-verified HTTPS on Pi8443 `/api/ws?src=doorbell` and `/api/streams`: anonymous401.
- Anonymous settings page redirects to account pairing; no anonymous controls.
- `/api/health` reports application healthy and MQTT true; no automatic service restarts.
- Nexus-to-Jarvis pinned HTTPS consume rejects a dummy grant with
  `Invalid bridge grant` after the Jarvis implementation was installed.
- Valid identities/CSRF/rights/prefix/frame policy verified with isolated HTTP
  integration fixtures, including door permission bypass via relay hardware test.
- Real camera isolated check: ring-to-preview 24.3ms, accepted call preserved,
  stale hangup rejected, call duration limit frees state. No GPIO/MQTT/push actions.

Browser positive end-to-end test was unavailable: this task's in-app browser
reported `ERR_BLOCKED_BY_CLIENT` when opening the Jarvis hostname. Thus actual
logged-in tablet/native rendering and WebRTC upgrade must still be checked by
the coordinating Jarvis task/user. Do not describe the fixture test as a real
authenticated browser test. Upstream media frame-ancestors must be replaced by
Jarvis with `'self'` for its authenticated media responses, per contract.
