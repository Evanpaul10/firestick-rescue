#!/usr/bin/env bash
# One command to set up and run FireStick Rescue.
#
#   ./run.sh              start the remote (normal)
#   ./run.sh --basic      if first-time setup sticks on the TV-volume screen
#
# It installs what it needs and asks for your password if required.
set -e

# Re-run ourselves with sudo if we aren't root.
if [ "$(id -u)" -ne 0 ]; then
  echo "Asking for your password so Bluetooth can be used..."
  exec sudo -- "$0" "$@"
fi

if ! dpkg -s python3-cryptography >/dev/null 2>&1 || ! command -v pip3 >/dev/null 2>&1; then
  echo "Installing dependencies (one time)..."
  apt-get update
  apt-get install -y python3-pip python3-cryptography
fi

DIR="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$DIR/firetv_remote.py" "$@"
