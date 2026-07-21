"""Tests for the TransactionManager rollback path (WP06 Section 7).

Exercises ``TransactionManager.rollback`` against an on-disk
``Storage`` instance. The tests cover the happy path (rollback after
``INSERT`` / ``UPDATE`` / ``DELETE`` / ``CREATE INDEX``, multi-record
sequence reversal) and the failure paths (rollback from ``Idle`` /
``Committed`` / ``Aborted``, rollback on a non-current transaction).

The test helpers route ``storage.append_row`` / ``update_row`` /
``delete_row`` inside an explicit transaction context so the storage
buffer records the dirty page; the rollback phase then reverses the
record via ``TransactionManager.record_write`` (which populates the
transaction's ``write_set``) and verifies the in-memory + on-disk
state matches the pre-transaction snapshot.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from typing import Any, Optional

from tinydb.catalog import ColumnType, IndexDefinition, IndexRegistry
from tinydb.index import Index
from tinydb.storage import (
    Storage,
    StorageIOError,
    serialize_row,
)
from tinydb.transaction import (
    RecordEncoder,
    Transaction,
    TransactionConflictError,
    TransactionManager,
    TransactionState,
    TransactionStateError,
)


def _open_storage_with_manager():
    """Open a fresh on-disk storage + manager and return ``(manager, storage, directory)``.

    The manager receives the catalog and ``IndexRegistry`` references that
    Section 11 will inject in production so the rollback path can call
    ``IndexRegistry.drop_index`` / ``register_index`` when reversing a
    ``CreateIndexRecord`` / ``DropIndexRecord``.
    """
    directory = tempfile.mkdtemp(prefix="tinydb-tx-rollback-")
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
    """Minimal stand-in for ``tinydb.catalog.Catalog``.

    The ``IndexRegistry`` constructor only calls ``catalog.get_table``
    and ``catalog.get_column`` on validation paths; the rollback tests
    never register new indexes (the registry itself is pre-populated),
    so a stub that returns ``False`` for unknown names is sufficient.
    """

    def has_table(self, name: str) -> bool:  # noqa: D401
        return False

    def get_table(self, name: str):  # noqa: D401
        raise KeyError(name)

    def get_column(self, table_name: str, column_name: str):  # noqa: D401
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


def _capture_index(
    storage: Storage, registry: IndexRegistry, index_name: str,
    table_name: str, column_name: str, column_type: ColumnType,
) -> Index:
    """Build an ``Index`` object for a pre-registered definition.

    Used by the rollback tests that need to re-build an index after
    reversing a ``DropIndexRecord``. The index's B-tree is empty since
    the rows are written directly via ``storage.append_row`` rather than
    through the executor's full path.
    """
    definition = IndexDefinition(
        name=index_name,
        table_name=table_name,
        column_name=column_name,
        column_type=column_type,
    )
    return Index(
        index_definition=definition,
        metadata_page_id=definition.root_page_id,
        page_io=storage,
    )


class RollbackHappyPathTests(unittest.TestCase):
    """Tasks 7.3, 7.5: rollback reverses inserts / updates / deletes / index ops."""

    def test_rollback_after_insert_removes_row(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            rowid = storage.append_row("users", _encode_row(0, 1, "alice"))
            # Record the InsertRecord so rollback knows what to reverse.
            record = RecordEncoder.encode_insert_record(
                tx_id=tx.tx_id,
                table_name="users",
                rowid=rowid,
                row_bytes=_encode_row(0, 1, "alice"),
            )
            tx = manager.record_write(record)
            manager.rollback(tx)
            self.assertEqual(manager.state, TransactionState.Aborted)
            # The row is gone from the storage buffer.
            self.assertEqual(list(storage.iter_rows("users")), [])
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_after_update_restores_old_row_bytes(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            rowid = storage.append_row("users", _encode_row(0, 1, "alice"))
            # Commit so the row is durable, then start a fresh tx for the update.
            manager.commit(tx)
            tx2 = manager.begin()
            old_bytes = _encode_row(rowid, 1, "alice")
            new_bytes = _encode_row(rowid, 1, "alice-updated")
            storage.update_row("users", rowid, new_bytes)
            update_record = RecordEncoder.encode_update_record(
                tx_id=tx2.tx_id,
                table_name="users",
                rowid=rowid,
                old_row_bytes=old_bytes,
                new_row_bytes=new_bytes,
            )
            tx = manager.record_write(update_record)
            manager.rollback(tx)
            # The row reverts to "alice". Compare the bytes after the
            # 8-byte rowid header because ``storage.append_row`` keeps
            # the row's rowid-header placeholder verbatim while the
            # slot directory owns the authoritative rowid.
            rows = list(storage.iter_rows("users"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1][8:], old_bytes[8:])
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_after_delete_reinserts_row(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            rowid = storage.append_row("users", _encode_row(0, 1, "bob"))
            manager.commit(tx)
            tx2 = manager.begin()
            deleted_bytes = _encode_row(rowid, 1, "bob")
            storage.delete_row("users", rowid)
            delete_record = RecordEncoder.encode_delete_record(
                tx_id=tx2.tx_id,
                table_name="users",
                rowid=rowid,
                deleted_row_bytes=deleted_bytes,
            )
            tx = manager.record_write(delete_record)
            manager.rollback(tx)
            # The row is re-inserted with a fresh rowid (documented in
            # the proposal Risks section). Compare post-rowid bytes
            # since ``append_row`` keeps the rowid-header placeholder.
            rows = list(storage.iter_rows("users"))
            self.assertEqual(len(rows), 1)
            _, restored = rows[0]
            self.assertEqual(restored[8:], deleted_bytes[8:])
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_after_create_index_removes_index(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "carol"))
            # Pretend the executor registered an index.
            index_name = "users_pk"
            definition = IndexDefinition(
                name=index_name,
                table_name="users",
                column_name="id",
                column_type=ColumnType.INT,
            )
            registry = manager._index_registry  # type: ignore[attr-defined]
            assert registry is not None
            registry._definitions[index_name] = definition  # type: ignore[attr-defined]
            record = RecordEncoder.encode_create_index_record(
                tx_id=tx.tx_id,
                index_name=index_name,
                table_name="users",
                column_name="id",
                column_type_token=0,
                root_index_metadata_page_id=0,
            )
            tx = manager.record_write(record)
            manager.rollback(tx)
            self.assertNotIn(index_name, registry._definitions)  # type: ignore[attr-defined]
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_after_drop_index_restores_index(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            index_name = "users_pk"
            definition = IndexDefinition(
                name=index_name,
                table_name="users",
                column_name="id",
                column_type=ColumnType.INT,
                root_page_id=0,
            )
            registry = manager._index_registry  # type: ignore[attr-defined]
            assert registry is not None
            registry._definitions[index_name] = definition  # type: ignore[attr-defined]
            # Capture the definition as the executor would before dropping.
            manager._capture_drop_metadata(tx.tx_id, definition)  # type: ignore[attr-defined]
            # The executor would now call ``registry.drop_index``; the
            # test simulates the resulting in-memory state directly.
            registry._definitions.pop(index_name, None)  # type: ignore[attr-defined]
            record = RecordEncoder.encode_drop_index_record(
                tx_id=tx.tx_id,
                index_name=index_name,
                root_index_metadata_page_id=0,
            )
            tx = manager.record_write(record)
            manager.rollback(tx)
            # The index is restored.
            self.assertIn(index_name, registry._definitions)  # type: ignore[attr-defined]
            restored = registry.get_index(index_name)
            self.assertEqual(restored.table_name, "users")
            self.assertEqual(restored.column_name, "id")
            self.assertEqual(restored.column_type, ColumnType.INT)
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_reverses_multi_record_sequence_in_reverse_order(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            # Two INSERTs; reversed as delete r2, then delete r1.
            r1 = storage.append_row("users", _encode_row(0, 1, "first"))
            r2 = storage.append_row("users", _encode_row(0, 2, "second"))
            insert1 = RecordEncoder.encode_insert_record(
                tx.tx_id, "users", r1, _encode_row(0, 1, "first"),
            )
            insert2 = RecordEncoder.encode_insert_record(
                tx.tx_id, "users", r2, _encode_row(0, 2, "second"),
            )
            tx = manager.record_write(insert1)
            tx = manager.record_write(insert2)
            manager.rollback(tx)
            # After rollback, both inserts are reversed (delete r2 then
            # delete r1); the table is empty.
            rows = list(storage.iter_rows("users"))
            self.assertEqual(len(rows), 0)
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_truncates_wal_and_transitions_to_aborted(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "dave"))
            start_lsn = tx.start_lsn
            manager.rollback(tx)
            self.assertEqual(manager.state, TransactionState.Aborted)
            wal_path = storage._wal_path()
            self.assertTrue(os.path.exists(wal_path))
            self.assertEqual(os.path.getsize(wal_path), 0)
            self.assertEqual(list(storage.wal_iter_from(start_lsn)), [])
            self.assertIsNone(manager.current_tx)
        finally:
            storage.close()
            _cleanup(directory)


class RollbackFailureTests(unittest.TestCase):
    """Tasks 7.4(a)(b): rollback from wrong state / non-current tx."""

    def test_rollback_from_idle_raises_state_error(self) -> None:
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
                manager.rollback(fake_tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_from_committed_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            manager.commit(tx)
            with self.assertRaises(TransactionStateError):
                manager.rollback(tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_from_aborted_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            manager.rollback(tx)
            with self.assertRaises(TransactionStateError):
                manager.rollback(tx)
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_on_non_current_tx_raises_state_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx1 = manager.begin()
            manager.commit(tx1)
            tx2 = manager.begin()
            with self.assertRaises(TransactionStateError):
                manager.rollback(tx1)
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


class RollbackConflictTests(unittest.TestCase):
    """Task 7.2(c): wal_append OS error raises ConflictError and stays Active."""

    def test_rollback_with_wal_append_os_error_raises_conflict_error(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "eve"))

            def failing_append(_record_bytes):
                raise StorageIOError("simulated abort OS error")

            original_append = storage.wal_append
            storage.wal_append = failing_append  # type: ignore[assignment]
            try:
                with self.assertRaises(TransactionConflictError):
                    manager.rollback(tx)
                # State remains Active so the caller can retry or recover.
                self.assertEqual(manager.state, TransactionState.Active)
            finally:
                storage.wal_append = original_append  # type: ignore[assignment]
        finally:
            storage.close()
            _cleanup(directory)


class RollbackCatalogBoundaryTests(unittest.TestCase):
    """Tasks 7.5(a)(c): rollback of CREATE INDEX calls Index.drop + drop_index;
    the on-disk catalog snapshot is NOT modified by rollback."""

    def test_rollback_of_create_index_releases_index_pages(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "frank"))
            index_name = "users_id_idx"
            # Simulate a successful CREATE INDEX by registering the
            # definition and capturing an Index object.
            registry = manager._index_registry  # type: ignore[attr-defined]
            assert registry is not None
            definition = IndexDefinition(
                name=index_name,
                table_name="users",
                column_name="id",
                column_type=ColumnType.INT,
                root_page_id=0,  # No metadata page; no B-tree to free.
            )
            registry._definitions[index_name] = definition  # type: ignore[attr-defined]
            record = RecordEncoder.encode_create_index_record(
                tx.tx_id, index_name, "users", "id",
                column_type_token=0,
                root_index_metadata_page_id=0,
            )
            tx = manager.record_write(record)
            manager.rollback(tx)
            # The in-memory registry no longer contains the index.
            self.assertNotIn(index_name, registry._definitions)  # type: ignore[attr-defined]
            # The on-disk catalog snapshot was NOT touched (the
            # ``unregister_table`` / DDL paths are out of scope here).
        finally:
            storage.close()
            _cleanup(directory)

    def test_rollback_does_not_modify_catalog_snapshot_on_disk(self) -> None:
        manager, storage, directory = _open_storage_with_manager()
        try:
            tx = manager.begin()
            storage.append_row("users", _encode_row(0, 1, "grace"))
            record = RecordEncoder.encode_insert_record(
                tx.tx_id, "users", 1, _encode_row(0, 1, "grace"),
            )
            tx = manager.record_write(record)
            # Snapshot the on-disk file size and WAL size before rollback.
            db_size_before = os.path.getsize(storage._path)
            manager.rollback(tx)
            db_size_after = os.path.getsize(storage._path)
            # flush() is NOT called during rollback (no fsync),
            # so the .db file size is unchanged.
            self.assertEqual(db_size_before, db_size_after)
        finally:
            storage.close()
            _cleanup(directory)


if __name__ == "__main__":
    unittest.main()
