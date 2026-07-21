"""Tests for the TransactionManager commit path (WP06 Section 6).

Exercises ``TransactionManager.commit`` against an on-disk
``Storage`` instance. The tests cover the happy path (commit after
``INSERT``, explicit ``BEGIN ... INSERT ... COMMIT``) and the failure
paths (commit from ``Idle`` / ``Committed`` / ``Aborted``, commit on a
non-current transaction, commit with a forced ``wal_append`` error).

The DML helper routes ``storage.append_row`` inside an explicit
transaction context so the storage buffer records the new row's page
and the catalog snapshot is updated in memory; the commit phase then
flushes those bytes to ``.db`` and truncates the WAL.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb.storage import (
    Storage,
    StorageIOError,
    serialize_row,
)
from tinydb.transaction import (
    RecordDecoder,
    RecordEncoder,
    TransactionConflictError,
    TransactionManager,
    TransactionState,
    TransactionStateError,
)


def _open_storage_with_manager():
    directory = tempfile.mkdtemp(prefix="tinydb-tx-commit-")
    path = os.path.join(directory, "tiny.db")
    storage = Storage.open(path)
    storage.register_table(
        "users",
        (("id", "INT"), ("name", "TEXT")),
        max_text_bytes=128,
    )
    manager = TransactionManager(storage)
    return manager, storage, directory


def _cleanup(directory: str) -> None:
    import shutil

    shutil.rmtree(directory, ignore_errors=True)


def _encode_row(rowid: int, id_value: int, name: str) -> bytes:
    """Serialize a row using the storage layer's strict binary layout."""
    return serialize_row(
        rowid,
        (("id", "INT"), ("name", "TEXT")),
        (id_value, name),
    )


class CommitHappyPathTests(unittest.TestCase):
    """Tasks 6.2(a)(b)(c): commit after DML writes bytes; WAL truncates."""

    def test_commit_writes_row_bytes_to_dot_db(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            rowid = storage.append_row(
                "users", _encode_row(0, 1, "alice")
            )
            manager.commit(tx)
            self.assertEqual(manager.state, TransactionState.Committed)
            # After commit, a fresh read iterates the persisted row.
            rows = list(storage.iter_rows("users"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], rowid)
            self.assertEqual(storage.get_table_row_count("users"), 1)
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_truncates_wal_to_start_lsn(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "bob"))
            manager.commit(tx)
            self.assertEqual(manager.state, TransactionState.Committed)
            # WAL was truncated to tx.start_lsn; iter from there yields
            # no body, and the file length is 0.
            wal_path = storage._wal_path()
            self.assertTrue(os.path.exists(wal_path))
            self.assertEqual(os.path.getsize(wal_path), 0)
            self.assertEqual(list(storage.wal_iter_from(0)), [])
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_record_round_trips_through_wal_iter(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "carol"))
            start_lsn = tx.start_lsn
            manager.commit(tx)
            # After commit truncates the WAL to ``start_lsn``, append a
            # CommitRecord and verify ``wal_iter_from(start_lsn)`` yields
            # exactly that CommitRecord with the recorded LSN.
            commit_body = RecordEncoder.encode_commit_record(tx.tx_id, 0)
            commit_lsn = storage.wal_append(commit_body)
            bodies = list(storage.wal_iter_from(start_lsn))
            self.assertEqual(len(bodies), 1)
            record = RecordDecoder.decode(bodies[0])
            self.assertEqual(record.kind, "CommitRecord")
            self.assertEqual(record.tx_id, tx.tx_id)
            self.assertEqual(record.commit_lsn, commit_lsn)
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_returns_to_committed_state(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            manager.commit(tx)
            self.assertEqual(manager.state, TransactionState.Committed)
            self.assertIsNone(manager.current_tx)
        finally:
            storage.close()
            _cleanup(directory)


class CommitFailureTests(unittest.TestCase):
    """Tasks 6.3(a)(b)(c): commit from wrong state / non-current tx / OS error."""

    def test_commit_from_idle_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            from tinydb.transaction import Transaction

            fake_tx = Transaction(
                tx_id=1,
                state=TransactionState.Active,
                start_lsn=0,
                write_set=(),
                read_snapshot=None,
                page_dirtied=frozenset(),
                is_explicit=True,
            )
            with self.assertRaises(TransactionStateError):
                manager.commit(fake_tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_from_committed_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            manager.commit(tx)
            self.assertEqual(manager.state, TransactionState.Committed)
            with self.assertRaises(TransactionStateError):
                manager.commit(tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_from_aborted_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            manager.rollback(tx)
            self.assertEqual(manager.state, TransactionState.Aborted)
            with self.assertRaises(TransactionStateError):
                manager.commit(tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_on_non_current_tx_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            manager.commit(tx1)
            tx2 = manager.begin()
            # tx1 is no longer current (current is tx2).
            with self.assertRaises(TransactionStateError):
                manager.commit(tx1)
        finally:
            storage.close()
            _cleanup(directory)

    def test_commit_with_wal_append_os_error_raises_conflict_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "dave"))
            original_append = storage.wal_append

            def failing_append(_record_bytes):
                # Commit attempts to append a single CommitRecord;
                # simulate an OS failure on that append.
                raise StorageIOError("simulated commit OS error")

            storage.wal_append = failing_append  # type: ignore[assignment]
            try:
                with self.assertRaises(TransactionConflictError):
                    manager.commit(tx)
                # State remains Active so the caller can retry or rollback.
                self.assertEqual(manager.state, TransactionState.Active)
            finally:
                storage.wal_append = original_append  # type: ignore[assignment]
        finally:
            storage.close()
            _cleanup(directory)


class CommitSurvivesRestartTests(unittest.TestCase):
    """Tasks 6.2(d): committed rows survive a Database-level reopen."""

    def test_committed_rows_are_persisted_to_disk(self) -> None:
        directory = tempfile.mkdtemp(prefix="tinydb-tx-commit-restart-")
        try:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            storage.register_table(
                "users",
                (("id", "INT"), ("name", "TEXT")),
                max_text_bytes=64,
            )
            manager = TransactionManager(storage)
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 42, ""))
            manager.commit(tx)
            storage.close()

            # Reopen and verify the row is on disk.
            storage2 = Storage.open(path)
            try:
                rows = list(storage2.iter_rows("users"))
                self.assertEqual(len(rows), 1)
                self.assertEqual(storage2.get_table_row_count("users"), 1)
            finally:
                storage2.close()
        finally:
            import shutil

            shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()