# Public release checklist

Private values (names, addresses, credentials) belong only in the ignored files
`config.json`, `mqttConfig.json`, `fingerList.json`, `auth.json`, `site.local.json`
and `.release-blocklist.local`.

Before pushing to GitHub:

1. Add personal names, hostnames and project-specific terms to `.release-blocklist.local`.
2. Run `python deploy/public-release-check.py` until it reports no findings.
3. Replace private IP addresses with TEST-NET examples (`192.0.2.0/24`).
4. Check `git status --short` and `git diff --cached` for configuration, key or image files.

The check does not replace reviewing the history. Secrets that were ever committed
must be revoked.
