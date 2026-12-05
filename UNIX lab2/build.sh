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
docker build -t "$IMAGE" .
