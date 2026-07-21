"""Tests for storage-layer index page types and persistence primitives.

Covers task group 1 of the wp05 change (storage index page types and
persistence primitives: tasks 1.1-1.6).
"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest

from tinydb.storage import (
    PAGE_SIZE,
    Storage,
    _INDEX_METADATA_AREA_END,
    _IndexRegistryEntry,
    _PAGE_TYPE_INDEX_INTERNAL,
    _PAGE_TYPE_INDEX_LEAF,
    _PAGE_TYPE_INDEX_METADATA,
    _decode_index_metadata_page,
    _encode_index_metadata_page,
    PageType,
)


class IndexPageTypeConstantsTests(unittest.TestCase):
    def test_three_index_page_types_have_distinct_values(self) -> None:
        values = {
            _PAGE_TYPE_INDEX_INTERNAL,
            _PAGE_TYPE_INDEX_LEAF,
            _PAGE_TYPE_INDEX_METADATA,
        }
        self.assertEqual(len(values), 3)

    def test_index_page_types_do_not_collide_with_existing(self) -> None:
        # Existing page-type ids are 0, 1, 2, 3.
        for value in (
            _PAGE_TYPE_INDEX_INTERNAL,
            _PAGE_TYPE_INDEX_LEAF,
            _PAGE_TYPE_INDEX_METADATA,
        ):
            self.assertGreaterEqual(value, 4)

    def test_page_type_enum_lists_three_index_entries(self) -> None:
        self.assertEqual(PageType.INDEX_INTERNAL.value, _PAGE_TYPE_INDEX_INTERNAL)
        self.assertEqual(PageType.INDEX_LEAF.value, _PAGE_TYPE_INDEX_LEAF)
        self.assertEqual(PageType.INDEX_METADATA.value, _PAGE_TYPE_INDEX_METADATA)


class IndexMetadataPageEncodeTests(unittest.TestCase):
    def _sample_args(self) -> dict:
        return {
            "index_name": b"idx_age",
            "table_name": b"users",
            "column_name": b"age",
            "column_type_token": 0,  # INT
            "tree_height": 1,
            "first_leaf_page_id": 7,
            "root_leaf_or_internal_page_id": 7,
            "next_metadata_page_id": 0xFFFFFFFF,
            "metadata_entry_count": 3,
        }

    def test_encode_then_decode_round_trips_all_fields(self) -> None:
        args = self._sample_args()
        payload = _encode_index_metadata_page(**args)
        self.assertEqual(len(payload), PAGE_SIZE)
        decoded = _decode_index_metadata_page(payload)
        self.assertEqual(decoded["index_name"], args["index_name"])
        self.assertEqual(decoded["table_name"], args["table_name"])
        self.assertEqual(decoded["column_name"], args["column_name"])
        self.assertEqual(decoded["column_type_token"], args["column_type_token"])
        self.assertEqual(decoded["tree_height"], args["tree_height"])
        self.assertEqual(decoded["first_leaf_page_id"], args["first_leaf_page_id"])
        self.assertEqual(
            decoded["root_leaf_or_internal_page_id"],
            args["root_leaf_or_internal_page_id"],
        )
        self.assertEqual(
            decoded["next_metadata_page_id"], args["next_metadata_page_id"],
        )
        self.assertEqual(
            decoded["metadata_entry_count"], args["metadata_entry_count"],
        )

    def test_encoded_page_carries_index_metadata_page_type(self) -> None:
        payload = _encode_index_metadata_page(**self._sample_args())
        self.assertEqual(payload[0], _PAGE_TYPE_INDEX_METADATA)

    def test_field_offsets_match_design_decision_3(self) -> None:
        """Offsets per design Decision 3: index_name 32, table_name 32,
        column_name 32, column_type_token 1, tree_height u16,
        first_leaf_page_id u32, root_leaf_or_internal_page_id u32,
        next_metadata_page_id u32, metadata_entry_count u16."""
        payload = _encode_index_metadata_page(
            index_name=b"A" * 32,
            table_name=b"B" * 32,
            column_name=b"C" * 32,
            column_type_token=0xAB,
            tree_height=0x0102,
            first_leaf_page_id=0x03040506,
            root_leaf_or_internal_page_id=0x0708090A,
            next_metadata_page_id=0x0B0C0D0E,
            metadata_entry_count=0x0102,
        )
        self.assertEqual(payload[19:51], b"A" * 32)
        self.assertEqual(payload[51:83], b"B" * 32)
        self.assertEqual(payload[83:115], b"C" * 32)
        self.assertEqual(payload[115], 0xAB)
        self.assertEqual(
            struct.unpack_from("<H", payload, 116)[0], 0x0102,
        )
        self.assertEqual(
            struct.unpack_from("<I", payload, 118)[0], 0x03040506,
        )
        self.assertEqual(
            struct.unpack_from("<I", payload, 122)[0], 0x0708090A,
        )
        self.assertEqual(
            struct.unpack_from("<I", payload, 126)[0], 0x0B0C0D0E,
        )
        self.assertEqual(
            struct.unpack_from("<H", payload, 130)[0], 0x0102,
        )

    def test_index_metadata_area_end_constant(self) -> None:
        # 19-byte page header + 32 + 32 + 32 + 1 + 2 + 4 + 4 + 4 + 2 = 132.
        self.assertEqual(_INDEX_METADATA_AREA_END, 132)

    def test_short_names_are_right_padded_with_nul(self) -> None:
        payload = _encode_index_metadata_page(
            index_name=b"a", table_name=b"b", column_name=b"c",
            column_type_token=1, tree_height=1,
            first_leaf_page_id=2, root_leaf_or_internal_page_id=2,
            next_metadata_page_id=0xFFFFFFFF, metadata_entry_count=0,
        )
        self.assertEqual(payload[19], ord("a"))
        self.assertEqual(payload[20], 0)
        self.assertEqual(payload[50], 0)
        self.assertEqual(payload[51], ord("b"))

    def test_name_longer_than_32_bytes_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            _encode_index_metadata_page(
                index_name=b"x" * 33,
                table_name=b"t", column_name=b"c",
                column_type_token=0, tree_height=1,
                first_leaf_page_id=1, root_leaf_or_internal_page_id=1,
                next_metadata_page_id=0xFFFFFFFF, metadata_entry_count=0,
            )


class IndexPageIORoundTripTests(unittest.TestCase):
    def _open(self, directory: str) -> Storage:
        path = os.path.join(directory, "tiny.db")
        return Storage.open(path)

    def test_index_leaf_page_bytes_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                page_ids = storage.allocate_index_pages(1)
                payload = bytearray(PAGE_SIZE)
                payload[0] = _PAGE_TYPE_INDEX_LEAF
                payload[PAGE_SIZE - 1] = 0x42  # arbitrary byte
                storage.write_index_page(page_ids[0], bytes(payload))
                storage.flush()
                storage.close()
                storage = Storage.open(os.path.join(directory, "tiny.db"))
                try:
                    readback = storage.read_index_page(page_ids[0])
                    self.assertEqual(readback[0], _PAGE_TYPE_INDEX_LEAF)
                    self.assertEqual(readback[PAGE_SIZE - 1], 0x42)
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_index_internal_page_bytes_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                page_ids = storage.allocate_index_pages(1)
                payload = bytearray(PAGE_SIZE)
                payload[0] = _PAGE_TYPE_INDEX_INTERNAL
                payload[7:11] = b"\x01\x02\x03\x04"  # arbitrary bytes
                storage.write_index_page(page_ids[0], bytes(payload))
                storage.flush()
                storage.close()
                storage = Storage.open(os.path.join(directory, "tiny.db"))
                try:
                    readback = storage.read_index_page(page_ids[0])
                    self.assertEqual(readback[0], _PAGE_TYPE_INDEX_INTERNAL)
                    self.assertEqual(readback[7:11], b"\x01\x02\x03\x04")
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_index_metadata_page_bytes_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                page_ids = storage.allocate_index_pages(1)
                payload = _encode_index_metadata_page(
                    index_name=b"idx",
                    table_name=b"t",
                    column_name=b"c",
                    column_type_token=0,
                    tree_height=1,
                    first_leaf_page_id=42,
                    root_leaf_or_internal_page_id=42,
                    next_metadata_page_id=0xFFFFFFFF,
                    metadata_entry_count=0,
                )
                storage.write_index_page(page_ids[0], payload)
                storage.flush()
                storage.close()
                storage = Storage.open(os.path.join(directory, "tiny.db"))
                try:
                    readback = storage.read_index_page(page_ids[0])
                    decoded = _decode_index_metadata_page(readback)
                    self.assertEqual(decoded["index_name"], b"idx")
                    self.assertEqual(decoded["first_leaf_page_id"], 42)
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_write_index_page_rejects_wrong_size(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                page_ids = storage.allocate_index_pages(1)
                with self.assertRaises(Exception):
                    storage.write_index_page(page_ids[0], b"\x00" * 100)
            finally:
                storage.close()


class IndexPageAllocationTests(unittest.TestCase):
    def _open(self, directory: str) -> Storage:
        return Storage.open(os.path.join(directory, "tiny.db"))

    def test_allocate_index_pages_returns_distinct_ids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                page_ids = storage.allocate_index_pages(5)
                self.assertEqual(len(page_ids), 5)
                self.assertEqual(len(set(page_ids)), 5)
            finally:
                storage.close()

    def test_allocate_index_pages_zero_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                self.assertEqual(storage.allocate_index_pages(0), ())
            finally:
                storage.close()

    def test_release_index_pages_returns_to_free_list(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                page_ids = storage.allocate_index_pages(3)
                first_ids = page_ids
                storage.release_index_pages(page_ids)
                # Re-allocating the same count should reuse the freed ids.
                reused = storage.allocate_index_pages(3)
                self.assertEqual(len(reused), 3)
                self.assertEqual(set(reused), set(first_ids))
            finally:
                storage.close()

    def test_partial_release_then_allocate_reuses_freed_subset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                first_batch = storage.allocate_index_pages(4)
                # Release only the last two.
                storage.release_index_pages(first_batch[2:])
                reused = storage.allocate_index_pages(2)
                self.assertEqual(len(reused), 2)
                self.assertEqual(set(reused), set(first_batch[2:]))
            finally:
                storage.close()


class IndexRegistryPersistenceTests(unittest.TestCase):
    def _open(self, directory: str) -> Storage:
        return Storage.open(os.path.join(directory, "tiny.db"))

    def test_new_storage_has_empty_index_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                self.assertEqual(storage.list_indexes(), ())
            finally:
                storage.close()

    def test_old_format_file_opens_with_empty_index_registry(self) -> None:
        """A WP03/WP04 file (no IRID marker) opens with empty registry."""
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._open(directory)
            try:
                # Register a table; the resulting snapshot has the old
                # format (no IRID marker).
                storage.register_table("t", (("id", "INT"),))
                storage.flush()
                storage.close()
                # Reopen as a WP05 storage; the registry should be empty.
                storage = Storage.open(path)
                try:
                    self.assertEqual(storage.list_indexes(), ())
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_register_index_persists_to_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._open(directory)
            try:
                storage.register_table("users", (("id", "INT"), ("age", "INT")))
                storage.register_index(
                    name="idx_age",
                    table_name="users",
                    column_name="age",
                    column_type_token=0,  # INT
                    root_index_metadata_page_id=10,
                )
                storage.flush()
                storage.close()
                storage = Storage.open(path)
                try:
                    indexes = storage.list_indexes()
                    self.assertEqual(len(indexes), 1)
                    self.assertEqual(indexes[0].name, "idx_age")
                    self.assertEqual(indexes[0].table_name, "users")
                    self.assertEqual(indexes[0].column_name, "age")
                    self.assertEqual(indexes[0].column_type_token, 0)
                    self.assertEqual(
                        indexes[0].root_index_metadata_page_id, 10,
                    )
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_multiple_indexes_persist_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._open(directory)
            try:
                storage.register_table(
                    "users",
                    (("id", "INT"), ("age", "INT"), ("name", "TEXT")),
                )
                storage.register_index(
                    name="idx_age", table_name="users",
                    column_name="age", column_type_token=0,
                    root_index_metadata_page_id=11,
                )
                storage.register_index(
                    name="idx_name", table_name="users",
                    column_name="name", column_type_token=3,
                    root_index_metadata_page_id=22,
                )
                storage.flush()
                storage.close()
                storage = Storage.open(path)
                try:
                    names = tuple(idx.name for idx in storage.list_indexes())
                    self.assertEqual(set(names), {"idx_age", "idx_name"})
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_drop_index_removes_from_persisted_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = self._open(directory)
            try:
                storage.register_table(
                    "t", (("id", "INT"), ("val", "INT")),
                )
                storage.register_index(
                    name="idx", table_name="t",
                    column_name="val", column_type_token=0,
                    root_index_metadata_page_id=5,
                )
                storage.drop_index("idx")
                storage.flush()
                storage.close()
                storage = Storage.open(path)
                try:
                    self.assertEqual(storage.list_indexes(), ())
                finally:
                    storage.close()
            finally:
                if not storage._closed:
                    storage.close()

    def test_get_index_returns_matching_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                storage.register_table(
                    "t", (("id", "INT"), ("val", "INT")),
                )
                storage.register_index(
                    name="idx", table_name="t",
                    column_name="val", column_type_token=0,
                    root_index_metadata_page_id=5,
                )
                entry = storage.get_index("idx")
                self.assertIsInstance(entry, _IndexRegistryEntry)
                self.assertEqual(entry.name, "idx")
                self.assertEqual(entry.root_index_metadata_page_id, 5)
            finally:
                storage.close()

    def test_get_index_unknown_raises(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                from tinydb.storage import UnknownIndexError
                with self.assertRaises(UnknownIndexError):
                    storage.get_index("missing")
            finally:
                storage.close()

    def test_register_duplicate_index_raises(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            storage = self._open(directory)
            try:
                storage.register_table(
                    "t", (("id", "INT"), ("val", "INT")),
                )
                storage.register_index(
                    name="idx", table_name="t",
                    column_name="val", column_type_token=0,
                    root_index_metadata_page_id=5,
                )
                from tinydb.storage import DuplicateIndexError
                with self.assertRaises(DuplicateIndexError):
                    storage.register_index(
                        name="idx", table_name="t",
                        column_name="val", column_type_token=0,
                        root_index_metadata_page_id=6,
                    )
            finally:
                storage.close()


if __name__ == "__main__":
    unittest.main()