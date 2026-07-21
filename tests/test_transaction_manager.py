"""Tests for the TransactionManager lifecycle coordinator (WP06 Section 5).

Exercises ``tinydb.transaction.TransactionManager.begin`` and
``TransactionManager.current_or_begin`` against an on-disk
``tinydb.storage.Storage`` instance. The tests cover the four state
transitions out of ``Idle`` / ``Committed`` / ``Aborted`` /
``Active``, the ``is_explicit`` contract, and the failure path
triggered by a forced ``wal_append`` error.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb.storage import Storage, StorageIOError
from tinydb.transaction import (
    Transaction,
    TransactionConflictError,
    TransactionManager,
    TransactionState,
    TransactionStateError,
)


def _open_storage_with_manager():
    """Open a fresh on-disk storage + manager and return ``(manager, directory)``."""
    directory = tempfile.mkdtemp(prefix="tinydb-tx-mgr-")
    path = os.path.join(directory, "tiny.db")
    storage = Storage.open(path)
    manager = TransactionManager(storage)
    return manager, storage, directory


def _cleanup(directory: str) -> None:
    import shutil

    shutil.rmtree(directory, ignore_errors=True)


class BeginFromIdleTests(unittest.TestCase):
    """Tasks 5.2(a)(b)(g), 5.4(a)(b): begin from Idle / Committed / Aborted."""

    def test_begin_from_idle_transitions_to_active(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            self.assertEqual(manager.state, TransactionState.Active)
            self.assertIsInstance(tx, Transaction)
            self.assertEqual(tx.state, TransactionState.Active)
            self.assertGreater(tx.tx_id, 0)
        finally:
            storage.close()
            _cleanup(directory)

    def test_begin_appends_begin_record(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            bodies = list(storage.wal_iter_from(0))
            self.assertEqual(len(bodies), 1)
            # The body must decode to a BeginRecord with tx_id == tx.tx_id.
            from tinydb.transaction import RecordDecoder

            record = RecordDecoder.decode(bodies[0])
            self.assertEqual(record.kind, "BeginRecord")
            self.assertEqual(record.tx_id, tx.tx_id)
        finally:
            storage.close()
            _cleanup(directory)

    def test_begin_from_committed_succeeds(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            manager.commit(tx1)
            self.assertEqual(manager.state, TransactionState.Committed)
            tx2 = manager.begin()
            self.assertEqual(manager.state, TransactionState.Active)
            self.assertNotEqual(tx1.tx_id, tx2.tx_id)
        finally:
            storage.close()
            _cleanup(directory)

    def test_begin_from_aborted_succeeds(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            manager.rollback(tx1)
            self.assertEqual(manager.state, TransactionState.Aborted)
            tx2 = manager.begin()
            self.assertEqual(manager.state, TransactionState.Active)
            self.assertNotEqual(tx1.tx_id, tx2.tx_id)
        finally:
            storage.close()
            _cleanup(directory)

    def test_begin_returns_is_explicit_true(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            self.assertTrue(tx.is_explicit)
        finally:
            storage.close()
            _cleanup(directory)


class BeginFromActiveTests(unittest.TestCase):
    """Tasks 5.2(c), 5.4(c): begin from Active raises TransactionStateError."""

    def test_begin_from_active_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            manager.begin()
            self.assertEqual(manager.state, TransactionState.Active)
            with self.assertRaises(TransactionStateError):
                manager.begin()
        finally:
            storage.close()
            _cleanup(directory)


class BeginFailureTests(unittest.TestCase):
    """Tasks 5.2(d), 5.4(f): wal_append failure raises TransactionConflictError."""

    def test_begin_with_wal_append_failure_raises_conflict_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            original_append = storage.wal_append

            def failing_append(_record_bytes):
                raise StorageIOError("simulated OS error")

            storage.wal_append = failing_append  # type: ignore[assignment]
            try:
                with self.assertRaises(TransactionConflictError):
                    manager.begin()
                self.assertEqual(manager.state, TransactionState.Idle)
            finally:
                storage.wal_append = original_append  # type: ignore[assignment]
        finally:
            storage.close()
            _cleanup(directory)


class CurrentOrBeginTests(unittest.TestCase):
    """Tasks 5.3, 5.4(d)(e)(g): current_or_begin semantics."""

    def test_current_or_begin_from_idle_starts_autocommit(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.current_or_begin(is_explicit=False)
            self.assertEqual(manager.state, TransactionState.Active)
            self.assertFalse(tx.is_explicit)
        finally:
            storage.close()
            _cleanup(directory)

    def test_current_or_begin_from_active_returns_current(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            tx2 = manager.current_or_begin()
            self.assertIs(tx1, tx2)
        finally:
            storage.close()
            _cleanup(directory)

    def test_current_or_begin_preserves_existing_is_explicit(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx_explicit = manager.begin()  # is_explicit=True
            tx_reused = manager.current_or_begin(is_explicit=False)
            self.assertIs(tx_explicit, tx_reused)
            self.assertTrue(tx_reused.is_explicit)
        finally:
            storage.close()
            _cleanup(directory)

    def test_current_or_begin_from_committed_starts_fresh(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            manager.commit(tx1)
            tx2 = manager.current_or_begin(is_explicit=False)
            self.assertNotEqual(tx1.tx_id, tx2.tx_id)
            self.assertFalse(tx2.is_explicit)
        finally:
            storage.close()
            _cleanup(directory)

    def test_current_or_begin_default_is_explicit_false(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.current_or_begin()
            self.assertFalse(tx.is_explicit)
        finally:
            storage.close()
            _cleanup(directory)


class TransactionManagerStateTests(unittest.TestCase):
    """Sanity checks for the manager's initial state and tx_id counter."""

    def test_initial_state_is_idle(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            self.assertEqual(manager.state, TransactionState.Idle)
            self.assertIsNone(manager.current_tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_tx_ids_are_strictly_increasing(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            manager.commit(tx1)
            tx2 = manager.begin()
            manager.commit(tx2)
            tx3 = manager.begin()
            manager.rollback(tx3)
            self.assertLess(tx1.tx_id, tx2.tx_id)
            self.assertLess(tx2.tx_id, tx3.tx_id)
        finally:
            storage.close()
            _cleanup(directory)


if __name__ == "__main__":
    unittest.main()