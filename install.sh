#!/usr/bin/env bash
# Convenience installer for Fire TV Pi Remote.
# Installs dependencies and prints how to run the tool.
set -e

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo:  sudo ./install.sh"
  exit 1
fi

echo "Installing dependencies..."
apt-get update
apt-get install -y python3-pip python3-cryptography

DIR="$(cd "$(dirname "$0")" && pwd)"
echo
echo "Done. To start the remote:"
echo "    sudo python3 \"$DIR/firetv_remote.py\""
echo
echo "If first-time setup gets stuck on the TV-volume screen:"
echo "    sudo python3 \"$DIR/firetv_remote.py\" --basic --new"
