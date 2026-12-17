# Optional Jarvis Accounts

This integration is deliberately parallel to the existing local web authentication. It does not disable old clients or modify MQTT/media configuration.

1. Enable the separate HTTPS account service in Jarvis Push.
2. Put `jarvis_identity.json` in the persistent shared directory. Copy `jarvis_identity.example.json`, set `enabled` to `true`, the HTTPS server origin and the verified certificate SHA-256 fingerprint. A missing configuration leaves legacy behavior unchanged. An empty fingerprint requires a certificate trusted by the OS; an explicit fingerprint pins ONLY this connection.
3. Link the configuration into the current release, as the deployment script does for other persistent configurations.
4. In Jarvis Accounts, create an ioBroker user and grant separate NexusEntry camera, door and administration permissions.
5. Generate a one-use **NexusEntry** pairing code. Open `https://nexusentry.local/account.html` in the desired browser and pair it. Pairing is per browser and HTTPS hostname.

Device credentials live in a Secure / HttpOnly / SameSite=Strict cookie. Each authenticated NexusEntry request revalidates the device against Jarvis; a revoked/invalid credential fails closed and does not silently return to legacy mode. POST requests additionally use a per-session CSRF token. Jarvis device credentials cannot be used for NexusEntry, and NexusEntry credentials cannot call Jarvis state commands.

The account service must remain reachable from the Pi. Its unavailability blocks authenticated requests but does not disable legacy clients during migration. The existing local authentication remains independent. Administrative capabilities do not automatically grant door opening to non-administrator users: the door permission is explicit.

Existing MQTT call-command authorization still uses its current recipient list. During migration, preserve recipient names as administrator-approved legacy aliases on paired Jarvis devices. Jarvis generates device-bound notification action grants and records the actual ioBroker user ID separately; the matching legacy alias is used for the existing call protocol. Do not replace that recipient list with group selectors yet.

While legacy access remains enabled, it is still a bypass of account permissions. This is a preparation phase, not complete access lockdown. Closing legacy access and migrating MQTT call identities require a separate, tested cutover.

The production configuration is ignored by Git and excluded from release archives. `deploy/deploy.ps1` links it from the shared directory, so later releases preserve it. Do not store account bearer tokens or ioBroker passwords in this configuration.
