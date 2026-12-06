#!/bin/sh
set -eu

DATA_DIR="${DATA_DIR:-/data}"
mkdir -p "$DATA_DIR"

if [ "$(id -u)" -eq 0 ]; then
  chown -R app:app "$DATA_DIR"
  exec setpriv --reuid=1000 --regid=1000 --clear-groups -- "$@"
fi

exec "$@"
