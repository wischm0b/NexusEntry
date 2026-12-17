#!/usr/bin/env bash
set -euo pipefail

APP_USER="${1:?Linux-Benutzer als erstes Argument angeben}"
BOOT_CONFIG=/boot/firmware/config.txt
BOOT_CMDLINE=/boot/firmware/cmdline.txt

append_once() {
  local line="$1"
  grep -Fxq "$line" "$BOOT_CONFIG" || printf '\n%s\n' "$line" >> "$BOOT_CONFIG"
}

# Hardware configuration used by NexusEntry on the Raspberry Pi Zero 2 W.
append_once "camera_auto_detect=1"
append_once "enable_uart=1"
append_once "dtoverlay=googlevoicehat-soundcard"
append_once "dtoverlay=audremap,pins_12_13"

# Keep UART for the R503, but never attach a login console to it.
if [[ -f "$BOOT_CMDLINE" ]]; then
  sed -Ei 's/(^| )console=(serial0|ttyAMA0|ttyS0),[0-9]+//g; s/  +/ /g; s/^ //; s/ $//' "$BOOT_CMDLINE"
fi

cat > /etc/sysctl.d/90-nexusentry-low-resource.conf <<'EOF'
vm.swappiness=10
vm.vfs_cache_pressure=50
EOF

install -d /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/90-nexusentry-size.conf <<'EOF'
[Journal]
SystemMaxUse=64M
RuntimeMaxUse=32M
EOF

# Services not needed by this headless door station.
systemctl mask bluetooth.service hciuart.service ModemManager.service triggerhappy.service rpi-display-backlight.service udisks2.service 2>/dev/null || true
rfkill block bluetooth 2>/dev/null || true

usermod -aG dialout,gpio,video,audio "$APP_USER"
systemctl enable ssh NetworkManager avahi-daemon
sysctl --system >/dev/null

