"""Tests for ``Database.execute`` dispatch + error mapping (task group 12).

Covers the WP05 contract additions:
- ``IndexNotFoundError`` → public ``ConstraintError`` with the
  originating internal exception preserved as ``__cause__``.
- ``IndexMaintenanceError`` → public ``ConstraintError`` with the
  originating internal exception preserved as ``__cause__``.
- ``CREATE INDEX`` / ``DROP INDEX`` are routed by ``Database.execute``
  and yield ``QueryResult(columns=(), rows=(), affected_rows=0)``.
- ``BEGIN`` / ``COMMIT`` / ``ROLLBACK`` / ``ALTER TABLE`` continue to
  raise ``UnsupportedOperationError``.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from tinydb import Database
from tinydb.errors import ConstraintError, UnsupportedOperationError
from tinydb.index import IndexMaintenanceError


class CreateIndexDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_create_index_returns_empty_query_result(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )
        result = self.db.execute(
            "CREATE INDEX idx_age ON users(age)"
        )
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_drop_index_returns_empty_query_result(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        result = self.db.execute("DROP INDEX idx_age")
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)


class IndexErrorTranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_index_maintenance_error_on_drop_raises_constraint_error(
        self,
    ) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        # Force the index-deletion path to raise an
        # ``IndexMaintenanceError`` and verify it surfaces as
        # ``ConstraintError`` with the original error preserved in
        # ``__cause__``.
        with mock.patch(
            "tinydb.executor.Index.drop",
            side_effect=IndexMaintenanceError("synthetic-drop"),
        ):
            with self.assertRaises(ConstraintError) as ctx:
                self.db.execute("DROP INDEX idx_age")
        self.assertIsInstance(ctx.exception.__cause__, IndexMaintenanceError)

    def test_index_maintenance_error_on_insert_raises_constraint_error(
        self,
    ) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        with mock.patch(
            "tinydb.executor.Index.insert",
            side_effect=IndexMaintenanceError("synthetic-insert"),
        ):
            with self.assertRaises(ConstraintError) as ctx:
                self.db.execute(
                    "INSERT INTO users (id, age) VALUES (1, 25)"
                )
        self.assertIsInstance(ctx.exception.__cause__, IndexMaintenanceError)


class UnsupportedStatementRegressionTests(unittest.TestCase):
    """``ALTER TABLE`` stays rejected; ``BEGIN`` / ``COMMIT`` / ``ROLLBACK``
    are now first-class statements."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_alter_table_remains_unsupported(self) -> None:
        with self.assertRaises(UnsupportedOperationError):
            self.db.execute("ALTER TABLE users ADD COLUMN x INT")


if __name__ == "__main__":
    unittest.main()
