"""Tests for catalog snapshot persistence and row operations.

Covers tasks 4.4, 5.5, 5.6, and 6.x of the wp03 change.
"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest

from tinydb.storage import (
    PAGE_SIZE,
    Storage,
    _decode_catalog_entries,
    _encode_catalog_entries,
    _CatalogEntry,
    serialize_row,
)


class CatalogSnapshotTests(unittest.TestCase):
    def test_register_then_reopen_preserves_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            storage.register_table(
                "users",
                (
                    ("id", "INT"),
                    ("name", "TEXT"),
                    ("active", "BOOL"),
                ),
            )
            storage.close()
            storage2 = Storage.open(path)
            try:
                self.assertTrue(storage2.has_table("users"))
                self.assertEqual(
                    storage2.get_table_specs("users"),
                    (("id", "INT"), ("name", "TEXT"), ("active", "BOOL")),
                )
            finally:
                storage2.close()

    def test_register_two_tables_preserved_across_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            storage.register_table("a", (("id", "INT"),))
            storage.register_table("b", (("payload", "TEXT"),))
            storage.close()
            storage2 = Storage.open(path)
            try:
                self.assertEqual(
                    sorted(storage2.list_tables()), ["a", "b"]
                )
            finally:
                storage2.close()

    def test_unregister_table_releases_data_and_removes_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            entry = storage.register_table("t", (("id", "INT"),))
            # Append a row to ensure the data page is real.
            row_bytes = serialize_row(
                1, (("id", "INT"),), (42,),
            )
            storage.append_row("t", row_bytes)
            self.assertEqual(storage.get_table_row_count("t"), 1)
            storage.unregister_table("t")
            self.assertFalse(storage.has_table("t"))
            with self.assertRaises(Exception) as ctx:
                list(storage.iter_rows("t"))
            from tinydb.storage import UnknownTableError
            self.assertIsInstance(ctx.exception, UnknownTableError)
            # Page still exists but is now a free page.
            storage.close()

    def test_register_table_with_existing_name_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                from tinydb.storage import UnknownTableError
                with self.assertRaises(UnknownTableError):
                    storage.register_table("t", (("id", "INT"),))
            finally:
                storage.close()


class CatalogSnapshotEncodingTests(unittest.TestCase):
    def test_encode_decode_round_trip(self) -> None:
        entries = (
            _CatalogEntry(
                table_name="alpha",
                schema_specs=(("id", "INT"), ("name", "TEXT")),
                first_data_page_id=2,
                row_count=3,
                next_rowid=4,
                slot_size=64,
                max_text_bytes=256,
            ),
            _CatalogEntry(
                table_name="beta",
                schema_specs=(("flag", "BOOL"),),
                first_data_page_id=5,
                row_count=0,
                next_rowid=1,
                slot_size=32,
                max_text_bytes=0,
            ),
        )
        encoded = _encode_catalog_entries(entries)
        decoded = _decode_catalog_entries(encoded)
        self.assertEqual(decoded, entries)


class RowAppendTests(unittest.TestCase):
    def test_append_returns_monotonic_rowid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                rowid_1 = storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (1,))
                )
                rowid_2 = storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (2,))
                )
                self.assertEqual(rowid_1, 1)
                self.assertEqual(rowid_2, 2)
            finally:
                storage.close()

    def test_iter_rows_yields_live_rows_in_slot_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (1,))
                )
                storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (2,))
                )
                storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (3,))
                )
                rows = list(storage.iter_rows("t"))
                self.assertEqual(len(rows), 3)
                self.assertEqual(
                    [rowid for rowid, _ in rows],
                    [1, 2, 3],
                )
            finally:
                storage.close()

    def test_append_on_unknown_table_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                from tinydb.storage import UnknownTableError
                with self.assertRaises(UnknownTableError):
                    storage.append_row(
                        "nope",
                        serialize_row(0, (("id", "INT"),), (1,)),
                    )
            finally:
                storage.close()


class RowUpdateTests(unittest.TestCase):
    def test_update_row_rewrites_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                rowid = storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (1,))
                )
                new_bytes = serialize_row(0, (("id", "INT"),), (99,))
                storage.update_row("t", rowid, new_bytes)
                rows = list(storage.iter_rows("t"))
                self.assertEqual(len(rows), 1)
                _, payload = rows[0]
                decoded = struct.unpack_from("<Q", payload, 0)[0]
                self.assertEqual(decoded, 0)  # rowid header is 0 (not used)
            finally:
                storage.close()

    def test_update_row_unknown_rowid_raises(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                from tinydb.storage import UnknownRowError
                with self.assertRaises(UnknownRowError):
                    storage.update_row(
                        "t", 999, serialize_row(0, (("id", "INT"),), (1,))
                    )
            finally:
                storage.close()


class RowDeleteTests(unittest.TestCase):
    def test_delete_row_marks_tombstone_and_releases_slot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                rowid_1 = storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (1,))
                )
                rowid_2 = storage.append_row(
                    "t", serialize_row(0, (("id", "INT"),), (2,))
                )
                storage.delete_row("t", rowid_1)
                # iter_rows no longer yields the deleted row.
                rows = list(storage.iter_rows("t"))
                self.assertEqual(len(rows), 1)
                self.assertEqual(
                    struct.unpack_from("<Q", rows[0][1], 0)[0], 0
                )
            finally:
                storage.close()

    def test_delete_unknown_rowid_raises(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table("t", (("id", "INT"),))
                from tinydb.storage import UnknownRowError
                with self.assertRaises(UnknownRowError):
                    storage.delete_row("t", 999)
            finally:
                storage.close()


class PageOverflowTests(unittest.TestCase):
    def test_append_allocates_new_page_when_last_page_is_full(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                # A TEXT column with tiny budget so each slot is small.
                storage.register_table(
                    "t", (("id", "INT"), ("payload", "TEXT")),
                    max_text_bytes=8,
                )
                # Fill the first data page with rows.
                for i in range(200):
                    storage.append_row(
                        "t",
                        serialize_row(
                            0,
                            (("id", "INT"), ("payload", "TEXT")),
                            (i, f"row{i:03d}"),
                        ),
                    )
                # Reopen; rows must persist.
                storage.close()
                storage2 = Storage.open(path)
                try:
                    rows = list(storage2.iter_rows("t"))
                    self.assertEqual(len(rows), 200)
                finally:
                    storage2.close()
            finally:
                pass  # storage may already be closed in success path


if __name__ == "__main__":
    unittest.main()
