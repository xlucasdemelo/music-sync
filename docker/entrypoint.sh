#!/bin/sh
# Run as the person who owns the music, not as root, so the files belong to them.
set -e
if [ "$(id -u)" = 0 ]; then
    uid="${PUID:-1000}" gid="${PGID:-1000}"
    chown -R "$uid:$gid" /data
    # Docker made this folder itself just now; one with anything in it is left alone
    if [ "$(stat -c %u /music)" = 0 ] && [ -z "$(ls -A /music)" ]; then chown "$uid:$gid" /music; fi
    export HOME=/data
    exec setpriv --reuid "$uid" --regid "$gid" --clear-groups music-sync "$@"
fi
exec music-sync "$@"
