#!/usr/bin/env bash
set -euo pipefail
APP_ROOT="${1:-/opt/fingerprint-doorbell}"
SERVICE_NAME="${2:-fingerprint-doorbell}"
# Optionale LAN-IP fuer das TLS-Zertifikat (sonst nur nexusentry.local)
LAN_ADDRESS="${3:-${NEXUS_LAN_ADDRESS:-}}"
APP_USER="${SUDO_USER:-pi}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RELEASE_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
apt-get update
apt-get install -y python3-venv python3-pip python3-dev python3-setuptools build-essential swig git curl ca-certificates python3-libcamera python3-kms++ python3-prctl python3-picamera2 python3-numpy python3-pygame python3-serial libatlas-base-dev ffmpeg libopenjp2-7 caddy
GO2RTC_VERSION="1.9.14"
case "$(uname -m)" in
  aarch64) GO2RTC_ARCH="arm64"; GO2RTC_SHA256="359fabade8a7a51e81a55fe6df6b0ef81764a5e1d63179577534eaaa71904b50" ;;
  armv7l) GO2RTC_ARCH="arm"; GO2RTC_SHA256="4d7e1639af5a2722a28e864468fd8099b3c1682565446c798bf9e3b38fde12e4" ;;
  armv6l) GO2RTC_ARCH="armv6"; GO2RTC_SHA256="4dc20370556b29f3a90f4c7a09dcd95472c8f74cca56d4d1fb91f32bdd15174c" ;;
  x86_64) GO2RTC_ARCH="amd64"; GO2RTC_SHA256="32d616af226bd731678ffde328b94cfb94e30339bfefc469cfb76323144615a6" ;;
  *) echo "Nicht unterstützte go2rtc-Architektur: $(uname -m)" >&2; exit 1 ;;
esac
GO2RTC_DOWNLOAD="$(mktemp)"
curl -fsSL "https://github.com/AlexxIT/go2rtc/releases/download/v${GO2RTC_VERSION}/go2rtc_linux_${GO2RTC_ARCH}" -o "$GO2RTC_DOWNLOAD"
echo "${GO2RTC_SHA256}  ${GO2RTC_DOWNLOAD}" | sha256sum -c -
install -m 0755 "$GO2RTC_DOWNLOAD" /usr/local/bin/go2rtc
rm -f "$GO2RTC_DOWNLOAD"
python3 -m venv --system-site-packages "$APP_ROOT/venv"
"$APP_ROOT/venv/bin/pip" install --upgrade pip
if ! ldconfig -p | grep -q 'liblgpio'; then
  LGPIO_BUILD_DIR="$(mktemp -d)"
  git clone --depth 1 https://github.com/joan2937/lg.git "$LGPIO_BUILD_DIR/lg"
  make -C "$LGPIO_BUILD_DIR/lg"
  make -C "$LGPIO_BUILD_DIR/lg" install
  ldconfig
  rm -rf "$LGPIO_BUILD_DIR"
fi
"$APP_ROOT/venv/bin/pip" install -r "$RELEASE_DIR/requirements.txt"
"$APP_ROOT/venv/bin/pip" install --no-deps rpi-lgpio
install -d -o "$APP_USER" -g "$APP_USER" "$APP_ROOT/shared" "$APP_ROOT/releases"
for file in config.json mqttConfig.json fingerList.json auth.json; do
  if [[ -f "$RELEASE_DIR/$file" && ! -e "$APP_ROOT/shared/$file" ]]; then mv "$RELEASE_DIR/$file" "$APP_ROOT/shared/$file"; fi
  ln -sfn "$APP_ROOT/shared/$file" "$RELEASE_DIR/$file"
done
sed -e "s|@@APP_ROOT@@|$APP_ROOT|g" -e "s|@@APP_USER@@|$APP_USER|g" "$RELEASE_DIR/deploy/fingerprint-doorbell.service" > "/etc/systemd/system/$SERVICE_NAME.service"
sed -e "s|@@APP_ROOT@@|$APP_ROOT|g" -e "s|@@APP_USER@@|$APP_USER|g" -e "s|@@SERVICE_NAME@@|$SERVICE_NAME|g" "$RELEASE_DIR/deploy/fingerprint-doorbell-media.service" > "/etc/systemd/system/$SERVICE_NAME-media.service"
install -d "/etc/systemd/system/$SERVICE_NAME.service.d" "/etc/systemd/system/$SERVICE_NAME-media.service.d"
install -m 0644 "$RELEASE_DIR/deploy/fingerprint-doorbell-hardening.conf" "/etc/systemd/system/$SERVICE_NAME.service.d/override.conf"
install -m 0644 "$RELEASE_DIR/deploy/fingerprint-doorbell-media-hardening.conf" "/etc/systemd/system/$SERVICE_NAME-media.service.d/override.conf"
sed -e "s|@@APP_USER@@|$APP_USER|g" -e "s|@@SERVICE_NAME@@|$SERVICE_NAME|g" "$RELEASE_DIR/deploy/polkit/50-nexusentry.rules" > /etc/polkit-1/rules.d/50-nexusentry.rules
chmod 0644 /etc/polkit-1/rules.d/50-nexusentry.rules
sed -e "s|@@APP_ROOT@@|$APP_ROOT|g" "$RELEASE_DIR/deploy/go2rtc.yaml" > "$APP_ROOT/shared/go2rtc.yaml"
chown "$APP_USER:$APP_USER" "$APP_ROOT/shared/go2rtc.yaml"
CADDY_TMP="$(mktemp -d)"
bash "$RELEASE_DIR/deploy/render-caddyfile.sh" "$RELEASE_DIR/deploy/Caddyfile" "$LAN_ADDRESS" > "$CADDY_TMP/Caddyfile"
caddy validate --adapter caddyfile --config "$CADDY_TMP/Caddyfile"
install -m 0644 "$CADDY_TMP/Caddyfile" /etc/caddy/Caddyfile
rm -rf "$CADDY_TMP"
usermod -aG dialout,gpio,video,audio "$APP_USER"
systemctl daemon-reload
systemctl enable "$SERVICE_NAME"
systemctl enable "$SERVICE_NAME-media"
systemctl enable caddy
echo "Installation abgeschlossen. Ein Neustart des Raspberry Pi wird wegen der neuen Gruppenmitgliedschaften empfohlen."