# NexusEntry

MQTT-enabled video doorbell for a Raspberry Pi with an R503 fingerprint sensor.
It rings, streams video and two-way audio over WebRTC, opens the door on a known
fingerprint and integrates with ioBroker and the NexusHome app (through the Jarvis ioBroker
adapter). It also works without NexusHome: see
[Using it without NexusHome](#using-it-without-nexushome).

## Features

- **Fingerprint access:** R503 enrollment with read-back verification of the stored slot.
- **Video calls:** go2rtc serves WebRTC video, audio and talk-back directly from the Pi.
  Call signalling runs over MQTT and NexusHome push; media never passes through ioBroker.
- **Visitor preview:** a snapshot is attached to each call before live video is available.
- **Optional local face recognition** (YuNet + SFace). Runs on demand only and has no
  access to the door opener.
- **Web interface** for settings, fingerprints, visitors, hardware tests and diagnostics.
- **Power-aware:** camera, encoder and amplifier run only while needed.

## Hardware

| Function | Physical pin | BCM GPIO |
| --- | --- | --- |
| Aux input 1 (active LOW, pull-up) | 11 | 17 |
| Aux input 2 (active LOW, pull-up) | 13 | 27 |
| Relay (house bell or door opener) | 22 | 25 |
| Speaker amplifier enable | 28 | 1 |
| IR LED enable (MT3608, active HIGH) | 37 | 26 |

Also required: Pi camera, R503 on the UART, VoiceHAT microphone and a PWM speaker.
Pins can be changed in the advanced settings of the web interface.

## Installation

Requirements on Windows: OpenSSH (`ssh`, `scp`) and `tar`.

1. Copy `site.example.json` to `site.local.json` and enter your Pi address, user, SSH key
   and Wi-Fi name. This file is never committed or deployed.
2. New SD card: run `NexusEntry-SD-Wiederherstellung.cmd`. It downloads and verifies
   Raspberry Pi OS Lite, writes the card and installs NexusEntry, go2rtc and Caddy on
   first boot.
3. Existing Pi:

   ```powershell
   .\deploy\deploy.ps1 -PiHost pi@192.0.2.10 -Install   # first installation
   .\deploy\deploy.ps1 -PiHost pi@192.0.2.10            # updates
   ```

The app is installed in `/opt/fingerprint-doorbell`. Every deployment is a separate
release; persistent configuration stays in `shared/`. Roll back with
`sudo /opt/fingerprint-doorbell/current/deploy/rollback.sh`.

Caddy provides HTTPS with a private CA (port 443 for the web interface, 8443 for go2rtc).
Clients must trust the Caddy root certificate. Use a VPN for access from outside the LAN.

## Using it without NexusHome

Everything except the NexusHome integration works on its own: fingerprint access,
door relay, MQTT, the web interface and live video. For ring notifications and calls
without NexusHome, leave **NexusHome-Nutzer** empty and set **Benachrichtigung beim Klingeln**
in the settings:

- **ntfy:** enter a topic URL such as `https://ntfy.sh/<long-random-topic>` (or your own
  ntfy server) and subscribe to it in the ntfy app. Optional: an access token for
  protected topics, and the visitor snapshot as attachment. The snapshot leaves your
  network, so it is off by default; use a self-hosted server if that matters.
- **Webhook:** NexusEntry POSTs a JSON body (`event`, `test`, `callId`, `reason`, `time`,
  `expiresAt`, `videoUrl`, `previewUrl`, optionally `snapshotJpegBase64`) with an optional
  `Authorization: Bearer` token. Use it for Home Assistant, Node-RED and similar.

Tapping the notification opens the camera page. For calls without NexusHome users it
shows **Annehmen**, **Sprechen** and **Auflegen**: video and door audio play in the
browser and **Sprechen** sends your microphone to the doorbell speaker. Talking needs
HTTPS with the trusted Caddy root certificate, because browsers only grant microphone
access to secure pages. Outside your LAN, use a VPN; the notification link points to
`NexusEntry-Basisadresse`.

The **Testanruf** button notifies without ringtone or house bell. Notifications are
sent in the background, so a slow server never delays the ring.

## MQTT

| Topic | Purpose |
| --- | --- |
| `<root>/settings/set` | Write one or more settings as JSON, optionally with a `requestId` |
| `<root>/settings/state` | All settings (retained), also per value under `state/<name>` |
| `<root>/settings/result` | `updated`, `unchanged` or `error` |
| `<root>/call/event` | Call state including the WebRTC `mediaUrl` |
| `<root>/call/command` | `answer`, `reject`, `end` or `openDoor` with `callId` and `user` |
| `<root>/door/openRequested` | Short `true` pulse when the door should open |
| `<root>/relay/command` | `pulse` triggers the relay in MQTT mode |
| `<root>/health/...` | Heartbeat and fingerprint sensor health |

Passwords and pairing codes are never published. Stale, duplicate or retained call
commands without the current call ID are ignored.

## Security

Web login and the read-only diagnostic console are disabled by default. Enable them with:

```bash
/opt/fingerprint-doorbell/venv/bin/python \
  /opt/fingerprint-doorbell/current/deploy/manage-auth.py configure --username admin --console
sudo systemctl restart fingerprint-doorbell caddy
```

Optional account-based access through Jarvis is described in [JARVIS-ACCOUNTS.md](JARVIS-ACCOUNTS.md).

## Tests

```bash
python -m unittest discover -s tests -v
node tests/test_iobroker_watchdog.cjs
```

## More documentation

- [Connection watchdog and power reset](deploy/connection-recovery.md)
- [Fingerprint sensor diagnostics](deploy/fingerprint-recovery.md)
- [Jarvis bridge contract](deploy/jarvis-bridge-contract.md)
- [Face recognition models and licenses](models/README.md)
- [Public release checklist](PUBLIC_RELEASE.md)
