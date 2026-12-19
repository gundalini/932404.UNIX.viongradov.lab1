#!/usr/bin/env bash
set -euo pipefail

MODULE_PATH="${1:-./tsulab.ko}"
MODULE_NAME="tsulab"
DEVICE_NAME="tsulab"
DEV="/dev/${DEVICE_NAME}"
SYSFS="/sys/block/${DEVICE_NAME}"
DEFAULT_CAPACITY_MB=1048576
SMALL_CAPACITY_MB=1

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
TEST_PY="$SCRIPT_DIR/tests/test_device.py"

if [ "$(id -u)" -ne 0 ]; then
    echo "FAIL: run this script as root (sudo bash verify.sh $MODULE_PATH)" >&2
    exit 1
fi

if [ ! -f "$MODULE_PATH" ]; then
    echo "FAIL: module not found: $MODULE_PATH" >&2
    exit 1
fi

MODULE_PATH="$(cd "$(dirname "$MODULE_PATH")" && pwd)/$(basename "$MODULE_PATH")"

find_tool() {
    local name=$1
    if command -v "$name" >/dev/null 2>&1; then
        command -v "$name"
    elif [ -x "/usr/sbin/$name" ]; then
        echo "/usr/sbin/$name"
    elif [ -x "/sbin/$name" ]; then
        echo "/sbin/$name"
    else
        echo "FAIL: required tool not found: $name" >&2
        exit 1
    fi
}

INSMOD="$(find_tool insmod)"
RMMOD="$(find_tool rmmod)"
PYTHON="$(find_tool python3)"
TMP_DIR=$(mktemp -d)
export TMP_DIR

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

module_loaded() {
    lsmod | awk -v m="$MODULE_NAME" '$1 == m { found = 1 } END { exit(found ? 0 : 1) }'
}

wait_for_device() {
    local i
    for i in $(seq 1 50); do
        if [ -b "$DEV" ] && [ -d "$SYSFS" ]; then
            return 0
        fi
        sleep 0.1
    done
    return 1
}

wait_for_absent() {
    local i
    for i in $(seq 1 50); do
        if [ ! -e "$DEV" ] && [ ! -e "$SYSFS" ]; then
            return 0
        fi
        sleep 0.1
    done
    return 1
}

cleanup() {
    local rc=$?
    trap - EXIT HUP INT QUIT PIPE TERM
    if module_loaded; then
        "$RMMOD" "$MODULE_NAME" >/dev/null 2>&1 || true
        sleep 0.2
    fi
    rm -rf -- "$TMP_DIR"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 131' QUIT
trap 'exit 141' PIPE
trap 'exit 143' TERM

check_clean() {
    local context=$1
    if module_loaded; then
        fail "$context: $MODULE_NAME is still listed in lsmod"
    fi
    if [ -e "$DEV" ]; then
        fail "$context: $DEV still exists"
    fi
    if [ -e "$SYSFS" ]; then
        fail "$context: $SYSFS still exists"
    fi
    if awk '/^Block devices:/ { in_block = 1; next } in_block && /^[[:space:]]*$/ { in_block = 0 } in_block && $2 == "tsulab" { found = 1 } END { exit(found ? 0 : 1) }' /proc/devices; then
        fail "$context: tsulab is still registered in /proc/devices"
    fi
}

if module_loaded; then
    fail "$MODULE_NAME is already loaded; unload it before running the test"
fi
if [ -e "$DEV" ] || [ -e "$SYSFS" ]; then
    fail "$DEV or $SYSFS already exists before the test"
fi

echo "=== TEST 1: default load, read-only blk-mq disk, zero reads, write rejection ==="
dmesg -C 2>/dev/null || true
t0=$(date +%s%N)
"$INSMOD" "$MODULE_PATH" || fail "insmod failed"
t1=$(date +%s%N)
load_ms=$(( (t1 - t0) / 1000000 ))
[ "$load_ms" -lt 1000 ] || fail "insmod took ${load_ms} ms; it should return immediately"
echo "insmod returned in ${load_ms} ms"

wait_for_device || fail "$DEV or $SYSFS did not appear after insmod"

if ! awk -v m="$MODULE_NAME" '$1 == m { found = 1 } END { exit(found ? 0 : 1) }' <(lsmod); then
    fail "$MODULE_NAME is not listed in lsmod"
fi

dev_node=$(stat -c '%t:%T' "$DEV")
major_hex=${dev_node%%:*}
minor_hex=${dev_node##*:}
major=$((16#$major_hex))
minor=$((16#$minor_hex))
sysfs_dev=$(cat "$SYSFS/dev")
[ "$sysfs_dev" = "${major}:${minor}" ] || fail "device node major:minor ${major}:${minor} != sysfs ${sysfs_dev}"

if ! awk -v m="$major" '
    /^Block devices:/ { in_block = 1; next }
    in_block && /^[[:space:]]*$/ { in_block = 0 }
    in_block && $1 == m && $2 == "tsulab" { found = 1 }
    END { exit(found ? 0 : 1) }
' /proc/devices; then
    fail "major ${major} is not registered as tsulab in /proc/devices"
fi

ro=$(cat "$SYSFS/ro")
[ "$ro" = "1" ] || fail "$SYSFS/ro is $ro, expected 1"
size_sectors=$(cat "$SYSFS/size")
expected_sectors=$((DEFAULT_CAPACITY_MB * 1024 * 1024 / 512))
[ "$size_sectors" = "$expected_sectors" ] || fail "default capacity is ${size_sectors} sectors, expected ${expected_sectors}"
[ -d "$SYSFS/mq" ] || fail "$SYSFS/mq does not exist (blk-mq is not used)"

grep -Fq "tsulab: loaded /dev/tsulab (major=${major}, capacity=${DEFAULT_CAPACITY_MB} MiB, read-only, blk-mq synchronous)" <(dmesg) \
    || fail "expected load message not found in dmesg"
echo "PASS: /dev/tsulab created (major=${major}, minor=${minor}), 1 TiB, read-only, blk-mq"

"$PYTHON" "$TEST_PY" "$DEV" || fail "user-space device tests failed"
dd if="$DEV" of="$TMP_DIR/dd_zeroes.bin" bs=1M count=2 status=none || fail "dd read failed"
[ "$(stat -c '%s' "$TMP_DIR/dd_zeroes.bin")" -eq 2097152 ] || fail "dd read returned wrong size"
[ "$(tr -d '\000' < "$TMP_DIR/dd_zeroes.bin" | wc -c)" -eq 0 ] || fail "dd read returned non-zero bytes"
echo "PASS: dd read 2 MiB of zeros"

before_unload_ms=$(date +%s%N)
"$RMMOD" "$MODULE_NAME" || fail "rmmod failed"
after_unload_ms=$(date +%s%N)
rmmod_ms=$(( (after_unload_ms - before_unload_ms) / 1000000 ))
[ "$rmmod_ms" -lt 2000 ] || fail "rmmod took ${rmmod_ms} ms"
wait_for_absent || fail "device or sysfs entry still exists after rmmod"
check_clean "after test 1"
grep -Fq "tsulab: unloaded, /dev/tsulab removed" <(dmesg) || fail "unload message not found in dmesg"
echo "rmmod returned in ${rmmod_ms} ms"
echo "PASS: device, sysfs entry and /proc/devices registration removed"
echo "TEST 1 PASSED"

echo
echo "=== TEST 2: capacity_mb=1, boundary and EOF behavior ==="
dmesg -C 2>/dev/null || true
"$INSMOD" "$MODULE_PATH" capacity_mb="$SMALL_CAPACITY_MB" || fail "insmod with capacity_mb=1 failed"
wait_for_device || fail "$DEV did not appear after insmod with capacity_mb=1"
size_sectors=$(cat "$SYSFS/size")
expected_sectors=$((SMALL_CAPACITY_MB * 1024 * 1024 / 512))
[ "$size_sectors" = "$expected_sectors" ] || fail "capacity_mb=1 gives ${size_sectors} sectors, expected ${expected_sectors}"
grep -Fq "capacity=${SMALL_CAPACITY_MB} MiB" <(dmesg) || fail "load message does not reflect capacity_mb=1"
echo "PASS: capacity_mb=1 produced ${size_sectors} sectors (1 MiB)"

"$PYTHON" "$TEST_PY" "$DEV" || fail "user-space device tests failed for 1 MiB disk"

"$RMMOD" "$MODULE_NAME" || fail "rmmod after capacity test failed"
wait_for_absent || fail "device or sysfs entry still exists after second rmmod"
check_clean "after test 2"
echo "TEST 2 PASSED"

echo
echo "=== TEST 3: repeated load/unload cycles ==="
for cycle in 1 2 3 4 5; do
    "$INSMOD" "$MODULE_PATH" || fail "insmod failed in cycle $cycle"
    wait_for_device || fail "device did not appear in cycle $cycle"
    "$PYTHON" -c 'import os, sys; d = os.pread(os.open(sys.argv[1], os.O_RDONLY), 4096, 0); assert len(d) == 4096 and d.count(0) == len(d), "non-zero read"' "$DEV" \
        || fail "zero read failed in cycle $cycle"
    "$RMMOD" "$MODULE_NAME" || fail "rmmod failed in cycle $cycle"
    wait_for_absent || fail "device did not disappear in cycle $cycle"
    check_clean "cycle $cycle"
done
echo "PASS: 5 load/unload cycles completed without leftovers"
echo "TEST 3 PASSED"

echo
echo "=== TEST 4: invalid module parameter and clean failure ==="
dmesg -C 2>/dev/null || true
if "$INSMOD" "$MODULE_PATH" capacity_mb=0 2>/dev/null; then
    fail "insmod accepted invalid capacity_mb=0"
fi
if module_loaded; then
    fail "module is loaded after failed insmod with capacity_mb=0"
fi
check_clean "after invalid capacity_mb=0"
grep -Fq "tsulab: capacity_mb must be in range" <(dmesg) || fail "invalid parameter was not reported in dmesg"
echo "PASS: invalid capacity_mb=0 rejected without leftover objects"
echo "TEST 4 PASSED"

echo
echo "=== TEST 5: kernel log sanity ==="
if dmesg | grep -Eq 'BUG:|WARNING:|Oops|Call Trace|general protection fault|KASAN|UBSAN|refcount_t:'; then
    dmesg | tail -n 40 >&2
    fail "kernel log contains a warning, oops or sanitizer report"
fi
echo "PASS: no kernel warnings/oops/sanitizer reports in dmesg"
echo "TEST 5 PASSED"

check_clean "final"
echo
echo "ALL CHECKS PASSED"
