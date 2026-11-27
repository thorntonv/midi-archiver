#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this installer as root." >&2
  exit 1
fi

SOURCE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
INSTALL_DIR=/opt/midi-archiver
CONFIG_DIR=/etc/midi-archiver
DATA_DIR=/var/lib/midi-archiver
WEB_PASSWORD_FILE="$CONFIG_DIR/web-password"
RCLONE_PASSWORD_FILE="$CONFIG_DIR/rclone-config-pass"

apt-get update
apt-get install -y \
  python3 python3-venv python3-dev build-essential libasound2-dev \
  fluidsynth fluid-soundfont-gm rclone avahi-daemon

if ! getent group midi-archiver >/dev/null; then
  groupadd --system midi-archiver
fi
if ! id midi-archiver >/dev/null 2>&1; then
  useradd --system --gid midi-archiver --groups audio \
    --home-dir "$DATA_DIR" --shell /usr/sbin/nologin midi-archiver
fi

install -d -o root -g root -m 0755 "$INSTALL_DIR"
install -d -o root -g midi-archiver -m 0750 "$CONFIG_DIR"
install -d -o midi-archiver -g midi-archiver -m 0750 "$DATA_DIR"
install -d -o midi-archiver -g midi-archiver -m 0750 \
  "$DATA_DIR/journal" \
  "$DATA_DIR/catalog" \
  "$DATA_DIR/exports" \
  "$DATA_DIR/exports/midi" \
  "$DATA_DIR/exports/audio" \
  "$DATA_DIR/snapshots" \
  "$DATA_DIR/status"

python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip
"$INSTALL_DIR/venv/bin/pip" install "$SOURCE_DIR"

if [ ! -e "$CONFIG_DIR/config.toml" ]; then
  install -o root -g midi-archiver -m 0640 \
    "$SOURCE_DIR/config.example.toml" "$CONFIG_DIR/config.toml"
fi

if [ ! -e "$WEB_PASSWORD_FILE" ]; then
  WEB_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  printf '%s\n' "$WEB_PASSWORD" | install -o root -g midi-archiver -m 0640 \
    /dev/stdin "$WEB_PASSWORD_FILE"
fi
if [ ! -e "$RCLONE_PASSWORD_FILE" ]; then
  install -o root -g root -m 0600 /dev/null "$RCLONE_PASSWORD_FILE"
fi
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0755 "$SOURCE_DIR/deploy/rclone-password.sh" \
  /usr/local/libexec/midi-archiver-rclone-password

install -o root -g root -m 0644 "$SOURCE_DIR"/deploy/systemd/* \
  /etc/systemd/system/

systemctl daemon-reload
systemctl enable --now \
  midi-archiver-recorder.service \
  midi-archiver-web.service \
  midi-archiver-index.timer \
  midi-archiver-backup.timer \
  midi-archiver-verify.timer
systemctl restart \
  midi-archiver-recorder.service \
  midi-archiver-web.service

echo "MIDI Archiver installed. Review $CONFIG_DIR/config.toml and README.md."
echo "Web username: midi"
echo "Web password: $(cat "$WEB_PASSWORD_FILE")"
