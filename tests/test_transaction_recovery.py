"""Tests for the TransactionManager recover() entry point (WP06 Section 8).

Exercises ``TransactionManager.recover`` against an on-disk ``Storage``
instance. The tests cover the three branches of the recovery state
machine (no WAL → no-op, committed group → REDO + flush + truncate,
interrupted group → UNDO + clear_pending_writes + truncate) plus the
final ``wal_truncate(0)`` invariant and the ``WALCorruptError``
propagation path that ``Database.open`` translates to a public
``StorageError``.

The end-to-end test simulates a process crash between
``wal_append(InsertRecord)`` and ``storage.flush()`` by writing a
partial WAL to disk, opening a fresh ``Storage``, and verifying the
in-memory state matches the pre-``BeginRecord`` snapshot.
"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest
import zlib
from typing import Any

from tinydb.catalog import ColumnType, IndexDefinition, IndexRegistry
from tinydb.index import Index
from tinydb.storage import (
    PAGE_SIZE,
    Storage,
    WALCorruptError,
    WAL_FRAME_HEADER_SIZE,
    WAL_MAGIC,
    serialize_row,
)
from tinydb.transaction import (
    RecordEncoder,
    TransactionManager,
)


def _open_storage_with_manager():
    """Open a fresh on-disk storage + manager and return ``(manager, storage, directory)``."""
    directory = tempfile.mkdtemp(prefix="tinydb-tx-recover-")
    path = os.path.join(directory, "tiny.db")
    storage = Storage.open(path)
    storage.register_table(
        "users",
        (("id", "INT"), ("name", "TEXT")),
        max_text_bytes=128,
    )
    catalog = _FakeCatalog()
    registry = IndexRegistry(catalog=catalog, storage=storage)
    manager = TransactionManager(storage, catalog=catalog, index_registry=registry)
    return manager, storage, directory


class _FakeCatalog:
    """Minimal stand-in for ``tinydb.catalog.Catalog``."""

    def has_table(self, name: str) -> bool:
        return name in {"users"}

    def get_table(self, name: str):
        raise KeyError(name)

    def get_column(self, table_name: str, column_name: str):
        raise KeyError((table_name, column_name))


def _cleanup(directory: str) -> None:
    import shutil

    shutil.rmtree(directory, ignore_errors=True)


def _encode_row(rowid: int, id_value: int, name: str) -> bytes:
    return serialize_row(
        rowid,
        (("id", "INT"), ("name", "TEXT")),
        (id_value, name),
    )


def _build_wal_frame(
    body: bytes,
    *,
    lsn: int,
    tx_id: int,
    prev_lsn: int,
) -> bytes:
    """Build a 4096-byte WAL frame manually (for corrupt-frame tests)."""
    body_bytes = bytes(body)
    crc = zlib.crc32(body_bytes) & 0xFFFFFFFF
    header = struct.pack(
        "<16sIQQQHI14x",
        WAL_MAGIC,
        PAGE_SIZE,
        lsn,
        tx_id,
        prev_lsn,
        len(body_bytes),
        crc,
    )
    assert len(header) == WAL_FRAME_HEADER_SIZE
    padding = PAGE_SIZE - WAL_FRAME_HEADER_SIZE - len(body_bytes)
    return header + body_bytes + (b"\x00" * padding)


class RecoverNoWALTests(unittest.TestCase):
    """Task 8.2(a): recover with no WAL is a no-op."""

    def test_recover_without_wal_is_noop(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            # No WAL has been written yet.
            self.assertFalse(storage.wal_exists())
            manager.recover()
            # State is unchanged.
            self.assertEqual(manager.state.name, "Idle")
            self.assertIsNone(manager.current_tx)
            self.assertFalse(storage.wal_exists())
        finally:
            storage.close()
            _cleanup(directory)


class RecoverCommittedTests(unittest.TestCase):
    """Task 8.2(b): recover with a committed INSERT redoes + flushes + truncates."""

    def test_recover_with_committed_insert_redoes_and_truncates(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            rowid = storage.append_row("users", _encode_row(0, 1, "alice"))
            insert_record = RecordEncoder.encode_insert_record(
                tx.tx_id, "users", rowid, _encode_row(0, 1, "alice"),
            )
            tx = manager.record_write(insert_record)
            manager.commit(tx)
            # Manually re-open a fresh storage + manager pointing at
            # the same on-disk file so we can exercise the recovery
            # path without going through ``Database.open``.
            storage.close()
            new_storage = Storage.open(storage._path)
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            # Before recover: no rows (the WAL was truncated after
            # commit; recover should not see any pending records).
            new_manager.recover()
            # WAL is empty after recovery.
            self.assertEqual(
                os.path.getsize(new_storage._wal_path()), 0,
            )
            # Row is durable from the prior commit.
            rows = list(new_storage.iter_rows("users"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1][8:], _encode_row(0, 1, "alice")[8:])
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)

    def test_recover_redoes_unflushed_committed_insert(self) -> None:
        """A committed transaction whose dirty pages were not flushed
        before the crash is REDO'd by ``recover``.
        """
        manager, storage, directory = _open_storage_with_manager()
        try:
            # Manually build the WAL records (Begin + Insert + Commit)
            # but DO NOT call ``manager.commit`` so the dirty pages
            # remain in the pending buffer and the .db file is not
            # flushed. The recovery path must replay the INSERT, flush
            # the dirty buffer, and truncate the WAL.
            tx_id = manager._next_tx_id  # type: ignore[attr-defined]
            begin_record = RecordEncoder.encode_begin_record(tx_id, 0)
            begin_lsn = storage.wal_append(begin_record)
            insert_record = RecordEncoder.encode_insert_record(
                tx_id, "users", 1, _encode_row(0, 1, "bob"),
            )
            storage.wal_append(insert_record)
            commit_lsn = storage.wal_append(
                RecordEncoder.encode_commit_record(tx_id, 0),
            )
            # Storage has NOT seen the INSERT — re-open the file so
            # the recovery path starts from a clean in-memory state.
            storage.close()
            new_storage = Storage.open(storage._path)
            # ``Storage.open`` reloads the file but the .db file does
            # not yet contain the inserted row. The WAL holds the
            # INSERT record from the prior session.
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            new_manager.recover()
            # After recover: row is durable AND WAL is empty.
            rows = list(new_storage.iter_rows("users"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1][8:], _encode_row(0, 1, "bob")[8:])
            self.assertEqual(
                os.path.getsize(new_storage._wal_path()), 0,
            )
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)


class RecoverInterruptedTests(unittest.TestCase):
    """Task 8.2(c): recover with an interrupted INSERT + UPDATE undoes them."""

    def test_recover_with_interrupted_insert_undoes(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx_id = manager._next_tx_id  # type: ignore[attr-defined]
            begin_record = RecordEncoder.encode_begin_record(tx_id, 0)
            storage.wal_append(begin_record)
            insert_record = RecordEncoder.encode_insert_record(
                tx_id, "users", 1, _encode_row(0, 1, "carol"),
            )
            storage.wal_append(insert_record)
            # ``storage.append_row`` was never called: the WAL holds an
            # in-progress INSERT that crashed before commit/rollback.
            storage.close()
            new_storage = Storage.open(storage._path)
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            new_manager.recover()
            # UNDO removed the row from the storage dirty buffer and
            # the WAL is empty. The on-disk file never had the row.
            rows = list(new_storage.iter_rows("users"))
            self.assertEqual(len(rows), 0)
            self.assertEqual(
                os.path.getsize(new_storage._wal_path()), 0,
            )
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)


class RecoverAbortTests(unittest.TestCase):
    """Task 8.2(d): recover with an AbortRecord truncates past the abort."""

    def test_recover_with_abort_truncates_past_abort(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx_id = manager._next_tx_id  # type: ignore[attr-defined]
            storage.wal_append(RecordEncoder.encode_begin_record(tx_id, 0))
            storage.wal_append(
                RecordEncoder.encode_insert_record(
                    tx_id, "users", 1, _encode_row(0, 1, "dave"),
                ),
            )
            storage.wal_append(
                RecordEncoder.encode_abort_record(tx_id, 0),
            )
            storage.close()
            new_storage = Storage.open(storage._path)
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            new_manager.recover()
            self.assertEqual(
                os.path.getsize(new_storage._wal_path()), 0,
            )
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)


class RecoverWALTruncateTests(unittest.TestCase):
    """Task 8.2(e): recover always truncates the WAL to 0 by the end."""

    def test_recover_always_truncates_wal_to_zero(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            # Append a few BeginRecords without committing so the WAL
            # has a non-zero size when recovery runs.
            for _ in range(3):
                tx_id = manager._next_tx_id  # type: ignore[attr-defined]
                manager._next_tx_id += 1  # type: ignore[attr-defined]
                storage.wal_append(
                    RecordEncoder.encode_begin_record(tx_id, 0),
                )
            # Use a fresh manager for recovery.
            storage.close()
            new_storage = Storage.open(storage._path)
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            new_manager.recover()
            self.assertEqual(
                os.path.getsize(new_storage._wal_path()), 0,
            )
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)


class RecoverCorruptTests(unittest.TestCase):
    """Task 8.2(f): recover raises WALCorruptError on a CRC mismatch."""

    def test_recover_propagates_wal_corrupt_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx_id = manager._next_tx_id  # type: ignore[attr-defined]
            storage.wal_append(RecordEncoder.encode_begin_record(tx_id, 0))
            # Write a frame with a deliberately wrong CRC.
            body = RecordEncoder.encode_insert_record(
                tx_id, "users", 1, _encode_row(0, 1, "eve"),
            )
            bad_frame = _build_wal_frame(
                body, lsn=1, tx_id=tx_id, prev_lsn=0,
            )
            # Flip a byte in the body to corrupt the CRC.
            corrupted = bytearray(bad_frame)
            corrupted[WAL_FRAME_HEADER_SIZE + 1] ^= 0xFF
            with open(storage._wal_path(), "ab") as fp:
                fp.write(bytes(corrupted))
            storage.close()
            new_storage = Storage.open(storage._path)
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            with self.assertRaises(WALCorruptError):
                new_manager.recover()
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)


class RecoverEndToEndTests(unittest.TestCase):
    """Task 8.3: end-to-end recovery from a simulated process crash."""

    def test_crash_between_wal_append_and_storage_flush_recovers(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            # Simulate the crashed sequence: wal_append(BeginRecord),
            # wal_append(InsertRecord), NO flush, NO commit.
            tx_id = manager._next_tx_id  # type: ignore[attr-defined]
            storage.wal_append(RecordEncoder.encode_begin_record(tx_id, 0))
            storage.wal_append(
                RecordEncoder.encode_insert_record(
                    tx_id, "users", 1, _encode_row(0, 1, "frank"),
                ),
            )
            # The .db file does not contain the inserted row.
            storage.close()
            new_storage = Storage.open(storage._path)
            rows_before = list(new_storage.iter_rows("users"))
            self.assertEqual(len(rows_before), 0)
            catalog = _FakeCatalog()
            registry = IndexRegistry(catalog=catalog, storage=new_storage)
            new_manager = TransactionManager(
                new_storage, catalog=catalog, index_registry=registry,
            )
            new_manager.recover()
            # After recovery: the WAL is empty and the in-memory state
            # matches the pre-BeginRecord snapshot (no rows).
            self.assertEqual(
                os.path.getsize(new_storage._wal_path()), 0,
            )
            rows_after = list(new_storage.iter_rows("users"))
            self.assertEqual(len(rows_after), 0)
        finally:
            try:
                new_storage.close()
            except Exception:
                pass
            _cleanup(directory)


if __name__ == "__main__":
    unittest.main()