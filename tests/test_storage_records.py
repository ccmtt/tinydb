"""Tests for storage page layout and strict binary record serialization.

Covers task 2.3 of the wp03 change.
"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest

from tinydb.storage import (
    NO_NEXT_PAGE,
    PAGE_SIZE,
    Storage,
    _ColumnSpec,
    _compute_slot_size,
    _empty_page_bytes,
    _new_data_page,
    _page_type,
    _PAGE_TYPE_DATA,
    _read_slot_directory,
    _write_slot_directory,
    deserialize_row,
    serialize_row,
)


class PageHeaderTests(unittest.TestCase):
    def test_empty_page_is_4096_bytes_and_type_data(self) -> None:
        payload = _empty_page_bytes(page_id=1)
        self.assertEqual(len(payload), PAGE_SIZE)
        self.assertEqual(_page_type(payload), _PAGE_TYPE_DATA)

    def test_new_data_page_carries_correct_table_id_and_chain(self) -> None:
        payload, slots = _new_data_page(
            page_id=2, table_id=1234, slot_size=64,
        )
        self.assertEqual(len(payload), PAGE_SIZE)
        fields = struct.unpack_from("<BHIIHHI", payload, 0)
        page_type, _flags, table_id, next_data_page, slot_count, free_offset, _lsn = fields
        self.assertEqual(page_type, _PAGE_TYPE_DATA)
        self.assertEqual(table_id, 1234)
        self.assertEqual(next_data_page, NO_NEXT_PAGE)
        self.assertGreater(slot_count, 0)
        self.assertGreaterEqual(free_offset, 19)
        self.assertEqual(len(slots), slot_count)
        for slot in slots:
            self.assertTrue(slot.free)
            self.assertEqual(slot.length, 64)

    def test_slot_directory_round_trip(self) -> None:
        payload, slots = _new_data_page(
            page_id=3, table_id=7, slot_size=48,
        )
        free_offset, slots_read = _read_slot_directory(payload)
        self.assertEqual(slots_read, slots)
        # Make slot 0 live with a proper rowid header, and fill the rest
        # of its data area with a marker pattern. Other slots stay free.
        slots_read[0].free = False
        slots_read[0].rowid = 1
        struct.pack_into("<Q", payload, slots_read[0].offset, 1)  # rowid=1
        for byte in range(8, slots_read[0].length):
            payload[slots_read[0].offset + byte] = 0xAB
        # Fill the rest of the data area (other slots) with a marker
        # for bytewise verification.
        for index, slot in enumerate(slots_read):
            if index == 0:
                continue
            for byte in range(slot.length):
                payload[slot.offset + byte] = (index * 31 + byte) & 0xFF
        buf = bytearray(payload)
        _write_slot_directory(buf, free_offset, slots_read)
        _, slots_read_2 = _read_slot_directory(bytes(buf))
        self.assertEqual(slots_read_2[0].free, False)
        self.assertEqual(slots_read_2[0].rowid, 1)
        for index, slot in enumerate(slots_read_2):
            with self.subTest(slot=index):
                for byte in range(slot.length):
                    if index == 0 and byte == 0:
                        # rowid=1 in little-endian u64: byte 0 is 1.
                        expected = 1
                    elif index == 0 and byte < 8:
                        expected = 0
                    elif index == 0:
                        expected = 0xAB
                    else:
                        expected = (index * 31 + byte) & 0xFF
                    self.assertEqual(
                        buf[slot.offset + byte], expected
                    )


class RecordSerializationTests(unittest.TestCase):
    def test_int_round_trip(self) -> None:
        specs = (("a", "INT"),)
        for value in (0, 1, -1, 2 ** 40, -(2 ** 40), 2 ** 62, -(2 ** 62)):
            with self.subTest(value=value):
                row = serialize_row(1, specs, (value,))
                self.assertEqual(len(row), 8 + 2 + 2 + 1 + 8)
                rowid, values = deserialize_row(specs, row)
                self.assertEqual(rowid, 1)
                self.assertEqual(values, (value,))

    def test_float_round_trip(self) -> None:
        specs = (("a", "FLOAT"),)
        for value in (0.0, 1.5, -3.14, 1e100, -1e-100):
            with self.subTest(value=value):
                row = serialize_row(7, specs, (value,))
                rowid, values = deserialize_row(specs, row)
                self.assertEqual(rowid, 7)
                self.assertEqual(values, (value,))

    def test_bool_round_trip(self) -> None:
        specs = (("a", "BOOL"),)
        for value in (True, False):
            with self.subTest(value=value):
                row = serialize_row(11, specs, (value,))
                rowid, values = deserialize_row(specs, row)
                self.assertEqual(rowid, 11)
                self.assertEqual(values, (value,))

    def test_text_round_trip(self) -> None:
        specs = (("a", "TEXT"),)
        for value in ("", "hello", "中文", "with 'apostrophe' and \nnewline"):
            with self.subTest(value=value):
                row = serialize_row(99, specs, (value,))
                rowid, values = deserialize_row(specs, row)
                self.assertEqual(rowid, 99)
                self.assertEqual(values, (value,))

    def test_null_round_trip(self) -> None:
        specs = (("a", "INT"), ("b", "TEXT"), ("c", "BOOL"))
        row = serialize_row(5, specs, (None, None, None))
        self.assertEqual(len(row), 8 + 2 + 2 + 1)  # header only, no value bytes
        rowid, values = deserialize_row(specs, row)
        self.assertEqual(rowid, 5)
        self.assertEqual(values, (None, None, None))

    def test_mixed_types_round_trip(self) -> None:
        specs = (
            ("id", "INT"),
            ("name", "TEXT"),
            ("score", "FLOAT"),
            ("active", "BOOL"),
        )
        values = (42, "Ada", 3.14, True)
        row = serialize_row(2, specs, values)
        rowid, decoded = deserialize_row(specs, row)
        self.assertEqual(rowid, 2)
        self.assertEqual(decoded, values)

    def test_reject_bool_passed_to_int_slot(self) -> None:
        with self.assertRaises(ValueError):
            serialize_row(1, (("a", "INT"),), (True,))

    def test_reject_str_passed_to_text_slot_with_wrong_type(self) -> None:
        with self.assertRaises(ValueError):
            serialize_row(1, (("a", "TEXT"),), (123,))

    def test_compute_slot_size_accounts_for_text_budget(self) -> None:
        slot_no_text = _compute_slot_size(
            (_ColumnSpec("a", "INT"), _ColumnSpec("b", "BOOL")), 0
        )
        slot_with_text = _compute_slot_size(
            (_ColumnSpec("a", "INT"), _ColumnSpec("b", "TEXT")), 256
        )
        # Row header: rowid(8) + column_count(2) + bitmap_bytes(2) + bitmap(1) = 13
        # + INT(8) + BOOL(1) = 22
        self.assertEqual(slot_no_text, 13 + 8 + 1)
        # + TEXT length prefix(4) + TEXT budget(256) = 13 + 8 + 4 + 256 = 281
        self.assertEqual(slot_with_text, 13 + 8 + 4 + 256)


class RowTooLargeErrorTests(unittest.TestCase):
    def test_append_row_rejects_payload_exceeding_slot(self) -> None:
        from tinydb.storage import RowTooLargeError

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                storage.register_table(
                    "t", (("payload", "TEXT"),), max_text_bytes=32
                )
                with self.assertRaises(RowTooLargeError):
                    storage.append_row(
                        "t",
                        serialize_row(1, (("payload", "TEXT"),), ("x" * 64,)),
                    )
            finally:
                storage.close()


if __name__ == "__main__":
    unittest.main()
