#!/usr/bin/env python3

import errno
import mmap
import os
import random
import stat
import sys
from concurrent.futures import ThreadPoolExecutor

ALLOWED_WRITE_ERRNOS = {
    errno.EPERM,
    errno.EROFS,
    errno.EACCES,
    errno.EOPNOTSUPP,
    errno.EIO,
}


def fail(message):
    print(f"FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


def pass_(message):
    print(f"PASS: {message}")


def all_zero(data):
    return data.count(0) == len(data)


def sysfs_path(dev, name):
    return f"/sys/class/block/{os.path.basename(dev)}/{name}"


def device_capacity(dev):
    path = sysfs_path(dev, "size")
    with open(path, "r", encoding="ascii") as f:
        sectors = int(f.read().strip())
    if sectors <= 0 or sectors % 2:
        fail(f"unexpected sector count in {path}: {sectors}")
    return sectors * 512


def test_properties(dev):
    st = os.stat(dev)
    if not stat.S_ISBLK(st.st_mode):
        fail(f"{dev} is not a block device")
    pass_(f"{dev} is a block device (major={os.major(st.st_rdev)}, minor={os.minor(st.st_rdev)})")

    ro_path = sysfs_path(dev, "ro")
    with open(ro_path, "r", encoding="ascii") as f:
        ro = f.read().strip()
    if ro != "1":
        fail(f"{ro_path} is {ro!r}, expected '1'")
    pass_("sysfs reports the disk as read-only (ro=1)")

    mq_dir = sysfs_path(dev, "mq")
    if not os.path.isdir(mq_dir):
        fail(f"{mq_dir} does not exist; the disk does not use blk-mq")
    pass_("sysfs exposes a blk-mq queue directory (mq/)")

    size = device_capacity(dev)
    pass_(f"device capacity from sysfs: {size} bytes ({size // (1024 * 1024)} MiB)")
    return size


def test_reads(dev, capacity):
    fd = os.open(dev, os.O_RDONLY)
    try:
        ranges = [
            (0, 1),
            (1, 511),
            (0, 512),
            (4095, 8192),
            (1234567, 65537),
            (0, 2 * 1024 * 1024),
            (capacity // 3 + 12345, 131072),
            (capacity - 4096, 4096),
            (capacity - 100, 4096),
            (capacity, 4096),
            (capacity + 512, 4096),
        ]
        for offset, length in ranges:
            data = os.pread(fd, length, offset)
            if offset >= capacity:
                if len(data) != 0:
                    fail(f"pread at {offset} (past end) returned {len(data)} bytes")
                continue
            expected = min(length, capacity - offset)
            if len(data) != expected:
                fail(
                    f"pread(offset={offset}, length={length}) returned "
                    f"{len(data)} bytes, expected {expected}"
                )
            if not all_zero(data):
                fail(f"pread(offset={offset}, length={length}) returned non-zero bytes")
        pass_(f"all {len(ranges)} single reads returned zero bytes (including EOF boundary)")
    finally:
        os.close(fd)


def test_mmap(dev):
    fd = os.open(dev, os.O_RDONLY)
    try:
        with mmap.mmap(fd, 8192, prot=mmap.PROT_READ, flags=mmap.MAP_SHARED, offset=4096) as m:
            data = m[:]
        if not all_zero(data):
            fail("mmap of the block device returned non-zero bytes")
        pass_("mmap of a page-cache page returned zeros")
    finally:
        os.close(fd)


def test_direct_io(dev):
    fd = os.open(dev, os.O_RDONLY | os.O_DIRECT)
    try:
        buf = mmap.mmap(-1, 4096)
        try:
            n = os.preadv(fd, [buf], 4096)
            data = bytes(buf[:n])
        finally:
            buf.close()
        if n != 4096 or not all_zero(data):
            fail(f"O_DIRECT read returned n={n}, all_zero={all_zero(data)}")
        pass_("O_DIRECT read of 4096 bytes at offset 4096 returned zeros")
    finally:
        os.close(fd)


def test_concurrent_reads(dev, capacity):
    rng = random.Random(20261219)

    def worker(_):
        fd = os.open(dev, os.O_RDONLY)
        try:
            for _ in range(16):
                length = rng.choice([1, 511, 512, 4096, 65536, 131072])
                offset = rng.randrange(0, capacity - length + 1)
                data = os.pread(fd, length, offset)
                if len(data) != length or not all_zero(data):
                    return offset, length, len(data)
            return None
        finally:
            os.close(fd)

    with ThreadPoolExecutor(max_workers=8) as pool:
        failures = [r for r in pool.map(worker, range(8)) if r is not None]
    if failures:
        fail(f"concurrent reads produced non-zero or short data: {failures[:3]}")
    pass_("8 threads x 16 random concurrent reads returned zeros")


def test_write_rejection(dev):
    for flags, name in [
        (os.O_WRONLY, "O_WRONLY"),
        (os.O_RDWR, "O_RDWR"),
        (os.O_WRONLY | os.O_DIRECT, "O_WRONLY|O_DIRECT"),
        (os.O_RDWR | os.O_DIRECT, "O_RDWR|O_DIRECT"),
    ]:
        try:
            fd = os.open(dev, flags)
        except OSError as exc:
            if exc.errno not in ALLOWED_WRITE_ERRNOS:
                fail(f"{name} open failed with unexpected errno {exc.errno}: {exc}")
            pass_(f"{name} open rejected with {errno.errorcode.get(exc.errno)}")
            continue

        try:
            if "DIRECT" in name:
                buf = mmap.mmap(-1, 4096)
                try:
                    buf.write(b"X" * 4096)
                    os.pwrite(fd, buf, 0)
                finally:
                    buf.close()
            else:
                os.pwrite(fd, b"X" * 4096, 0)
            fail(f"{name} write unexpectedly succeeded")
        except OSError as exc:
            if exc.errno not in ALLOWED_WRITE_ERRNOS:
                fail(f"{name} write failed with unexpected errno {exc.errno}: {exc}")
            pass_(f"{name} write rejected with {errno.errorcode.get(exc.errno)}")
        finally:
            os.close(fd)

    fd = os.open(dev, os.O_RDONLY)
    try:
        if not all_zero(os.pread(fd, 4096, 0)):
            fail("device content changed after rejected writes")
    finally:
        os.close(fd)
    pass_("device still returns zeros after rejected write attempts")


def main():
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} /dev/<device>", file=sys.stderr)
        return 2
    dev = sys.argv[1]
    if not os.path.exists(dev):
        fail(f"{dev} does not exist")
    capacity = test_properties(dev)
    test_reads(dev, capacity)
    test_mmap(dev)
    test_direct_io(dev)
    test_concurrent_reads(dev, capacity)
    test_write_rejection(dev)
    print(f"ALL DEVICE TESTS PASSED (capacity={capacity} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
