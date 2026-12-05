#!/bin/sh
set -eu

case "$0" in
    */*) SCRIPT_DIR=${0%/*} ;;
    *) SCRIPT_DIR=. ;;
esac
[ -n "$SCRIPT_DIR" ] || SCRIPT_DIR=/
SCRIPT_DIR=$(CDPATH= cd "$SCRIPT_DIR" && pwd)
cd "$SCRIPT_DIR"

IMAGE=${IMAGE:-unix-lab2-concurrent}
VOLUME=${VOLUME:-unix-lab2-data}
LABEL=unix-lab2=1

stop_containers() {
    ids=$(docker ps -q --filter "label=$LABEL")
    if [ -n "$ids" ]; then
        docker stop $ids >/dev/null
    fi
}

case "${1:-}" in
    start)
        count=${2:-1}
        case "$count" in
            ''|*[!0-9]*)
                echo "usage: $0 start <count>" >&2
                exit 1
                ;;
        esac
        if [ "$count" -lt 1 ]; then
            echo "count must be at least 1" >&2
            exit 1
        fi
        docker volume create "$VOLUME" >/dev/null
        i=1
        while [ "$i" -le "$count" ]; do
            docker run -d --rm --label "$LABEL" -v "$VOLUME:/data" "$IMAGE" >/dev/null
            i=$((i + 1))
        done
        echo "started $count container(s)"
        ;;
    stop)
        stop_containers
        echo "stopped"
        ;;
    clean)
        stop_containers
        docker volume rm "$VOLUME" >/dev/null 2>&1 || true
        echo "cleaned"
        ;;
    *)
        echo "usage: $0 start <count>|stop|clean" >&2
        exit 1
        ;;
esac
