# Jarvis bridge contract

How Jarvis proxies the NexusEntry web interface and media.

## Endpoints

- External prefixes: `/jarvis-push/nexusentry/` (web) and `/jarvis-push/nexusentry/media/`.
- Upstreams: NexusEntry on port 443 (web) and 8443 (media), both with Caddy's private CA
  (`deploy/nexus-upstream.crt`). Always verify the certificate; no private key is shared.
- Pages and URLs are already prefix-aware; do not add the prefix twice. Start at `index.html`.

## Grants

- For every request Jarvis revalidates the user and permissions, then creates a grant:
  random, 43 characters, single use, valid 15 s, RAM only, bound to the exact method,
  path and query. It is sent only in `X-Jarvis-Bridge-Grant`.
- Strip browser cookies, bearer tokens and all identity or forwarding headers.
- NexusEntry consumes the grant via pinned HTTPS:
  `POST /api/accounts/nexus-bridge/consume` with `{grant, method, path}` and receives
  `{user: {id, username, administrator, policy}, csrfToken}`. Any failure is HTTP 401;
  there is no fallback to anonymous access.
- POST requests need the exact trusted origin and a matching `X-CSRF-Token` or `_csrf`.
- Never put tokens or grants in URLs, pages, logs or storage. Discard upstream `Set-Cookie`.

## Permissions

| Permission | Grants |
| --- | --- |
| `nexusView` | Camera, status, calls |
| `nexusOpenDoor` | `/open` (required even for managers) |
| `nexusManage` | Fingerprints, visitors, configuration |

Administrators have all permissions. `/api/health` stays public and minimal.

## Media

- Allowed: GET `/webrtc.html`, `/video-stream.js`, `/video-rtc.js`, `/api/ws`,
  `/api/webrtc`, `/api/frame.jpeg`; POST `/api/webrtc`.
- Query: exactly one `src` (the configured stream or its `_talk` variant) and optionally
  one `media` with `video`, `audio`, `microphone`. Nothing else is forwarded.
- Caddy's `forward_auth` validates the grant against the original method and URI.
- Jarvis replaces `frame-ancestors` with `'self'` on authenticated media responses.
- WebSocket upgrades need a fresh grant. Revalidate open connections every 30 s and close
  them on logout or revocation. Limit concurrent streams, idle time and size.

## Rollback

Restore the previous release and Caddyfile. Do not disable Jarvis identity to regain
anonymous access.
