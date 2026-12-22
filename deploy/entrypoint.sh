#!/bin/sh
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-10}"
UMASK="${UMASK:-022}"

umask "$UMASK"

mkdir -p "${AUDIOHUB_CONFIG_DIR:-/app/config}" "${AUDIOHUB_DATA_DIR:-/app/data}/trials"

if [ "$(id -u)" = "0" ]; then
  chown -R "${PUID}:${PGID}" "${AUDIOHUB_CONFIG_DIR:-/app/config}" "${AUDIOHUB_DATA_DIR:-/app/data}" 2>/dev/null || true
  if [ -n "${AUDIOHUB_MEDIA_ROOT:-}" ] && [ -d "${AUDIOHUB_MEDIA_ROOT}" ]; then
    mkdir -p "${AUDIOHUB_MEDIA_ROOT}/听书下载暂存" "${AUDIOHUB_MEDIA_ROOT}/听书" 2>/dev/null || true
    chown -R "${PUID}:${PGID}" "${AUDIOHUB_MEDIA_ROOT}/听书下载暂存" 2>/dev/null || true
  fi
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi

exec "$@"
