# Reliable call images and call alerting, 2026-10-21

Pi release: `/opt/fingerprint-doorbell/releases/20261021-call-images`.
Rollback pointer: `/opt/fingerprint-doorbell/shared/call-images-backup-20261021/previous-release.txt`.
Preserves latest R503/fingerprint changes from the previous Oct18 release.

When the transient camera cache is empty, image capture now runs independently
of face inference, with at most three capture tasks. The preview is stored before
recognition is queued; a full recognition queue cannot discard that image.
Authenticated active preview requests may also use a freshly available cached
frame, avoiding a wait behind an older face-analysis job. No new phone calls or
GPIO actions are triggered by this path.

Klingelbilder are also retained under shared/call-previews, SHA256 filenames,
at most512 images and at most30 days, using the configured unknown-visitor
retention if shorter. Existing retained visitor records can supply older images.
This works without face recognition and survives a service restart. Deleting a
visitor event also removes its cached call image. Images remain authenticated
with nexusView; no public/token-bearing picture URL was introduced.

Jarvis account notification details now return a fixed protected image path only
for recipient-visible doorbellCall notifications. Arbitrary preview URLs in
notification data are ignored. The dialog displays the JPEG and retries a short
bounded interval if it is still arriving. Closing the dialog cancels retries.
The JS asset is cache-busted: `notification-details-55bf84ed0e0f.js`.
Jarvis live backup: `/opt/iobroker/iobroker-data/jarvis-push/visitor-image-backup-1792595433527`.
Local sources: ioBroker/jarvis-push/lib/jarvis.account-pages.js and
ioBroker/jarvis-design/parallel/notification-details.js, with dated backups.
Jarvis adapter was restarted and verified alive; modern.html now uses the new asset.

Android0.5.17/version96: incoming call notification uses FLAG_INSISTENT and a
call vibration cadence. New channel v4 imports previous channel importance,
sound and vibration-enabled settings. DND/silent/user-disabled vibration remain
respected. Answer/reject/end cancellation and notification timeout stop alerting;
expired incoming pushes are ignored, lifetime is capped at90s (normal server
expiry is used if sooner). Existing active-call cancellation remains unchanged.
https://developer.android.com/reference/android/app/Notification#FLAG_INSISTENT
Android's implementation also repeats the vibration waveform for this flag:
https://android.googlesource.com/platform/frameworks/base/+/refs/heads/android11-security-release/services/core/java/com/android/server/notification/NotificationManagerService.java

Validation:137 Pi regression tests,47 Jarvis account/notification/bridge tests on
actual ioBroker dependencies,72 Android unit tests, signed release APK built.
Live isolated real-camera preview43ms; repeat ring keeps accepted call and duration
limit still frees it. Production anonymous camera/admin requests remain401 and
MQTT health true. No ADB device: physical phone vibration and authenticated user
dialog rendering still require checking after installing APK/reloading Jarvis.
