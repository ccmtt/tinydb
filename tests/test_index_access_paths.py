"""Tests for index-accelerated SELECT / UPDATE / DELETE (task groups 10, 11).

Each indexed query is compared against an equivalent database that has
no index registered, so the index access path must yield a byte-for-byte
identical ``QueryResult`` to the WP04 full-scan path. Also covers the
INSERT index-maintenance path and its ``IndexMaintenanceError`` rollback.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest import mock

from tinydb import Database, QueryResult
from tinydb.errors import ConstraintError
from tinydb.executor import execute_insert
from tinydb.index import IndexMaintenanceError
from tinydb.parser import (
    Identifier,
    InsertStatement,
    Literal,
    SourcePosition,
    SourceSpan,
)


def _seed(db: Database) -> None:
    db.execute(
        "CREATE TABLE users (id INT PRIMARY KEY, age INT, name TEXT)"
    )
    rows = [
        (1, 10, "alice"),
        (2, 25, "bob"),
        (3, 25, "carol"),
        (4, 30, "dave"),
        (5, 40, "erin"),
        (6, 55, "frank"),
    ]
    for rowid, age, name in rows:
        db.execute(
            f"INSERT INTO users VALUES ({rowid}, {age}, '{name}')"
        )


class _TwoDatabases:
    """Open one database with an index and one without, both seeded."""

    def __init__(self, index_sql: str | None = "CREATE INDEX idx_age ON users(age)") -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self._tmp.name)
        self.indexed = Database.open(str(base / "indexed.db"))
        self.plain = Database.open(str(base / "plain.db"))
        _seed(self.indexed)
        _seed(self.plain)
        if index_sql is not None:
            self.indexed.execute(index_sql)

    def close(self) -> None:
        self.indexed.close()
        self.plain.close()
        self._tmp.cleanup()


def _assert_same_result(
    case: unittest.TestCase, a: QueryResult, b: QueryResult
) -> None:
    case.assertEqual(a.columns, b.columns)
    case.assertEqual(a.rows, b.rows)
    case.assertEqual(a.affected_rows, b.affected_rows)


class IndexedSelectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dbs = _TwoDatabases()

    def tearDown(self) -> None:
        self.dbs.close()

    def test_equality_hit_matches_full_scan(self) -> None:
        sql = "SELECT * FROM users WHERE age = 25"
        _assert_same_result(
            self,
            self.dbs.indexed.execute(sql),
            self.dbs.plain.execute(sql),
        )
        # And it actually returns the two age=25 rows.
        result = self.dbs.indexed.execute(sql)
        self.assertEqual(len(result.rows), 2)

    def test_range_hit_matches_full_scan(self) -> None:
        sql = "SELECT * FROM users WHERE age >= 25 AND age <= 40"
        _assert_same_result(
            self,
            self.dbs.indexed.execute(sql),
            self.dbs.plain.execute(sql),
        )
        result = self.dbs.indexed.execute(sql)
        self.assertEqual(len(result.rows), 4)

    def test_half_open_range_matches_full_scan(self) -> None:
        sql = "SELECT * FROM users WHERE age > 25 AND age < 55"
        _assert_same_result(
            self,
            self.dbs.indexed.execute(sql),
            self.dbs.plain.execute(sql),
        )

    def test_residual_and_matches_full_scan(self) -> None:
        sql = "SELECT * FROM users WHERE age = 25 AND name = 'bob'"
        _assert_same_result(
            self,
            self.dbs.indexed.execute(sql),
            self.dbs.plain.execute(sql),
        )
        result = self.dbs.indexed.execute(sql)
        self.assertEqual(len(result.rows), 1)

    def test_equality_with_order_and_limit_matches_full_scan(self) -> None:
        sql = (
            "SELECT id, age FROM users WHERE age >= 10 AND age <= 55 "
            "ORDER BY id DESC LIMIT 3 OFFSET 1"
        )
        _assert_same_result(
            self,
            self.dbs.indexed.execute(sql),
            self.dbs.plain.execute(sql),
        )

    def test_no_index_falls_back_with_identical_shape(self) -> None:
        # A predicate on a non-indexed column falls back to full scan.
        sql = "SELECT * FROM users WHERE name = 'carol'"
        _assert_same_result(
            self,
            self.dbs.indexed.execute(sql),
            self.dbs.plain.execute(sql),
        )


class IndexedSelectDoesNotMutateFileTests(unittest.TestCase):
    def test_db_file_byte_for_byte_unchanged_after_select(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(pathlib.Path(directory) / "tiny.db")
            db = Database.open(path)
            try:
                _seed(db)
                db.execute("CREATE INDEX idx_age ON users(age)")
                before = pathlib.Path(path).read_bytes()
                db.execute("SELECT * FROM users WHERE age = 25")
                db.execute(
                    "SELECT * FROM users WHERE age >= 20 AND age <= 40"
                )
                after = pathlib.Path(path).read_bytes()
            finally:
                db.close()
        self.assertEqual(before, after)


class IndexedUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dbs = _TwoDatabases()

    def tearDown(self) -> None:
        self.dbs.close()

    def test_update_where_rewrites_only_matching_rows(self) -> None:
        sql = "UPDATE users SET age = 99 WHERE age = 25"
        indexed_result = self.dbs.indexed.execute(sql)
        plain_result = self.dbs.plain.execute(sql)
        _assert_same_result(self, indexed_result, plain_result)
        self.assertEqual(indexed_result.affected_rows, 2)

    def test_update_keeps_index_in_sync(self) -> None:
        self.dbs.indexed.execute("UPDATE users SET age = 99 WHERE age = 25")
        # Old key no longer found via the index path.
        gone = self.dbs.indexed.execute(
            "SELECT * FROM users WHERE age = 25"
        )
        self.assertEqual(gone.rows, ())
        # New key is found via the index path and matches full scan.
        found = self.dbs.indexed.execute(
            "SELECT id FROM users WHERE age = 99 ORDER BY id"
        )
        self.assertEqual(found.rows, ((2,), (3,)))

    def test_update_non_indexed_column_leaves_index_usable(self) -> None:
        self.dbs.indexed.execute(
            "UPDATE users SET name = 'zoe' WHERE age = 30"
        )
        result = self.dbs.indexed.execute(
            "SELECT name FROM users WHERE age = 30"
        )
        self.assertEqual(result.rows, (("zoe",),))


class IndexedDeleteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dbs = _TwoDatabases()

    def tearDown(self) -> None:
        self.dbs.close()

    def test_delete_where_removes_only_matching_rows(self) -> None:
        sql = "DELETE FROM users WHERE age = 25"
        indexed_result = self.dbs.indexed.execute(sql)
        plain_result = self.dbs.plain.execute(sql)
        _assert_same_result(self, indexed_result, plain_result)
        self.assertEqual(indexed_result.affected_rows, 2)

    def test_delete_removes_index_entries(self) -> None:
        self.dbs.indexed.execute("DELETE FROM users WHERE age = 25")
        gone = self.dbs.indexed.execute(
            "SELECT * FROM users WHERE age = 25"
        )
        self.assertEqual(gone.rows, ())
        # The surviving rows are still reachable via the index.
        survivor = self.dbs.indexed.execute(
            "SELECT id FROM users WHERE age = 30"
        )
        self.assertEqual(survivor.rows, ((4,),))

    def test_delete_range_matches_full_scan(self) -> None:
        sql = "DELETE FROM users WHERE age >= 25 AND age <= 40"
        indexed_result = self.dbs.indexed.execute(sql)
        plain_result = self.dbs.plain.execute(sql)
        _assert_same_result(self, indexed_result, plain_result)


class InsertIndexMaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = str(pathlib.Path(self._tmp.name) / "tiny.db")
        self.db = Database.open(self.path)
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT, name TEXT)"
        )
        self.db.execute("INSERT INTO users VALUES (1, 10, 'alice')")
        self.db.execute("CREATE INDEX idx_age ON users(age)")

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_insert_populates_index(self) -> None:
        self.db.execute("INSERT INTO users VALUES (2, 25, 'bob')")
        result = self.db.execute("SELECT id FROM users WHERE age = 25")
        self.assertEqual(result.rows, ((2,),))

    def test_insert_null_indexed_value_leaves_index_untouched(self) -> None:
        # The WP01 parser does not emit NULL literals and the storage
        # ``serialize_row`` path does not accept partial-column INSERT,
        # so construct the AST directly: a literal ``None`` value for
        # the indexed column with a concrete rowid primary key.
        self.db.execute("CREATE TABLE t (id INT PRIMARY KEY, k INT)")
        self.db.execute("CREATE INDEX idx_k ON t(k)")
        position = SourcePosition(offset=0, line=1, column=1)
        span = SourceSpan(start=position, end=position)
        statement = InsertStatement(
            span=span,
            table=Identifier(name="t", span=span),
            columns=None,
            values=(
                Literal(value=1, span=span),
                Literal(value=None, span=span),
            ),
        )
        # The executor must silently skip the ``None`` indexed value
        # (i.e. ``Index.insert`` is not called for column ``k``).
        with mock.patch(
            "tinydb.executor.Index.insert", autospec=True
        ) as mocked_insert:
            execute_insert(self.db, statement)
        mocked_insert.assert_not_called()
        # And a full-scan SELECT sees the row, but the index path does not.
        allrows = self.db.execute("SELECT id FROM t")
        self.assertEqual(allrows.rows, ((1,),))
        indexed = self.db.execute("SELECT id FROM t WHERE k = 0")
        self.assertEqual(indexed.rows, ())

    def test_insert_maintenance_error_reverses_append(self) -> None:
        rows_before = self.db.execute("SELECT id FROM users").rows
        with mock.patch(
            "tinydb.executor.Index.insert",
            side_effect=IndexMaintenanceError("synthetic-insert"),
        ):
            with self.assertRaises(ConstraintError) as ctx:
                self.db.execute("INSERT INTO users VALUES (2, 25, 'bob')")
        self.assertIsInstance(ctx.exception.__cause__, IndexMaintenanceError)
        # The storage append was reversed: the row count is unchanged.
        rows_after = self.db.execute("SELECT id FROM users").rows
        self.assertEqual(rows_before, rows_after)


if __name__ == "__main__":
    unittest.main()
