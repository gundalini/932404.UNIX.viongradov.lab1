#!/bin/sh
set -eu

DATA_DIR=${DATA_DIR:-/data}
LOCK_FILE=$DATA_DIR/.lock
ID=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
seq=1
current=

cleanup() {
    if [ -n "$current" ]; then
        rm -f "$current" || :
    fi
    exit 0
}

trap cleanup INT TERM

pad3() {
    case "${#1}" in
        1) name="00$1" ;;
        2) name="0$1" ;;
        *) name=$1 ;;
    esac
}

exec 9>>"$LOCK_FILE"

while :; do
    flock 9
    i=1
    pad3 "$i"
    while [ -e "$DATA_DIR/$name" ]; do
        i=$((i + 1))
        pad3 "$i"
    done
    current=$DATA_DIR/$name
    printf '%s %s\n' "$ID" "$seq" > "$current"
    flock -u 9
    seq=$((seq + 1))
    sleep 1
    rm -f "$current" || :
    current=
    sleep 1
done
