#!/bin/sh
set -eu

exec /bin/cat "$CREDENTIALS_DIRECTORY/rclone_config_pass"
