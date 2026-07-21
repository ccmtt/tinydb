"""Tests for the file-header page format and atomic flush.

Covers task 3.5 of the wp03 change.
"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest

from tinydb.storage import (
    FILE_MAGIC,
    PAGE_SIZE,
    Storage,
    _build_file_header,
    _parse_file_header,
)


class FileHeaderRoundTripTests(unittest.TestCase):
    def test_build_then_parse_file_header(self) -> None:
        header = _build_file_header(
            page_count=2, catalog_root_page_id=1,
            free_list_head_page_id=0, row_id_counter=0,
        )
        # Pad to PAGE_SIZE for parser symmetry.
        payload = header + b"\x00" * (PAGE_SIZE - len(header))
        info = _parse_file_header(payload)
        self.assertEqual(info["page_count"], 2)
        self.assertEqual(info["catalog_root_page_id"], 1)

    def test_file_with_invalid_magic_is_rejected_as_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            # Write a file whose magic bytes do not match.
            with open(path, "wb") as fp:
                fp.write(b"NOT-A-DB\x00\x01")
                fp.write(b"\x00" * (PAGE_SIZE - 12))
            from tinydb.storage import CorruptDatabaseError
            with self.assertRaises(CorruptDatabaseError):
                Storage.open(path)

    def test_truncated_body_is_rejected_as_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with open(path, "wb") as fp:
                fp.write(FILE_MAGIC)
                fp.write(b"\x00" * 200)  # too small to be a valid file
            from tinydb.storage import CorruptDatabaseError
            with self.assertRaises(CorruptDatabaseError):
                Storage.open(path)

    def test_directory_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            from tinydb.storage import InvalidStoragePathError
            with self.assertRaises(InvalidStoragePathError):
                Storage.open(directory)

    def test_empty_path_is_rejected(self) -> None:
        from tinydb.storage import InvalidStoragePathError
        with self.assertRaises(InvalidStoragePathError):
            Storage.open("")

    def test_new_file_first_16_bytes_equal_magic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                with open(path, "rb") as fp:
                    head = fp.read(16)
                # The first 16 bytes of the file form a 16-byte magic
                # field whose leading 9 bytes are the documented
                # ``b"TINYDB\x00\x01"`` value (rest is padding).
                self.assertEqual(head[: len(FILE_MAGIC)], FILE_MAGIC)
                self.assertEqual(len(head), 16)
            finally:
                storage.close()


class AtomicFlushTests(unittest.TestCase):
    def _make_storage_with_one_table(self, path: str) -> Storage:
        storage = Storage.open(path)
        storage.register_table("t", (("id", "INT"),))
        return storage

    def test_successful_flush_leaves_complete_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._make_storage_with_one_table(path)
            try:
                storage.flush()
                with open(path, "rb") as fp:
                    data = fp.read()
                self.assertGreaterEqual(len(data), 2 * PAGE_SIZE)
                self.assertEqual(data[: len(FILE_MAGIC)], FILE_MAGIC)
                # No .tmp file remains.
                leftovers = [n for n in os.listdir(directory) if n.endswith(".tmp")]
                self.assertEqual(leftovers, [])
            finally:
                storage.close()

    def test_reopened_file_reloads_catalog_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._make_storage_with_one_table(path)
            storage.close()
            # Reopen and verify the table is registered.
            storage2 = Storage.open(path)
            try:
                self.assertTrue(storage2.has_table("t"))
                self.assertEqual(
                    storage2.get_table_specs("t"), (("id", "INT"),)
                )
            finally:
                storage2.close()

    def test_failed_flush_leaves_original_file_intact(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._make_storage_with_one_table(path)
            # Snapshot the original file.
            with open(path, "rb") as fp:
                original = fp.read()
            # Force flush to fail by patching ``os.replace`` to raise.
            original_replace = os.replace

            def boom(src: str, dst: str) -> None:
                raise OSError("simulated failure")

            os.replace = boom
            try:
                from tinydb.storage import StorageIOError
                with self.assertRaises(StorageIOError):
                    storage.flush()
            finally:
                os.replace = original_replace
            # The original file is unchanged.
            with open(path, "rb") as fp:
                after = fp.read()
            self.assertEqual(after, original)
            storage.close()

    def test_close_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._make_storage_with_one_table(path)
            storage.close()
            # Second close must not raise.
            storage.close()
            # And the file is still intact.
            with open(path, "rb") as fp:
                head = fp.read(16)
            self.assertEqual(head[: len(FILE_MAGIC)], FILE_MAGIC)


class MagicAndVersionConstantsTests(unittest.TestCase):
    def test_magic_bytes_are_as_documented(self) -> None:
        self.assertEqual(FILE_MAGIC, b"TINYDB\x00\x01")

    def test_page_size_is_4096(self) -> None:
        self.assertEqual(PAGE_SIZE, 4096)


if __name__ == "__main__":
    unittest.main()
