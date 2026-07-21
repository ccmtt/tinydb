"""Tests for the WAL frame format and persistence primitives.

Covers task 1.5 of the wp06 change: WALCorruptError, wal_append,
wal_truncate, wal_iter_from on ``tinydb.storage.Storage``.
"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest
import zlib

from tinydb.storage import (
    PAGE_SIZE,
    Storage,
    WALCorruptError,
    WAL_FRAME_BODY_CAPACITY,
    WAL_FRAME_HEADER_SIZE,
    WAL_MAGIC,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_raw_wal(path: str, body: bytes) -> int:
    """Append a manually-constructed 4 KB WAL frame and return its LSN.

    The caller is responsible for the body bytes; this helper packs the
    64-byte frame header (per design Decision 2) around ``body``.
    """
    if len(body) > WAL_FRAME_BODY_CAPACITY:
        raise ValueError("body exceeds frame body capacity")
    crc = zlib.crc32(body) & 0xFFFFFFFF
    header = struct.pack(
        "<16sIQQQHI14x",
        WAL_MAGIC,
        PAGE_SIZE,  # page_size
        0,          # lsn filled by appender; pass 0 here
        0,          # tx_id filled by appender; pass 0 here
        0,          # prev_lsn
        len(body),  # body_length
        crc,        # body_crc32
    )
    assert len(header) == WAL_FRAME_HEADER_SIZE
    frame = header + body + b"\x00" * (PAGE_SIZE - WAL_FRAME_HEADER_SIZE - len(body))
    assert len(frame) == PAGE_SIZE
    with open(path, "ab") as fp:
        fp.write(frame)
    return os.path.getsize(path) // PAGE_SIZE - 1


def _write_corrupt_body_frame(path: str, body: bytes) -> int:
    """Append a frame whose body CRC does NOT match its stored CRC32."""
    crc = (zlib.crc32(body) & 0xFFFFFFFF) ^ 0xDEADBEEF  # intentional mismatch
    header = struct.pack(
        "<16sIQQQHI14x",
        WAL_MAGIC,
        PAGE_SIZE,
        0,
        0,
        0,
        len(body),
        crc,
    )
    assert len(header) == WAL_FRAME_HEADER_SIZE
    frame = header + body + b"\x00" * (PAGE_SIZE - WAL_FRAME_HEADER_SIZE - len(body))
    with open(path, "ab") as fp:
        fp.write(frame)
    return os.path.getsize(path) // PAGE_SIZE - 1


def _write_bad_magic_frame(path: str, body: bytes) -> int:
    """Append a frame whose magic bytes do NOT equal WAL_MAGIC."""
    bad_magic = b"NOT-WAL\x00\x00\x00\x00\x00\x00"
    crc = zlib.crc32(body) & 0xFFFFFFFF
    header = struct.pack(
        "<16sIQQQHI14x",
        bad_magic,
        PAGE_SIZE,
        0,
        0,
        0,
        len(body),
        crc,
    )
    frame = header + body + b"\x00" * (PAGE_SIZE - WAL_FRAME_HEADER_SIZE - len(body))
    with open(path, "ab") as fp:
        fp.write(frame)
    return os.path.getsize(path) // PAGE_SIZE - 1


class WalAppendLSNMonotonicityTests(unittest.TestCase):
    """Tasks 1.1, 1.5(b): wal_append returns increasing LSNs starting at 0."""

    def test_first_append_returns_lsn_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                lsn = storage.wal_append(b"hello")
                self.assertEqual(lsn, 0)
            finally:
                storage.close()

    def test_three_appends_return_zero_one_two(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                lsn_a = storage.wal_append(b"frame-a")
                lsn_b = storage.wal_append(b"frame-b")
                lsn_c = storage.wal_append(b"frame-c")
                self.assertEqual(lsn_a, 0)
                self.assertEqual(lsn_b, 1)
                self.assertEqual(lsn_c, 2)
            finally:
                storage.close()


class WalTruncateTests(unittest.TestCase):
    """Task 1.2, 1.5(c): wal_truncate leaves the file at exactly lsn * 4096."""

    def test_truncate_zero_clears_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"one")
                storage.wal_append(b"two")
                storage.wal_truncate(0)
                self.assertEqual(os.path.getsize(storage._wal_path()), 0)
            finally:
                storage.close()

    def test_truncate_three_keeps_three_frames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"one")
                storage.wal_append(b"two")
                storage.wal_append(b"three")
                storage.wal_append(b"four")
                storage.wal_append(b"five")
                storage.wal_truncate(3)
                self.assertEqual(os.path.getsize(storage._wal_path()), 3 * PAGE_SIZE)
            finally:
                storage.close()

    def test_truncate_on_missing_wal_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                # No WAL file has been created yet; truncate must not raise.
                wal_path = storage._wal_path()
                self.assertFalse(os.path.exists(wal_path))
                storage.wal_truncate(0)
                self.assertFalse(os.path.exists(wal_path))
            finally:
                storage.close()


class WalIterTests(unittest.TestCase):
    """Tasks 1.3, 1.5(a)(g): wal_iter_from yields bodies in LSN order."""

    def test_iter_yields_appended_bodies_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"alpha")
                storage.wal_append(b"beta")
                storage.wal_append(b"gamma")
                bodies = list(storage.wal_iter_from(0))
                self.assertEqual(bodies, [b"alpha", b"beta", b"gamma"])
            finally:
                storage.close()

    def test_iter_from_nonzero_lsn_skips_earlier_frames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"first")
                storage.wal_append(b"second")
                storage.wal_append(b"third")
                bodies = list(storage.wal_iter_from(2))
                self.assertEqual(bodies, [b"third"])
            finally:
                storage.close()

    def test_iter_on_empty_wal_yields_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                bodies = list(storage.wal_iter_from(0))
                self.assertEqual(bodies, [])
            finally:
                storage.close()

    def test_iter_with_corrupt_body_raises_wal_corrupt_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"good")
                _write_corrupt_body_frame(storage._wal_path(), b"corrupt")
                with self.assertRaises(WALCorruptError):
                    list(storage.wal_iter_from(0))
            finally:
                storage.close()

    def test_iter_with_bad_magic_raises_wal_corrupt_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"good")
                _write_bad_magic_frame(storage._wal_path(), b"bad-magic")
                with self.assertRaises(WALCorruptError):
                    list(storage.wal_iter_from(0))
            finally:
                storage.close()

    def test_iter_with_truncated_trailing_bytes_stops_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.wal_append(b"complete")
                storage.wal_append(b"also-complete")
                wal_path = storage._wal_path()
                # Append a partial trailing frame to simulate crash mid-write.
                with open(wal_path, "ab") as fp:
                    fp.write(b"\x00" * 1024)  # 1024 trailing bytes (not a full frame)
                bodies = list(storage.wal_iter_from(0))
                self.assertEqual(bodies, [b"complete", b"also-complete"])
            finally:
                storage.close()


class WalBodyLengthLimitTests(unittest.TestCase):
    """Task 1.5(h): records exceeding 4032 bytes are rejected."""

    def test_append_rejects_oversized_body(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                oversize = b"X" * (WAL_FRAME_BODY_CAPACITY + 1)
                with self.assertRaises(Exception):
                    storage.wal_append(oversize)
                # The WAL file must remain unchanged (no truncated frame written).
                wal_path = storage._wal_path()
                if os.path.exists(wal_path):
                    self.assertEqual(os.path.getsize(wal_path), 0)
            finally:
                storage.close()


class WalHeaderConstantsTests(unittest.TestCase):
    """Task 1.5(a): the WAL frame header is well-formed and 64 bytes wide."""

    def test_magic_matches_documented_value(self) -> None:
        self.assertEqual(WAL_MAGIC, b"WP06\x00\x01\x00\x00" + b"\x00" * 8)
        self.assertEqual(len(WAL_MAGIC), 16)

    def test_header_size_is_64_bytes(self) -> None:
        self.assertEqual(WAL_FRAME_HEADER_SIZE, 64)

    def test_body_capacity_is_4032_bytes(self) -> None:
        self.assertEqual(WAL_FRAME_BODY_CAPACITY, PAGE_SIZE - 64)


class WalExceptionBoundaryTests(unittest.TestCase):
    """Task 1.4: WALCorruptError is internal and not part of public tinydb API."""

    def test_wal_corrupt_error_does_not_inherit_tinydb_error(self) -> None:
        from tinydb.errors import TinyDBError

        self.assertFalse(issubclass(WALCorruptError, TinyDBError))
        self.assertTrue(issubclass(WALCorruptError, Exception))

    def test_wal_corrupt_error_not_in_public_root_exports(self) -> None:
        import tinydb

        self.assertNotIn("WALCorruptError", getattr(tinydb, "__all__", ()))
        self.assertFalse(hasattr(tinydb, "WALCorruptError"))


if __name__ == "__main__":
    unittest.main()