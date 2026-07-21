"""End-to-end crash-before-commit recovery tests (WP08 task groups 4 & 5).

These tests prove two distinct recovery invariants end-to-end
through the public ``tinydb`` surface:

* **Abandoned uncommitted transaction is undone** — when a
  ``Database`` handle performs ``BEGIN`` + ``INSERT`` and is then
  dropped without calling ``close()``, the next ``Database.open``
  on the same file must run recovery so the abandoned writes are
  not observable. (Task 4.1.)

* **Corrupt WAL surfaces a public ``StorageError``** — when the
  on-disk ``<db_path>.wal`` companion has its frame header bytes
  altered so the frame fails validation, ``Database.open`` must
  raise a public ``StorageError`` with a non-``None`` ``__cause__``.
  (Task 5.1.)

Both tests rely on the black-box property that ``tinydb.Database``
has no ``__del__`` method and ``close()`` is the only flush entry
point — abandoning a handle therefore performs no implicit flush,
which faithfully simulates a process that was killed after WAL
frames were ``fsync``'d but before the explicit commit landed.
"""

from __future__ import annotations

import os
import sys
import unittest
import warnings

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import corrupt_wal_bytes, make_temp_db_path  # noqa: E402

import tinydb  # noqa: E402
from tinydb import Database, StorageError  # noqa: E402


class _E2ERecoveryHarness:
    """Helper that hands out a disposable ``.db`` path and cleans
    up after each test. See :class:`_E2EPersistenceHarness` in the
    persistence module — this one is shaped the same way."""

    def __init__(self, test_case: unittest.TestCase) -> None:
        self._tmp = make_temp_db_path()
        test_case.addCleanup(self._tmp.cleanup)
        self.path = self._tmp.db_path

    def open(self) -> Database:
        return Database.open(self.path)


class AbandonedTransactionRecoveryTests(unittest.TestCase):
    """WP08 §4: crash before commit leaves a consistent database."""

    def test_abandoned_uncommitted_transaction_is_undone(self) -> None:
        """Open → CREATE TABLE (autocommit, durable) → INSERT a
        baseline row (autocommit, durable) → BEGIN → INSERT a
        second row (in the abandoned txn) → drop the handle
        without ``close()``. Reopen and verify the table still
        exists, the abandoned row is gone, and only the
        autocommit row survives — i.e. the database reflects the
        pre-``BEGIN`` snapshot."""

        # Silence the ``ResourceWarning`` Python emits when the
        # garbage collector notices the underlying file handle was
        # not closed by ``Database.close()``. The warning is
        # expected: the whole point of this test is to leave the
        # handle unclosed and observe what recovery does about it.
        warnings.filterwarnings(
            "ignore",
            message="unclosed file",
            category=ResourceWarning,
        )

        harness = _E2ERecoveryHarness(self)
        path = harness.path

        # Phase 1: build a durable autocommit baseline so the
        # pre-``BEGIN`` snapshot is observable, not vacuous.
        # ``CREATE TABLE`` and the baseline INSERT are autocommit,
        # so their effect is durable on ``Database.close()``.
        baseline = Database.open(path)
        baseline.execute(
            "CREATE TABLE items (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        baseline.execute(
            "INSERT INTO items (id, name) VALUES (1, 'committed-1')"
        )
        baseline.close()

        # Phase 2: open a fresh handle, begin an explicit
        # transaction, insert one row, then DROP the handle
        # without calling ``close()``. This simulates a process
        # that died after WAL frames were fsync'd but before the
        # commit landed.
        abandoned = Database.open(path)
        abandoned.execute("BEGIN")
        abandoned.execute(
            "INSERT INTO items (id, name) VALUES (2, 'rolled-back')"
        )
        # Drop the handle deliberately — ``close()`` is the only
        # flush entry point and is never called.
        abandoned = None  # noqa: F841

        # Phase 3: reopen the same file path and observe the
        # post-recovery state. The table must exist, the autocommit
        # row must survive, and the abandoned row must be absent.
        recovered = Database.open(path)
        try:
            rows = recovered.execute(
                "SELECT id, name FROM items ORDER BY id"
            )
        finally:
            recovered.close()

        self.assertEqual(
            rows.rows,
            ((1, "committed-1"),),
            "recovered state must match pre-BEGIN snapshot",
        )

    def test_database_handle_has_no_implicit_finalizer(self) -> None:
        """Boundary assertion: ``tinydb.Database`` MUST NOT
        implement ``__del__``. Without this guarantee the
        abandoned-handle simulation above would not faithfully
        represent a process crash, because Python's garbage
        collector could still call a finalizer that flushes or
        truncates the WAL. The check is intentionally
        self-documenting — if a future change adds ``__del__``,
        this test fails and the simulation in
        :meth:`test_abandoned_uncommitted_transaction_is_undone`
        must be revisited."""

        self.assertFalse(
            hasattr(tinydb.Database, "__del__"),
            "tinydb.Database MUST NOT implement __del__ — abandoning "
            "a handle must not implicitly flush the WAL",
        )


class CorruptWALRecoveryTests(unittest.TestCase):
    """WP08 §5: corrupt WAL → public ``StorageError`` with
    ``__cause__`` preserved."""

    def test_corrupt_wal_surfaces_storage_error(self) -> None:
        """Produce a valid non-empty ``<db_path>.wal`` by performing
        a ``BEGIN`` + ``INSERT`` and then dropping the handle so
        the WAL frames are fsync'd to disk. Corrupt the frame
        header bytes (CRC field) and reopen; expect a public
        ``StorageError`` whose ``__cause__`` is not ``None``.

        This is the only public-surface trigger that reliably
        produces a frame-level CRC failure — every other code
        path that touches the WAL either commits or rolls back
        via the explicit ``COMMIT`` / ``ROLLBACK`` SQL statements,
        which truncate the WAL to zero on success."""

        # Silence ``ResourceWarning`` for the same reason as the
        # abandoned-handle test: this simulation deliberately
        # leaves the WAL companion behind without ``close()``.
        warnings.filterwarnings(
            "ignore",
            message="unclosed file",
            category=ResourceWarning,
        )

        harness = _E2ERecoveryHarness(self)
        path = harness.path

        # Phase 1: build a non-empty on-disk WAL by performing a
        # CREATE TABLE (autocommit, durable) + BEGIN + INSERT
        # sequence and abandoning the handle. The CREATE TABLE is
        # what gives the database a non-empty schema page; the
        # BEGIN + INSERT is what leaves a frame on disk.
        abandoned = Database.open(path)
        abandoned.execute(
            "CREATE TABLE items (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        abandoned.execute("BEGIN")
        abandoned.execute(
            "INSERT INTO items (id, name) VALUES (1, 'x')"
        )
        abandoned = None  # noqa: F841

        # Phase 2: verify the WAL exists and is non-empty. If this
        # precondition fails, the simulation is wrong and the
        # test should fail loudly rather than silently letting
        # an empty (zero-byte) WAL pass the corrupt-frame check
        # trivially.
        wal_path = path + ".wal"
        self.assertTrue(
            os.path.exists(wal_path),
            "expected a WAL companion file at this point",
        )
        self.assertGreater(
            os.path.getsize(wal_path),
            0,
            "expected a non-empty WAL frame on disk before corruption",
        )

        # Phase 3: flip the CRC bytes in the first frame header
        # so frame validation fails on reopen.
        corrupt_wal_bytes(wal_path)

        # Phase 4: reopen. The public contract requires a
        # ``StorageError`` with ``__cause__`` set to the original
        # internal failure.
        with self.assertRaises(StorageError) as raised:
            Database.open(path)

        # ``__cause__`` is part of the documented contract: it
        # must point at the originating ``WALCorruptError`` so
        # callers can distinguish genuine storage corruption
        # from user-facing input mistakes.
        self.assertIsNotNone(
            raised.exception.__cause__,
            "StorageError must preserve the originating internal cause",
        )


if __name__ == "__main__":
    unittest.main()