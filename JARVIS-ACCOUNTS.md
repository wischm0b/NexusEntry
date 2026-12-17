# Optional Jarvis accounts

Account-based access through Jarvis runs in parallel to the local web login and
changes nothing until it is configured.

1. Enable the HTTPS account service in Jarvis Push.
2. Copy `jarvis_identity.example.json` to `jarvis_identity.json` in the shared directory.
   Set `enabled`, the server origin and, optionally, the certificate SHA-256 fingerprint
   to pin. `deploy.ps1` links the file into every release.
3. In Jarvis, create a user and grant the NexusEntry camera, door and admin permissions.
   Door opening is always a separate permission.
4. Create a one-time pairing code and pair the browser at `https://nexusentry.local/account.html`.

Device credentials are stored in a Secure, HttpOnly, SameSite=Strict cookie and are
revalidated against Jarvis on every request. Revoked credentials fail closed.
POST requests also require a CSRF token.

While legacy access stays enabled it bypasses account permissions. Turning it off
requires a separate, tested cutover. Never store tokens or passwords in the configuration.
