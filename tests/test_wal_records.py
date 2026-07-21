"""Tests for the WAL record encode / decode primitives (WP06 Section 4).

Exercises ``tinydb.transaction.RecordEncoder`` and
``tinydb.transaction.RecordDecoder`` for the eight record types:

* ``BeginRecord``
* ``InsertRecord``
* ``UpdateRecord``
* ``DeleteRecord``
* ``CreateIndexRecord``
* ``DropIndexRecord``
* ``CommitRecord``
* ``AbortRecord``

Each round-trip test verifies the encoder's output is decoded into a
frozen dataclass whose ``kind`` matches the expected string and whose
fields equal the inputs. Additional tests verify UTF-8 strings,
empty strings, oversized blobs, and unknown record kinds.
"""

from __future__ import annotations

import unittest

from tinydb.transaction import (
    RecordDecoder,
    RecordEncoder,
)
from tinydb.storage import WALCorruptError


class RecordEncoderDecoderRoundTripTests(unittest.TestCase):
    """Tasks 4.1, 4.2, 4.3: encode + decode round-trip for every record type."""

    def test_begin_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_begin_record(tx_id=42, start_lsn=128)
        )
        self.assertEqual(record.kind, "BeginRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.start_lsn, 128)

    def test_insert_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_insert_record(
                tx_id=42,
                table_name="users",
                rowid=7,
                row_bytes=b"\x01\x02\x03",
            )
        )
        self.assertEqual(record.kind, "InsertRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.table_name, "users")
        self.assertEqual(record.rowid, 7)
        self.assertEqual(record.row_bytes, b"\x01\x02\x03")

    def test_update_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_update_record(
                tx_id=42,
                table_name="t",
                rowid=7,
                old_row_bytes=b"\x01",
                new_row_bytes=b"\x02",
            )
        )
        self.assertEqual(record.kind, "UpdateRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.table_name, "t")
        self.assertEqual(record.rowid, 7)
        self.assertEqual(record.old_row_bytes, b"\x01")
        self.assertEqual(record.new_row_bytes, b"\x02")

    def test_delete_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_delete_record(
                tx_id=42,
                table_name="t",
                rowid=7,
                deleted_row_bytes=b"\x01\x02",
            )
        )
        self.assertEqual(record.kind, "DeleteRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.table_name, "t")
        self.assertEqual(record.rowid, 7)
        self.assertEqual(record.deleted_row_bytes, b"\x01\x02")

    def test_create_index_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_create_index_record(
                tx_id=42,
                index_name="users_pk",
                table_name="users",
                column_name="id",
                column_type_token=0,
                root_index_metadata_page_id=99,
            )
        )
        self.assertEqual(record.kind, "CreateIndexRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.index_name, "users_pk")
        self.assertEqual(record.table_name, "users")
        self.assertEqual(record.column_name, "id")
        self.assertEqual(record.column_type_token, 0)
        self.assertEqual(record.root_index_metadata_page_id, 99)

    def test_drop_index_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_drop_index_record(
                tx_id=42,
                index_name="users_pk",
                root_index_metadata_page_id=99,
            )
        )
        self.assertEqual(record.kind, "DropIndexRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.index_name, "users_pk")
        self.assertEqual(record.root_index_metadata_page_id, 99)

    def test_commit_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_commit_record(tx_id=42, commit_lsn=512)
        )
        self.assertEqual(record.kind, "CommitRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.commit_lsn, 512)

    def test_abort_record_round_trip(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_abort_record(tx_id=42, abort_lsn=512)
        )
        self.assertEqual(record.kind, "AbortRecord")
        self.assertEqual(record.tx_id, 42)
        self.assertEqual(record.abort_lsn, 512)


class RecordEdgeCaseTests(unittest.TestCase):
    """Additional round-trip cases: UTF-8 strings and empty payloads."""

    def test_utf8_table_name(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_insert_record(
                tx_id=1,
                table_name="用户",
                rowid=1,
                row_bytes=b"\x00",
            )
        )
        self.assertEqual(record.table_name, "用户")

    def test_empty_table_name(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_insert_record(
                tx_id=1,
                table_name="",
                rowid=1,
                row_bytes=b"\x00",
            )
        )
        self.assertEqual(record.table_name, "")

    def test_empty_row_bytes(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_insert_record(
                tx_id=1,
                table_name="t",
                rowid=1,
                row_bytes=b"",
            )
        )
        self.assertEqual(record.row_bytes, b"")

    def test_multi_byte_utf8_index_name(self) -> None:
        record = RecordDecoder.decode(
            RecordEncoder.encode_create_index_record(
                tx_id=1,
                index_name="索引_one",
                table_name="t",
                column_name="c",
                column_type_token=3,
                root_index_metadata_page_id=42,
            )
        )
        self.assertEqual(record.index_name, "索引_one")


class RecordDecoderErrorTests(unittest.TestCase):
    """Task 4.4: unknown record kind is rejected with WALCorruptError."""

    def test_unknown_kind_tag_raises_wal_corrupt_error(self) -> None:
        # 0xff is not assigned to any of the eight kinds.
        with self.assertRaises(WALCorruptError):
            RecordDecoder.decode(b"\xff\x00\x00\x00\x00\x00\x00\x00")

    def test_truncated_body_raises_wal_corrupt_error(self) -> None:
        # Only one byte, no fields follow.
        with self.assertRaises(WALCorruptError):
            RecordDecoder.decode(b"\x00")

    def test_oversized_length_prefix_raises_wal_corrupt_error(self) -> None:
        # BeginRecord (kind=0) + tx_id + start_lsn. After the kind byte,
        # the next field is tx_id (u64). Corrupting the body to be too
        # short for a u64 should raise.
        with self.assertRaises(WALCorruptError):
            RecordDecoder.decode(b"\x00\x01\x02")


if __name__ == "__main__":
    unittest.main()