#!/usr/bin/env bash
# Rendert die Caddyfile-Vorlage. Aufruf: render-caddyfile.sh VORLAGE [LAN_ADRESSE]
# Ohne Adresse bleibt nur https://nexusentry.local aktiv.
set -euo pipefail
template="$1"
address="${2:-}"
if [[ -n "$address" ]]; then
  if [[ ! "$address" =~ ^[A-Za-z0-9.:-]+$ ]]; then
    echo "Ungueltige LAN-Adresse: $address" >&2
    exit 1
  fi
  sed -e "s|@@LAN_ADDRESS@@|$address|g" "$template"
else
  sed -E -e 's#https://@@LAN_ADDRESS@@(:[0-9]+)?, ##g' -e 's# https://@@LAN_ADDRESS@@(:[0-9]+)?##g' "$template"
fi
