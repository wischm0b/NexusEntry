# NexusEntry in Jarvis

External prefix: `/jarvis-push/nexusentry/`; media prefix: `/jarvis-push/nexusentry/media/`.
NexusEntry web upstream: `https://192.0.2.10:443`. Media upstream: port 8443.
Both use Caddy's private CA. Public CA: `deploy/nexus-upstream.crt` (also
`/opt/fingerprint-doorbell/shared/caddy-root.crt` on the Pi). Verify the CA and
IP SAN `192.0.2.10` (verified on the installed certificate).
Never disable certificate checking. No private key is shared.

For every request Jarvis revalidates its browser/native principal and permissions.
It creates a random URL-safe 43-character grant, valid 15 seconds, single use,
RAM only, bounded to 1000 entries, bound to exact original upstream HTTP method
and path including query. Send it only in `X-Jarvis-Bridge-Grant`. Strip browser
cookies, bearer and all identity/grant/forwarding headers; set the grant yourself.

NexusEntry consumes it over its configured pinned HTTPS Jarvis account server:
`POST /api/accounts/nexus-bridge/consume` with `{grant, method, path}`.
Successful response: `{user: {id, username, administrator, policy}, csrfToken}`.
CSRF is stable per current authenticated Jarvis session/device; URL-safe43 or
HMAC-SHA256 hex64. Consume must revalidate account/device revocation, delete the
grant before returning and reject incorrect path/method/replay/expiry. No account
token is returned. Failure is HTTP401; no fallback to local/anonymous identity.

Proxy POST requests require exact trusted HTTPS Origin and `X-CSRF-Token` or
URL-encoded `_csrf` matching the current principal. NexusEntry checks the same
CSRF independently. No tokens/grants in URLs, pages, logs or durable storage.
Proxy never creates a Nexus browser cookie; discard upstream Set-Cookie.

HTML, app.js, response URLs and Location are already prefix-aware on NexusEntry;
do not prepend the prefix twice. Start at `index.html`: view-only users redirect
to `video.html`, managers see fingerprints/configuration. Only grant-authenticated
responses allow SAMEORIGIN framing. Direct pages remain DENY. Browser sandbox
allow-forms/allow-scripts/allow-same-origin, no top navigation. Native gateway must
forward these prefix GET/POST requests and the media websocket to authenticated
Jarvis backend. Never forward arbitrary Nexus or go2rtc destinations.

Rights: `nexusView` grants camera/status/call; `/open` POST requires
`nexusOpenDoor` (even for managers). Fingerprints, visitor records and configuration
require `nexusManage`; administrators have all. View-only SSE receives call events
only, no fingerprint names/logs. `/api/health` stays minimal public liveness for
the existing watchdog; local-only amplifier control remains loopback-only.

Media allowlist: GET `/webrtc.html`, `/video-stream.js`, `/video-rtc.js`;
GET `/api/ws`, `/api/webrtc`, `/api/frame.jpeg`; POST `/api/webrtc`.
The API query must have exactly one `src=doorbell` or `src=doorbell_talk`
(actual configured mediaStreamName replaces doorbell). No `/api`, `/api/streams`,
Only API query keys `src` and optional single `media` are allowed; media tracks
are video/audio/microphone, never browser camera/display capture.
stream mutation, arbitrary exec sources or camera/admin settings. Caddy's media
forward_auth overwrites `X-Nexus-Media-Auth: 1` and supplies the original
`X-Forwarded-Method`/`X-Forwarded-Uri`; Nexus consumes the grant against those,
not the auth subrequest's `/api/auth/verify` path. Jarvis signs the original
media path after stripping the external media prefix, including query.

WebRTC player uses relative `api/ws` and therefore stays under media prefix.
On authenticated media proxy responses Jarvis must replace the upstream
frame-ancestors policy with `frame-ancestors 'self'` for its own origin. Keep all
other protective headers. Direct media permits only NexusEntry's own web origins.
Jarvis must authenticate websocket upgrade and mint a new grant for its GET
upstream handshake. Only the authorized media websocket path/source is forwarded;
client headers cannot select upstream. Check current principal/revocation every
30 seconds and close on failure, plus close on logout/device revocation. SSE
connections expire at 30 seconds and reconnect through fresh principal checks.
Bound simultaneous streams and enforce idle/size/time limits. Grants authenticate
handshakes; expiry alone does not revoke a still-open media transport.

Rollback: restore previous release and backed-up Caddyfile; do not disable Jarvis
identity to restore anonymous access. MQTT, doorbell, push and watchdog unaffected.
