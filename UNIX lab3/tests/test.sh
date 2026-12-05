#!/bin/sh
set -eu

case "$0" in
    */*) SCRIPT_DIR=${0%/*} ;;
    *) SCRIPT_DIR=. ;;
esac
SCRIPT_DIR=$(CDPATH= cd "$SCRIPT_DIR/.." && pwd)
BIN=$SCRIPT_DIR/lab3

if [ ! -x "$BIN" ]; then
    echo "сначала соберите программу: make" >&2
    exit 1
fi

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/a" "$WORK/b/c"
printf 'одинаковый текст\n' > "$WORK/a/one.txt"
printf 'одинаковый текст\n' > "$WORK/b/two.txt"
printf 'одинаковый текст\n' > "$WORK/b/c/three.txt"
printf 'уникальный текст\n' > "$WORK/unique.txt"
: > "$WORK/empty1"
: > "$WORK/empty2"
ln -s "$WORK/a/one.txt" "$WORK/link-to-one"

"$BIN" "$WORK"

ino() {
    stat -c '%i' "$1"
}

check_same() {
    if [ "$(ino "$1")" != "$(ino "$2")" ]; then
        echo "FAIL: $1 и $2 должны быть одной жёсткой ссылкой" >&2
        exit 1
    fi
}

check_diff() {
    if [ "$(ino "$1")" = "$(ino "$2")" ]; then
        echo "FAIL: $1 и $2 не должны быть одной ссылкой" >&2
        exit 1
    fi
}

check_same "$WORK/a/one.txt" "$WORK/b/two.txt"
check_same "$WORK/a/one.txt" "$WORK/b/c/three.txt"
check_same "$WORK/empty1" "$WORK/empty2"
check_diff "$WORK/a/one.txt" "$WORK/unique.txt"

if [ ! -L "$WORK/link-to-one" ]; then
    echo "FAIL: симлинк был изменён" >&2
    exit 1
fi

if [ "$(cat "$WORK/b/two.txt")" != "одинаковый текст" ]; then
    echo "FAIL: содержимое файла потеряно" >&2
    exit 1
fi

echo "OK: жёсткие ссылки созданы корректно"
