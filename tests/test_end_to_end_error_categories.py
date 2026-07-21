"""End-to-end public-error-category tests (WP08 task group 9).

The public-error-category capability requires that the composed
system exposes end-to-end evidence that ``InputError``,
``StateError``, ``ConstraintError``, ``UnsupportedOperationError``,
and ``StorageError`` are each reachable through the public entry
points (``Database.execute`` or ``Database.open``) with the
originating internal failure preserved as ``__cause__`` where an
internal failure is translated.

``InternalError`` end-to-end triggering is intentionally out of scope
for this capability because no stable black-box trigger exists
through the public surface (it requires reaching into an internal
boundary seam); its translation is covered by the existing unit
evidence in WP06.
"""

from __future__ import annotations

import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import make_temp_db_path  # noqa: E402

from tinydb import (  # noqa: E402
    ConstraintError,
    Database,
    InputError,
    StateError,
    StorageError,
    UnsupportedOperationError,
)


class _ErrorHarness:
    """Disposable ``.db`` path holder for the error-category suite."""

    def __init__(self, test_case: unittest.TestCase) -> None:
        self._tmp = make_temp_db_path()
        test_case.addCleanup(self._tmp.cleanup)
        self.path = self._tmp.db_path

    def open(self) -> Database:
        return Database.open(self.path)


class PublicErrorCategoryTests(unittest.TestCase):
    """WP08 §9: each public error category is reachable end-to-end."""

    def test_input_state_constraint_unsupported_via_execute(self) -> None:
        """A single ``Database`` is driven through one trigger per
        category: invalid syntax → ``InputError``; unknown table →
        ``StateError``; ``NOT NULL`` violation → ``ConstraintError``;
        ``ALTER TABLE`` → ``UnsupportedOperationError``."""

        harness = _ErrorHarness(self)
        # ``addCleanup`` is LIFO; register the database ``close()``
        # last so it runs before the directory is removed (the flush
        # path writes its temp file inside the test's directory).
        self.addCleanup(harness._tmp.cleanup)
        db = harness.open()
        self.addCleanup(db.close)

        # ``InputError`` — malformed SQL syntax. The parser rejects
        # unknown leading tokens such as ``BOGUS`` and ``???`` with
        # ``InputError``; we use a string that starts with an invalid
        # character so the failure is unambiguous.
        with self.assertRaises(InputError):
            db.execute("???")

        # ``StateError`` — reference an unknown table.
        with self.assertRaises(StateError):
            db.execute("SELECT id FROM no_such_table")

        # ``ConstraintError`` — type mismatch on a typed column.
        # (The parser does not yet accept the ``NULL`` literal, so a
        # type-mismatch is the cleanest stable trigger for a
        # ``ConstraintError`` that does not depend on any internal
        # ``SQLDiagnostic``-shaped cause.)
        db.execute(
            "CREATE TABLE sample (id INT PRIMARY KEY, label TEXT NOT NULL)"
        )
        with self.assertRaises(ConstraintError):
            db.execute("INSERT INTO sample (id, label) VALUES (1, 42)")

        # ``UnsupportedOperationError`` — ALTER TABLE is out of scope.
        with self.assertRaises(UnsupportedOperationError):
            db.execute("ALTER TABLE sample ADD COLUMN x INT")

    def test_storage_category_via_corrupt_wal_preserves_cause(self) -> None:
        """A corrupted ``<db_path>.wal`` causes ``Database.open`` to
        raise ``StorageError`` with a non-``None`` ``__cause__`` so the
        originating internal failure remains inspectable."""

        harness = _ErrorHarness(self)

        # Produce a non-empty WAL by running an uncommitted
        # transaction (so WAL frames are fsync'd) and then
        # abandoning the handle. This deliberately mirrors the
        # boundary assertion in test_end_to_end_recovery: the
        # abandoned handle performs no implicit flush.
        seed = harness.open()
        seed.execute(
            "CREATE TABLE seed_table ("
            "id INT PRIMARY KEY, value TEXT NOT NULL"
            ")"
        )
        seed.execute("BEGIN")
        seed.execute(
            "INSERT INTO seed_table (id, value) "
            "VALUES (1, 'pending-row')"
        )
        # Drop the handle without ``close()`` — the WAL now contains
        # frames for the uncommitted transaction.
        del seed

        # Corrupt the WAL's CRC bytes so the next open detects the
        # corruption.
        from e2e_support import corrupt_wal_bytes

        corrupt_wal_bytes(harness._tmp.wal_path)

        with self.assertRaises(StorageError) as caught:
            harness.open()
        self.assertIsNotNone(
            caught.exception.__cause__,
            "StorageError raised on corrupt WAL must preserve __cause__",
        )


if __name__ == "__main__":
    unittest.main()