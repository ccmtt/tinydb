"""End-to-end transaction-interleaving tests (WP08 task group 8).

The transaction-interleaving capability requires that the composed
system preserves WP06 transaction semantics when autocommit
statements and explicit ``BEGIN`` / ``COMMIT`` / ``ROLLBACK``
transactions are interleaved: committed and autocommit changes are
durable, rolled-back changes leave the ``.db`` snapshot unchanged,
and in-transaction reads observe read-your-own-writes.

These tests drive only the public ``tinydb.Database`` surface
(``execute``, ``close``, ``open``) and assert through
``QueryResult``.
"""

from __future__ import annotations

import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import make_temp_db_path  # noqa: E402

from tinydb import Database  # noqa: E402


class _TxnHarness:
    """Disposable ``.db`` path holder for the transaction suite."""

    def __init__(self, test_case: unittest.TestCase) -> None:
        self._tmp = make_temp_db_path()
        test_case.addCleanup(self._tmp.cleanup)
        self.path = self._tmp.db_path

    def open(self) -> Database:
        return Database.open(self.path)


def _create_items_table(db: Database) -> None:
    """Create a tiny ``items`` table used by every test in this module.

    Schema is intentionally minimal so the assertions can be written
    in terms of primary-key equality.
    """

    db.execute(
        "CREATE TABLE items ("
        "id INT PRIMARY KEY, label TEXT NOT NULL"
        ")"
    )


class TransactionInterleavingTests(unittest.TestCase):
    """WP08 §8: autocommit and explicit transactions interleave correctly."""

    def test_rollback_after_autocommit_preserves_only_committed(self) -> None:
        """An autocommit ``INSERT`` survives a subsequent
        ``BEGIN`` / ``INSERT`` / ``ROLLBACK``: the rolled-back row
        is absent and the autocommit row remains."""

        harness = _TxnHarness(self)
        db = harness.open()
        self.addCleanup(db.close)
        _create_items_table(db)

        # Autocommit row 1 — durable immediately.
        db.execute(
            "INSERT INTO items (id, label) VALUES (1, 'auto-1')"
        )

        # Explicit transaction inserts row 2, then rolls back.
        db.execute("BEGIN")
        db.execute(
            "INSERT INTO items (id, label) VALUES (2, 'tx-rolled-back')"
        )
        db.execute("ROLLBACK")

        # Autocommit row 1 is present; row 2 is absent.
        rows = db.execute("SELECT id, label FROM items ORDER BY id").rows
        self.assertEqual(
            rows,
            ((1, "auto-1"),),
            "rolled-back row must be absent; autocommit row must remain",
        )

        # Durability: close, reopen, the autocommit row is still there.
        db.close()
        reopened = harness.open()
        try:
            rows = reopened.execute(
                "SELECT id, label FROM items ORDER BY id"
            ).rows
        finally:
            reopened.close()
        self.assertEqual(rows, ((1, "auto-1"),))

    def test_explicit_transaction_reads_own_writes_and_commits_durably(
        self,
    ) -> None:
        """Inside an explicit ``BEGIN`` / DML / ``SELECT`` block the
        in-transaction read observes its own uncommitted writes.
        After ``COMMIT`` + close + reopen, those writes persist."""

        harness = _TxnHarness(self)
        db = harness.open()
        self.addCleanup(db.close)
        _create_items_table(db)

        db.execute("BEGIN")
        db.execute(
            "INSERT INTO items (id, label) VALUES (10, 'tx-1')"
        )
        db.execute(
            "INSERT INTO items (id, label) VALUES (20, 'tx-2')"
        )

        # Read-your-own-writes inside the transaction.
        in_tx = db.execute(
            "SELECT id, label FROM items ORDER BY id"
        ).rows
        self.assertEqual(
            in_tx,
            ((10, "tx-1"), (20, "tx-2")),
            "in-transaction SELECT must observe uncommitted writes",
        )

        db.execute("COMMIT")

        # Post-commit in-memory view is the same.
        post_commit = db.execute(
            "SELECT id, label FROM items ORDER BY id"
        ).rows
        self.assertEqual(post_commit, ((10, "tx-1"), (20, "tx-2")))

        # Durability: close, reopen, the rows persist.
        db.close()
        reopened = harness.open()
        try:
            rows = reopened.execute(
                "SELECT id, label FROM items ORDER BY id"
            ).rows
        finally:
            reopened.close()
        self.assertEqual(
            rows,
            ((10, "tx-1"), (20, "tx-2")),
            "committed rows must survive close+reopen",
        )

    def test_alternating_autocommit_and_explicit_transactions(self) -> None:
        """A sequence that alternates autocommit DML with explicit
        ``BEGIN`` / ``COMMIT`` (and a rolled-back ``BEGIN`` /
        ``ROLLBACK``) ends in a state that matches the commit
        history on disk after a close+reopen cycle."""

        harness = _TxnHarness(self)
        db = harness.open()
        self.addCleanup(db.close)
        _create_items_table(db)

        # Autocommit row A.
        db.execute(
            "INSERT INTO items (id, label) VALUES (1, 'a-auto')"
        )

        # Explicit tx commits B and C.
        db.execute("BEGIN")
        db.execute(
            "INSERT INTO items (id, label) VALUES (2, 'b-tx')"
        )
        db.execute(
            "INSERT INTO items (id, label) VALUES (3, 'c-tx')"
        )
        db.execute("COMMIT")

        # Autocommit row D.
        db.execute(
            "INSERT INTO items (id, label) VALUES (4, 'd-auto')"
        )

        # Explicit tx with ROLLBACK — must leave D intact and not
        # introduce a fifth row.
        db.execute("BEGIN")
        db.execute(
            "INSERT INTO items (id, label) VALUES (5, 'e-rolled')"
        )
        db.execute("ROLLBACK")

        # Autocommit row F.
        db.execute(
            "INSERT INTO items (id, label) VALUES (6, 'f-auto')"
        )

        # In-memory final state matches commit history: A, B, C, D, F.
        rows = db.execute(
            "SELECT id, label FROM items ORDER BY id"
        ).rows
        self.assertEqual(
            rows,
            (
                (1, "a-auto"),
                (2, "b-tx"),
                (3, "c-tx"),
                (4, "d-auto"),
                (6, "f-auto"),
            ),
        )

        # And the same on reopen.
        db.close()
        reopened = harness.open()
        try:
            rows = reopened.execute(
                "SELECT id, label FROM items ORDER BY id"
            ).rows
        finally:
            reopened.close()
        self.assertEqual(
            rows,
            (
                (1, "a-auto"),
                (2, "b-tx"),
                (3, "c-tx"),
                (4, "d-auto"),
                (6, "f-auto"),
            ),
        )


if __name__ == "__main__":
    unittest.main()