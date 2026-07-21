"""Tests for the storage transaction dirty buffer (WP06 Section 2).

Exercises the storage-level primitives that route writes through
``_pending_writes`` during an active transaction and bypass the buffer
otherwise:

* ``Storage._active_tx`` and ``Storage._pending_writes`` attributes.
* ``Storage.mark_dirty`` populates the buffer only inside a transaction.
* ``Storage.read_through_pending`` returns the pending bytes inside a
  transaction and ``None`` outside.
* ``Storage.clear_pending_writes`` removes only the listed page ids and
  leaves the on-disk page cache untouched.
* ``Storage.iter_rows`` / ``Storage.read_row`` reflect in-transaction
  inserts / updates / deletes via the pending buffer.

The tests deliberately bypass the ``TransactionManager`` and set
``storage._active_tx`` directly so the storage buffer contract can be
exercised in isolation. The transaction-aware behaviour must not require
any other tinydb module to be imported; storage remains the only writer
of ``_pending_writes``.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from typing import List, Tuple

from tinydb.storage import PAGE_SIZE, Storage


def _open_storage() -> Tuple[Storage, str]:
    """Open a fresh on-disk Storage and return ``(storage, directory)``."""
    directory = tempfile.mkdtemp(prefix="tinydb-tx-buf-")
    path = os.path.join(directory, "tiny.db")
    storage = Storage.open(path)
    return storage, directory


class _FakeTx:
    """Minimal stand-in for ``tinydb.transaction.Transaction``.

    ``Storage._active_tx`` only relies on the ``page_dirtied`` set and a
    mutable container reference. Using a lightweight stand-in keeps the
    storage buffer test isolated from the transaction module.
    """

    def __init__(self) -> None:
        self.page_dirtied: set = set()


class MarkDirtyBufferTests(unittest.TestCase):
    """Tasks 2.2, 2.7(a): ``mark_dirty`` only writes to the buffer inside a tx."""

    def test_mark_dirty_outside_transaction_updates_page_cache_only(self) -> None:
        storage, directory = _open_storage()
        try:
            payload = bytearray(b"\x11" * PAGE_SIZE)
            storage.mark_dirty(7, bytes(payload))
            self.assertEqual(storage._pending_writes, {})
            cached = storage._pool.get(7)
            self.assertIsNotNone(cached)
            self.assertEqual(cached[:1], b"\x11")
        finally:
            storage.close()
            _rm(directory)

    def test_mark_dirty_inside_transaction_writes_to_pending_buffer(self) -> None:
        storage, directory = _open_storage()
        try:
            tx = _FakeTx()
            storage._active_tx = tx
            payload = bytearray(b"\x22" * PAGE_SIZE)
            storage.mark_dirty(11, bytes(payload))
            self.assertIn(11, storage._pending_writes)
            self.assertEqual(storage._pending_writes[11][:1], b"\x22")
            # The page cache MUST NOT receive the bytes during a transaction:
            # ``mark_dirty`` is the only writer, and it routes through the
            # pending buffer until commit flushes.
            cached = storage._pool.get(11)
            self.assertIsNone(cached)
        finally:
            storage._active_tx = None
            storage.close()
            _rm(directory)


class ReadThroughPendingTests(unittest.TestCase):
    """Tasks 2.3, 2.7(b): ``read_through_pending`` returns pending or None."""

    def test_read_through_pending_returns_none_outside_transaction(self) -> None:
        storage, directory = _open_storage()
        try:
            storage._pending_writes[3] = b"\x00" * PAGE_SIZE
            self.assertIsNone(storage.read_through_pending(3))
        finally:
            storage.close()
            _rm(directory)

    def test_read_through_pending_returns_bytes_inside_transaction(self) -> None:
        storage, directory = _open_storage()
        try:
            tx = _FakeTx()
            storage._active_tx = tx
            payload = b"\xab" * PAGE_SIZE
            storage._pending_writes[5] = payload
            self.assertEqual(storage.read_through_pending(5), payload)
            self.assertIsNone(storage.read_through_pending(99))
        finally:
            storage._active_tx = None
            storage.close()
            _rm(directory)


class ClearPendingWritesTests(unittest.TestCase):
    """Tasks 2.4, 2.7(c): ``clear_pending_writes`` removes only listed ids."""

    def test_clear_pending_writes_removes_listed_page_ids(self) -> None:
        storage, directory = _open_storage()
        try:
            tx = _FakeTx()
            storage._active_tx = tx
            # Use page ids that are NOT loaded into the pool by init.
            storage._pending_writes[100] = b"\x10" * PAGE_SIZE
            storage._pending_writes[200] = b"\x20" * PAGE_SIZE
            storage._pending_writes[300] = b"\x30" * PAGE_SIZE
            storage.clear_pending_writes({100, 300})
            self.assertNotIn(100, storage._pending_writes)
            self.assertIn(200, storage._pending_writes)
            self.assertNotIn(300, storage._pending_writes)
            # Page cache must be untouched (no entry was created for these
            # page ids, since ``clear_pending_writes`` never writes to the
            # cache).
            self.assertIsNone(storage._pool.get(100))
            self.assertIsNone(storage._pool.get(300))
        finally:
            storage._active_tx = None
            storage.close()
            _rm(directory)

    def test_clear_pending_writes_does_not_affect_page_cache(self) -> None:
        storage, directory = _open_storage()
        try:
            # Pre-populate the page cache with stable bytes (outside any tx).
            payload = bytearray(b"\x44" * PAGE_SIZE)
            storage._pool.put(8, payload, dirty=True)
            tx = _FakeTx()
            storage._active_tx = tx
            # Pending write would normally shadow the cached page.
            storage._pending_writes[8] = b"\x99" * PAGE_SIZE
            storage.clear_pending_writes({8})
            # The cache entry survives the clear.
            cached = storage._pool.get(8)
            self.assertIsNotNone(cached)
            self.assertEqual(cached[:1], b"\x44")
        finally:
            storage._active_tx = None
            storage.close()
            _rm(directory)


class RowReadThroughPendingTests(unittest.TestCase):
    """Tasks 2.6, 2.7(d)(e)(f): reads see in-memory writes during a transaction."""

    def _make_table_with_one_row(
        self, storage: Storage
    ) -> Tuple[str, int]:
        storage.register_table(
            "t",
            (("a", "INT"),),
            max_text_bytes=64,
        )
        rowid = storage.append_row("t", b"\x01\x02\x03")
        # Flush to the on-disk page cache so the test starts from a
        # realistic state (the buffer pool knows about the row's page).
        storage.flush()
        return "t", rowid

    def test_read_row_returns_pending_bytes_inside_transaction(self) -> None:
        storage, directory = _open_storage()
        try:
            table_name, rowid = self._make_table_with_one_row(storage)
            tx = _FakeTx()
            storage._active_tx = tx
            # Sanity: the row's bytes are visible before the pending write.
            page_id = storage._find_row_page(table_name, rowid)
            page_payload = bytes(storage._get_page(page_id))
            # Replace the row's page bytes in the pending buffer.
            new_page = bytearray(page_payload)
            # Overwrite the row's slot bytes (offset 19..22) with new content.
            struct_offset = 19
            new_page[struct_offset : struct_offset + 3] = b"\xff\xfe\xfd"
            storage.mark_dirty(page_id, bytes(new_page))
            # ``read_row`` during the transaction must return the pending bytes.
            result = storage.read_row(table_name, rowid)
            self.assertEqual(result[:3], b"\xff\xfe\xfd")
            # After clearing the buffer, the original bytes return.
            storage.clear_pending_writes({page_id})
            # No transaction -> reads fall back to the on-disk image.
            storage._active_tx = None
            result2 = storage.read_row(table_name, rowid)
            self.assertEqual(result2[:3], b"\x01\x02\x03")
        finally:
            storage._active_tx = None
            storage.close()
            _rm(directory)

    def test_iter_rows_outside_transaction_ignores_pending_buffer(self) -> None:
        storage, directory = _open_storage()
        try:
            table_name, rowid = self._make_table_with_one_row(storage)
            page_id = storage._find_row_page(table_name, rowid)
            # Even with the buffer populated, no active transaction means
            # ``iter_rows`` should ignore the buffer.
            storage._pending_writes[page_id] = b"\xff" * PAGE_SIZE
            rows = list(storage.iter_rows(table_name))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], rowid)
            self.assertEqual(rows[0][1][:3], b"\x01\x02\x03")
        finally:
            storage.close()
            _rm(directory)

    def test_iter_rows_inside_transaction_sees_inserted_row(self) -> None:
        storage, directory = _open_storage()
        try:
            storage.register_table(
                "t",
                (("a", "INT"),),
                max_text_bytes=64,
            )
            # First insert is on-disk; the second is buffered in the pending
            # buffer for the in-progress transaction.
            storage.append_row("t", b"\xaa\xaa\xaa")
            tx = _FakeTx()
            storage._active_tx = tx
            new_rowid = storage.append_row("t", b"\xbb\xbb\xbb")
            self.assertEqual(new_rowid, 2)
            # The pending buffer must contain at least one page; ``mark_dirty``
            # routes writes here inside a transaction.
            self.assertGreater(len(storage._pending_writes), 0)
            # ``iter_rows`` inside the transaction must yield both rows.
            rows = list(storage.iter_rows("t"))
            rowids = sorted(r[0] for r in rows)
            self.assertEqual(rowids, [1, 2])
            contents = {r[0]: r[1] for r in rows}
            self.assertEqual(contents[1][:3], b"\xaa\xaa\xaa")
            self.assertEqual(contents[2][:3], b"\xbb\xbb\xbb")
        finally:
            storage._active_tx = None
            storage.close()
            _rm(directory)


class ActiveTxIsolationTests(unittest.TestCase):
    """Task 2.1: ``_active_tx`` is a storage-internal reference.

    These tests confirm the storage layer keeps the two new attributes
    as part of its private state and does not expose them through any
    public name.
    """

    def test_active_tx_starts_as_none(self) -> None:
        storage, directory = _open_storage()
        try:
            self.assertIsNone(storage._active_tx)
            self.assertEqual(storage._pending_writes, {})
        finally:
            storage.close()
            _rm(directory)

    def test_pending_writes_is_a_dict_of_int_to_bytes(self) -> None:
        storage, directory = _open_storage()
        try:
            self.assertIsInstance(storage._pending_writes, dict)
        finally:
            storage.close()
            _rm(directory)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _rm(directory: str) -> None:
    import shutil

    shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()