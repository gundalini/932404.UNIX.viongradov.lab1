#!/usr/bin/env bash
set -euo pipefail

MODULE_PATH="${1:-./tsulab.ko}"
WQ_NAME="tsulab_queue"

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

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

strip_ts() {
    sed -E 's/^\[[^]]*\][[:space:]]*//'
}

cleanup() {
    rmmod tsulab 2>/dev/null || true
}

check_no_leftovers() {
    if lsmod | grep '^tsulab ' >/dev/null; then
        fail "tsulab is still listed in lsmod"
    fi
    if [ -e /proc/tsulab ]; then
        fail "/proc/tsulab still exists after rmmod"
    fi
}

echo "=== TEST 1: immediate load, own queue, parallel works, cancellation on unload ==="
dmesg -C
t0=$(date +%s%N)
insmod "$MODULE_PATH" || fail "insmod failed"
t1=$(date +%s%N)
load_ms=$(( (t1 - t0) / 1000000 ))
trap cleanup EXIT

if [ "$load_ms" -ge 1000 ]; then
    fail "insmod took ${load_ms} ms; it must return immediately without waiting for works"
fi
echo "insmod returned in ${load_ms} ms"

sleep 1.2

load_log="$(dmesg | strip_ts)"
if ! printf '%s\n' "$load_log" | grep -Fqx "tsulab: created workqueue '${WQ_NAME}' (max_active=2)"; then
    fail "own workqueue '${WQ_NAME}' with max_active=2 was not created"
fi

queued_count="$(printf '%s\n' "$load_log" | grep -cE '^tsulab: queued work [0-9]+: [0-9]+ stages x [0-9]+ ms$' || true)"
if [ "$queued_count" -ne 5 ]; then
    fail "expected 5 queued works at default load, got ${queued_count}"
fi

if ! printf '%s\n' "$load_log" | awk '
    /^tsulab: queued work [0-9]+: [0-9]+ stages x [0-9]+ ms$/ {
        if ($5 < 2 || $5 > 5 || $8 < 1000 || $8 > 2000)
            bad = 1;
        seen++;
    }
    END { exit (bad || seen != 5) ? 1 : 0 }
'; then
    fail "queued works do not have random parameters within stages=2..5 and stage_ms=1000..2000"
fi

if ! printf '%s\n' "$load_log" | grep -Fqx "tsulab: init finished immediately, 5 works queued"; then
    fail "init did not report immediate completion"
fi

started_count="$(printf '%s\n' "$load_log" | grep -cE '^tsulab: work [0-9]+ started ' || true)"
if [ "$started_count" -ne 2 ]; then
    fail "expected exactly max_active=2 works to start in parallel, got ${started_count}"
fi

stage_lines="$(printf '%s\n' "$load_log" | grep -cE '^tsulab: work [0-9]+: stage [0-9]+/[0-9]+$' || true)"
if [ "$stage_lines" -lt 2 ]; then
    fail "works did not report stage progress (id, stage/total)"
fi

if ! printf '%s\n' "$load_log" | grep -qE '^tsulab: work [0-9]+: stage 1/[0-9]+$'; then
    fail "no first-stage messages found in dmesg"
fi

if [ ! -e /proc/tsulab ]; then
    fail "/proc/tsulab does not exist while module is loaded"
fi
mode="$(stat -c '%a' /proc/tsulab)"
if [ "$mode" != "444" ]; then
    fail "/proc/tsulab mode is $mode, expected 444"
fi
proc_content="$(cat /proc/tsulab)"
if ! printf '%s\n' "$proc_content" | grep -Fqx "tsulab workqueue status"; then
    fail "/proc/tsulab does not contain workqueue status"
fi
proc_works="$(printf '%s\n' "$proc_content" | grep -cE '^work [0-9]+: ' || true)"
if [ "$proc_works" -ne 5 ]; then
    fail "/proc/tsulab does not show all 5 works"
fi

r0=$(date +%s%N)
rmmod tsulab || fail "rmmod failed with works still running"
r1=$(date +%s%N)
rmmod_ms=$(( (r1 - r0) / 1000000 ))
trap - EXIT

if [ "$rmmod_ms" -ge 4000 ]; then
    fail "rmmod took ${rmmod_ms} ms; cancellation waited too long"
fi
echo "rmmod with running works returned in ${rmmod_ms} ms"

unload_log="$(dmesg | strip_ts)"
final_count="$(printf '%s\n' "$unload_log" | grep -cE '^tsulab: work [0-9]+ final status: (completed|cancelled) \([0-9]+/[0-9]+ stages\)$' || true)"
if [ "$final_count" -ne 5 ]; then
    fail "unload log must report final status for all 5 works, got ${final_count}"
fi
if ! printf '%s\n' "$unload_log" | grep -qE '^tsulab: all 5 works accounted for: [0-9]+ completed, [0-9]+ cancelled$'; then
    fail "unload summary line is missing or wrong"
fi
if ! printf '%s\n' "$unload_log" | grep -Fqx "tsulab: workqueue '${WQ_NAME}' destroyed, no kernel objects left"; then
    fail "workqueue destruction message is missing"
fi
check_no_leftovers
echo "TEST 1 PASSED"

echo "=== TEST 2: all works complete before unload, each stage lasts at least 1 second ==="
dmesg -C
insmod "$MODULE_PATH" num_works=3 max_active=2 min_stages=2 max_stages=2 min_stage_ms=1000 max_stage_ms=1000 || fail "insmod (completion test) failed"
trap cleanup EXIT
sleep 5

raw_dmesg="$(dmesg)"
if ! printf '%s\n' "$raw_dmesg" | awk '
    /^\[[[:space:]]*[0-9]+\.[0-9]+\][[:space:]]+tsulab: work [0-9]+: stage 1\/2$/ {
        ts=$2; gsub(/\]/, "", ts); id=$5; gsub(/:/, "", id);
        t1[id]=ts;
    }
    /^\[[[:space:]]*[0-9]+\.[0-9]+\][[:space:]]+tsulab: work [0-9]+: stage 2\/2$/ {
        ts=$2; gsub(/\]/, "", ts); id=$5; gsub(/:/, "", id);
        if (!(id in t1)) { bad=1 } else {
            d=ts-t1[id];
            if (d < 0.95) { bad=1 }
            t2[id]=ts;
            checked++;
        }
    }
    /^\[[[:space:]]*[0-9]+\.[0-9]+\][[:space:]]+tsulab: work [0-9]+ finished: completed 2\/2 stages$/ {
        ts=$2; gsub(/\]/, "", ts); id=$5; gsub(/:/, "", id);
        if (!(id in t2)) { bad=1 } else {
            d=ts-t2[id];
            if (d < 0.95) { bad=1 }
            checked2++;
        }
    }
    END { exit (bad || checked != 3 || checked2 != 3) ? 1 : 0 }
'; then
    fail "stage duration check failed: a stage lasted less than 0.95 s or logs are incomplete"
fi
echo "stage durations >= 0.95 s (nominal 1 s) for all 3 works"

complete_log="$(printf '%s\n' "$raw_dmesg" | strip_ts)"
finished_count="$(printf '%s\n' "$complete_log" | grep -cE '^tsulab: work [0-9]+ finished: completed 2/2 stages$' || true)"
if [ "$finished_count" -ne 3 ]; then
    fail "expected all 3 works to finish, got ${finished_count}"
fi
stage1_count="$(printf '%s\n' "$complete_log" | grep -cE '^tsulab: work [0-9]+: stage 1/2$' || true)"
stage2_count="$(printf '%s\n' "$complete_log" | grep -cE '^tsulab: work [0-9]+: stage 2/2$' || true)"
if [ "$stage1_count" -ne 3 ] || [ "$stage2_count" -ne 3 ]; then
    fail "expected 3 messages for stage 1/2 and 3 messages for stage 2/2"
fi

proc_content="$(cat /proc/tsulab)"
completed_lines="$(printf '%s\n' "$proc_content" | grep -cE '^work [0-9]+: completed 2/2 stages \(1000 ms/stage\)$' || true)"
if [ "$completed_lines" -ne 3 ]; then
    fail "/proc/tsulab does not show all 3 works as completed"
fi

dmesg -C
rmmod tsulab || fail "rmmod (completion test) failed"
trap - EXIT
unload_log="$(dmesg | strip_ts)"
final_completed="$(printf '%s\n' "$unload_log" | grep -cE '^tsulab: work [0-9]+ final status: completed \(2/2 stages\)$' || true)"
if [ "$final_completed" -ne 3 ]; then
    fail "unload must report 3 completed works, got ${final_completed}"
fi
if ! printf '%s\n' "$unload_log" | grep -Fqx "tsulab: all 3 works accounted for: 3 completed, 0 cancelled"; then
    fail "unload completion summary is wrong"
fi
check_no_leftovers
echo "TEST 2 PASSED"

echo "=== TEST 3: cooperative cancellation while long works are running ==="
dmesg -C
insmod "$MODULE_PATH" num_works=4 max_active=2 min_stages=4 max_stages=4 min_stage_ms=2000 max_stage_ms=2000 || fail "insmod (cancellation test) failed"
trap cleanup EXIT
sleep 0.5
r0=$(date +%s%N)
rmmod tsulab || fail "rmmod (cancellation test) failed"
r1=$(date +%s%N)
rmmod_ms=$(( (r1 - r0) / 1000000 ))
trap - EXIT

if [ "$rmmod_ms" -lt 1000 ]; then
    fail "rmmod returned in ${rmmod_ms} ms without waiting for the running 2 s stage"
fi
if [ "$rmmod_ms" -ge 4000 ]; then
    fail "rmmod took ${rmmod_ms} ms; cooperative cancellation did not finish promptly"
fi
echo "rmmod waited ${rmmod_ms} ms for cooperative cancellation"

unload_log="$(dmesg | strip_ts)"
if ! printf '%s\n' "$unload_log" | grep -Fqx "tsulab: all 4 works accounted for: 0 completed, 4 cancelled"; then
    fail "expected all 4 long works to be cancelled"
fi
cancelled_count="$(printf '%s\n' "$unload_log" | grep -cE '^tsulab: work [0-9]+ final status: cancelled \([0-9]+/4 stages\)$' || true)"
if [ "$cancelled_count" -ne 4 ]; then
    fail "expected 4 cancelled final statuses, got ${cancelled_count}"
fi
if printf '%s\n' "$unload_log" | grep -qE '^tsulab: work [0-9]+: stage 2/4$'; then
    fail "a second stage started despite cancellation"
fi
check_no_leftovers
echo "TEST 3 PASSED"

echo "ALL CHECKS PASSED"
