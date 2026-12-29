#!/bin/sh
# Run as the person who owns the music, not as root, so the files belong to them.
set -e
if [ "$(id -u)" = 0 ]; then
    uid="${PUID:-1000}" gid="${PGID:-1000}"
    chown -R "$uid:$gid" /data
    export HOME=/data
    exec setpriv --reuid "$uid" --regid "$gid" --clear-groups music-sync "$@"
fi
exec music-sync "$@"
