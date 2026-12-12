#!/usr/bin/env bash
set -euo pipefail

MODULE_PATH="${1:-./tsulab.ko}"
EXPECTED_RE='^Seconds until session: [0-9]+$'

if [ "$(id -u)" -ne 0 ]; then
    echo "FAIL: run this script as root (sudo bash verify.sh)" >&2
    exit 1
fi

if [ ! -f "$MODULE_PATH" ]; then
    echo "FAIL: module not found: $MODULE_PATH" >&2
    exit 1
fi

if lsmod | grep '^tsulab ' >/dev/null; then
    echo "FAIL: tsulab is already loaded; unload it before running the test" >&2
    exit 1
fi

if [ -e /proc/tsulab ]; then
    echo "FAIL: /proc/tsulab already exists before the test" >&2
    exit 1
fi

strip_ts() {
    sed -E 's/^\[[^]]*\][[:space:]]*//'
}

cleanup() {
    rmmod tsulab 2>/dev/null || true
}

check_proc_content() {
    local content="$1"
    local expected="$2"

    if [ "$content" != "$expected" ]; then
        echo "FAIL: unexpected /proc/tsulab content" >&2
        printf '%s\n' "$content" >&2
        return 1
    fi
}

dmesg -C
if ! insmod "$MODULE_PATH"; then
    echo "FAIL: insmod failed" >&2
    exit 1
fi
trap cleanup EXIT
sleep 1

load_dmesg="$(dmesg | strip_ts)"
welcome_count="$(printf '%s\n' "$load_dmesg" | grep -Fxc "Welcome to the Tomsk State University" || true)"
if [ "$welcome_count" -ne 1 ]; then
    echo "FAIL: welcome message must appear exactly once in dmesg" >&2
    printf '%s\n' "$load_dmesg" >&2
    exit 1
fi

unexpected="$(printf '%s\n' "$load_dmesg" | grep -Fvx "Welcome to the Tomsk State University" | grep -Ev '^(tsulab: loading out-of-tree module taints kernel\.|tsulab: module verification failed:.*)$' || true)"
if [ -n "$unexpected" ]; then
    echo "FAIL: unexpected load-time messages in dmesg" >&2
    printf '%s\n' "$unexpected" >&2
    exit 1
fi

if [ ! -e /proc/tsulab ]; then
    echo "FAIL: /proc/tsulab does not exist" >&2
    exit 1
fi

mode="$(stat -c '%a' /proc/tsulab)"
if [ "$mode" != "444" ]; then
    echo "FAIL: /proc/tsulab mode is $mode, expected 444" >&2
    exit 1
fi

proc_content="$(cat /proc/tsulab)"
if ! printf '%s\n' "$proc_content" | grep -E "$EXPECTED_RE" >/dev/null; then
    echo "FAIL: /proc/tsulab must contain 'Seconds until session: <number>'" >&2
    printf '%s\n' "$proc_content" >&2
    exit 1
fi

if [ "$(printf '%s\n' "$proc_content" | wc -l)" -ne 1 ]; then
    echo "FAIL: /proc/tsulab must contain exactly one line" >&2
    printf '%s\n' "$proc_content" >&2
    exit 1
fi

if [ "$(printf '%s\n' "$proc_content" | grep -cE "$EXPECTED_RE")" -ne 1 ]; then
    echo "FAIL: /proc/tsulab must contain exactly one countdown line" >&2
    printf '%s\n' "$proc_content" >&2
    exit 1
fi

if ! lsmod | grep '^tsulab ' >/dev/null; then
    echo "FAIL: tsulab is not listed in lsmod" >&2
    exit 1
fi

echo "--- /proc/tsulab ---"
printf '%s\n' "$proc_content"
echo "--------------------"

dmesg -C
if ! rmmod tsulab; then
    echo "FAIL: rmmod tsulab failed" >&2
    exit 1
fi
trap - EXIT
sleep 1

unload_dmesg="$(dmesg | strip_ts)"
if [ "$unload_dmesg" != "Tomsk State University forever!" ]; then
    echo "FAIL: unload-time dmesg must contain only the farewell line" >&2
    printf '%s\n' "$unload_dmesg" >&2
    exit 1
fi

if [ -e /proc/tsulab ]; then
    echo "FAIL: /proc/tsulab still exists after rmmod" >&2
    exit 1
fi

dmesg -C
if ! insmod "$MODULE_PATH" session_start=1; then
    echo "FAIL: insmod with session_start=1 failed" >&2
    exit 1
fi
trap cleanup EXIT
sleep 1

proc_content="$(cat /proc/tsulab)"
check_proc_content "$proc_content" "Seconds until session: 0"

dmesg -C
if ! rmmod tsulab; then
    echo "FAIL: rmmod tsulab failed during the clamp test" >&2
    exit 1
fi
trap - EXIT

if [ -e /proc/tsulab ]; then
    echo "FAIL: /proc/tsulab still exists after the clamp test" >&2
    exit 1
fi

echo "PAST_SESSION_TEST_OK"
echo "ALL CHECKS PASSED"
