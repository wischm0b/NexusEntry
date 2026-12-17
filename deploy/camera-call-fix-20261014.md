# Visitor preview, call authentication and colour, 2026-10-14

Found: native incoming-call screen fetched preview directly from Pi with browser
cookies, while paired Jarvis credentials lived separately. Media/talk also bypassed
the authenticated gateway. A denied preview stopped retries without clearing its
loading label. Fixed the call activity to create its own account gateway, keep the
credential and pinned HTTPS entirely native, map only trusted Nexus call endpoints,
and use gateway cookies on loopback. Video, JPEG and talk websocket now use this
path. Microphone remains answer-only; local HTTP is accepted only at the exact
gateway origin, with pinned HTTPS upstream. No certificate bypass or new rights.
Unavailable preview clears the spinner and shows a message.

Android source backup:
`%USERPROFILE%/Documents/ioBroker/jarvis-push-android/call-auth-backup-20261014-144059`.
Only call activity/helper/tests/talk asset changed; parallel widget changes and app
version preserved. Built signed current 0.5.11 release (versionCode90). 61 Android
unit tests passed. Deliverable: `outputs/jarvis-push-0.5.11-camera-call-fix.apk`.
No ADB-connected device available: installation and physical incoming-call test
remain required on the user's phone. Do not claim live phone validation.

Camera was running saturation0 since the previous night; mode cache had not been
refreshed since September. Independent still probes could not acquire the sensor
held by the standby stream. Continuous rpicam txt metadata now travels through a
private file descriptor into bounded RAM metadata; no frame archive or competing
sensor instance. Probe samples fresh lux after IR is briefly paused for exposure
settling, then uses 20% hysteresis around the configured threshold. It repeats
every minute and defers during active calls. Supervisor applies mode changes to
its capture child while maintaining the go2rtc process/endpoint. Manual IR setting
continues to use the existing controller's restoration behavior.

The original H.264 stream did not report colour space/range. Raspberry Pi's 720p
pipeline uses Rec709; a copy-only H.264 bitstream filter now tags BT.709 primaries,
transfer/matrix and limited range, without decoding or video recompression.
No ad-hoc RGB/BGR swap or guessed colour-gain adjustments.
Source: https://github.com/raspberrypi/rpicam-apps/blob/main/core/rpicam_app.cpp
(ConfigureVideo) and https://github.com/raspberrypi/rpicam-apps/blob/main/output/output.cpp
(continuous metadata).

Active Pi release `/opt/fingerprint-doorbell/releases/20261014-camera-colour`;
previous release/cache backup `/opt/fingerprint-doorbell/shared/camera-colour-backup-20261014`.
134 Python tests passed. Live probe: daylight approx57,600lux, nightfalse,
saturation1, 1280x720, all BT.709 fields present, range tv. Mode cache updated again
on the next periodic check. Real-camera isolated call test: JPEG26ms, repeat ring
preserves accepted call, stale hangup rejected, duration limit frees state. MQTT
healthy. No phone call, push, relay or door opening triggered by these tests.

Remaining physical checks: phone after APK update, actual darkness/IR transition,
visual daylight colour comparison. NoIR sensors can still see ambient infrared;
colour tagging cannot substitute a physical IR-cut filter.
