#!/usr/bin/env bash
set -euo pipefail
APP_ROOT="${1:-/opt/fingerprint-doorbell}"
SERVICE_NAME="${2:-fingerprint-doorbell}"
CURRENT="$(readlink -f "$APP_ROOT/current" 2>/dev/null || true)"
PREVIOUS="$(find "$APP_ROOT/releases" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %p\n' | sort -nr | awk -v current="$CURRENT" '$2 != current { print $2; exit }')"
if [[ -z "$PREVIOUS" ]]; then echo "Kein vorheriges Release fÃ¼r ein Rollback gefunden." >&2; exit 1; fi
for file in config.json mqttConfig.json fingerList.json; do
  ln -sfn "$APP_ROOT/shared/$file" "$PREVIOUS/$file"
done
ln -sfn "$PREVIOUS" "$APP_ROOT/current"
systemctl restart "$SERVICE_NAME" "$SERVICE_NAME-media"
systemctl --no-pager --full status "$SERVICE_NAME" "$SERVICE_NAME-media"
echo "Rollback aktiv: $(basename "$PREVIOUS")"
