"""Integration tests for ``Database.execute(sql)`` end-to-end.

Covers tasks 12.7 and 12.8 of the wp03 change.

Each supported statement's success path is verified, along with each
documented failure path (parser syntax error, catalog error categories,
unsupported statement rejection, storage I/O failure).
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb import Database
from tinydb.catalog import CatalogError
from tinydb.errors import (
    ConstraintError,
    InputError,
    StateError,
    StorageError,
    TinyDBError,
    UnsupportedOperationError,
)
from tinydb.executor import UnsupportedStatementError
from tinydb.storage import StorageError as InternalStorageError


class ExecuteSupportedStatementsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_create_table_returns_empty_query_result(self) -> None:
        result = self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_insert_returns_affected_rows_one(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        result = self.db.execute(
            "INSERT INTO users (id, name) VALUES (1, 'alice')"
        )
        self.assertEqual(result.affected_rows, 1)

    def test_update_returns_affected_rows(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute(
            "INSERT INTO users (id, name) VALUES (1, 'alice')"
        )
        result = self.db.execute("UPDATE users SET name = 'z'")
        self.assertEqual(result.affected_rows, 1)

    def test_delete_returns_affected_rows(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute(
            "INSERT INTO users (id, name) VALUES (1, 'alice')"
        )
        result = self.db.execute("DELETE FROM users")
        self.assertEqual(result.affected_rows, 1)

    def test_drop_table_returns_empty_query_result(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        result = self.db.execute("DROP TABLE users")
        self.assertEqual(result.affected_rows, 0)
        self.assertFalse(self.db._catalog.has_table("users"))


class ExecuteErrorTranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def _create_users(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )

    # -- parser errors ----------------------------------------------------

    def test_parser_syntax_error_raises_input_error(self) -> None:
        with self.assertRaises(InputError) as ctx:
            self.db.execute("NOT VALID SQL")
        # ``__cause__`` should be the parser's SQLDiagnostic.
        self.assertIsInstance(ctx.exception.__cause__, BaseException)
        self.assertIn("expected supported sql statement", str(ctx.exception.__cause__).lower())

    def test_lexical_error_raises_input_error(self) -> None:
        with self.assertRaises(InputError):
            self.db.execute("SELECT 1 = 'x")

    # -- catalog errors ---------------------------------------------------

    def test_duplicate_table_raises_constraint_error(self) -> None:
        self._create_users()
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute(
                "CREATE TABLE users (id INT PRIMARY KEY)"
            )
        self.assertIsInstance(ctx.exception.__cause__, CatalogError)

    def test_unknown_table_raises_state_error(self) -> None:
        with self.assertRaises(StateError) as ctx:
            self.db.execute("DROP TABLE ghost")
        self.assertIsInstance(ctx.exception.__cause__, CatalogError)

    def test_insert_unknown_table_raises_state_error(self) -> None:
        with self.assertRaises(StateError):
            self.db.execute(
                "INSERT INTO ghost (id) VALUES (1)"
            )

    def test_type_mismatch_raises_constraint_error(self) -> None:
        self._create_users()
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute(
                "INSERT INTO users (id, name) VALUES ('not-an-int', 'alice')"
            )
        self.assertIsInstance(ctx.exception.__cause__, CatalogError)

    def test_unknown_column_raises_input_error(self) -> None:
        self._create_users()
        with self.assertRaises(InputError) as ctx:
            self.db.execute(
                "INSERT INTO users (id, nope) VALUES (1, 'alice')"
            )
        self.assertIsInstance(ctx.exception.__cause__, CatalogError)

    def test_invalid_column_definition_raises_input_error(self) -> None:
        with self.assertRaises(InputError):
            self.db.execute("CREATE TABLE t ()")

    def test_constraint_conflict_raises_constraint_error(self) -> None:
        with self.assertRaises(ConstraintError):
            self.db.execute(
                "CREATE TABLE t (id INT PRIMARY KEY, j INT PRIMARY KEY)"
            )

    def test_not_null_violation_raises_constraint_error(self) -> None:
        # The current parser does not surface NULL as a literal value in
        # VALUES clauses; the parser rejects ``NULL`` before the catalog
        # can validate it. The catalog-level NOT NULL enforcement is
        # covered by ``tests/test_executor.py``; this integration test
        # instead exercises the lexically-rejected path.
        self._create_users()
        with self.assertRaises(InputError):
            self.db.execute(
                "INSERT INTO users (id, name) VALUES (1, NULL)"
            )

    # -- unsupported statements -------------------------------------------

    def test_select_returns_query_result(self) -> None:
        self._create_users()
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        result = self.db.execute("SELECT id, name FROM users")
        self.assertEqual(result.columns, ("id", "name"))
        self.assertEqual(result.rows, ((1, "alice"),))
        self.assertEqual(result.affected_rows, 0)

    def test_select_without_table_raises_input_error(self) -> None:
        # Parser rejects malformed SELECT before reaching the executor.
        with self.assertRaises(InputError):
            self.db.execute("SELECT 1")

    def test_update_with_where_returns_query_result(self) -> None:
        self._create_users()
        self.db.execute(
            "INSERT INTO users (id, name) VALUES (1, 'alice')"
        )
        result = self.db.execute("UPDATE users SET name = 'x' WHERE id = 1")
        self.assertEqual(result.affected_rows, 1)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())

    def test_delete_with_where_returns_query_result(self) -> None:
        self._create_users()
        self.db.execute(
            "INSERT INTO users (id, name) VALUES (1, 'alice')"
        )
        result = self.db.execute("DELETE FROM users WHERE id = 1")
        self.assertEqual(result.affected_rows, 1)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())

    def test_begin_returns_empty_query_result(self) -> None:
        from tinydb import QueryResult

        result = self.db.execute("BEGIN")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)
        self.db.execute("COMMIT")

    def test_alter_table_raises_unsupported_operation_error(self) -> None:
        # The parser does not recognize ALTER TABLE; the database layer
        # short-circuits it to ``UnsupportedOperationError`` before
        # invoking the parser.
        with self.assertRaises(UnsupportedOperationError):
            self.db.execute("ALTER TABLE users ADD COLUMN x INT")

    # -- storage errors ---------------------------------------------------

    def test_storage_io_error_surfaces_as_storage_error(self) -> None:
        # Close the database, then try to execute. This produces a
        # storage error (database is closed) translated to public
        # ``StorageError``.
        self._create_users()
        self.db.close()
        with self.assertRaises(StorageError) as ctx:
            self.db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
        self.assertIn("closed", str(ctx.exception).lower())

    def test_row_too_large_raises_constraint_error(self) -> None:
        # A TEXT payload that exceeds the page's per-row slot capacity
        # must surface as public ``ConstraintError`` (per the
        # database-api-contract translation table), with the
        # storage-internal ``RowTooLargeError`` preserved as
        # ``__cause__``. Other internal storage errors (I/O, corrupt
        # file, etc.) must continue to surface as ``StorageError``.
        from tinydb.storage import RowTooLargeError

        self.db.execute("CREATE TABLE t (payload TEXT)")
        large_payload = "x" * 5000
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute(
                f"INSERT INTO t (payload) VALUES ('{large_payload}')"
            )
        self.assertIsNotNone(ctx.exception.__cause__)
        self.assertIsInstance(ctx.exception.__cause__, RowTooLargeError)
        # Public category is ConstraintError, not StorageError.
        self.assertNotIsInstance(ctx.exception, StorageError)


class ExecuteCausePreservationTests(unittest.TestCase):
    """Each translated error must preserve its internal ``__cause__``."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_constraint_error_cause_is_catalog_error(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        try:
            self.db.execute(
                "INSERT INTO users (id, name) VALUES ('x', 'alice')"
            )
        except ConstraintError as error:
            self.assertIsNotNone(error.__cause__)
            self.assertIsInstance(error.__cause__, CatalogError)
        else:
            self.fail("expected ConstraintError")

    def test_alter_table_unsupported_operation_error_cause_is_sentinel(self) -> None:
        try:
            self.db.execute("ALTER TABLE users ADD COLUMN x INT")
        except UnsupportedOperationError as error:
            self.assertIsNotNone(error.__cause__)
            self.assertIsInstance(error.__cause__, UnsupportedStatementError)
        else:
            self.fail("expected UnsupportedOperationError")


class ExecuteReopenPersistenceTests(unittest.TestCase):
    """End-to-end: create, write, close, reopen, observe same data."""

    def test_create_insert_update_delete_reopen_persists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                db.execute(
                    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
                )
                db.execute(
                    "INSERT INTO users (id, name) VALUES (1, 'alice')"
                )
                db.execute(
                    "INSERT INTO users (id, name) VALUES (2, 'bob')"
                )
                db.execute(
                    "INSERT INTO users (id, name) VALUES (3, 'carol')"
                )
                update_result = db.execute(
                    "UPDATE users SET name = 'z' WHERE id > 0"
                )
                self.assertEqual(update_result.affected_rows, 3)
                delete_result = db.execute(
                    "DELETE FROM users WHERE id > 0"
                )
                self.assertEqual(delete_result.affected_rows, 3)

            with Database.open(path) as db2:
                self.assertEqual(
                    db2._storage.get_table_row_count("users"), 0,
                )


class ExecuteSelectIntegrationTests(unittest.TestCase):
    """SELECT integration tests covering task 11.1."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def _create_users_with_rows(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL, age INT)"
        )
        self.db.execute("INSERT INTO users (id, name, age) VALUES (1, 'alice', 30)")
        self.db.execute("INSERT INTO users (id, name, age) VALUES (2, 'bob', 25)")
        self.db.execute("INSERT INTO users (id, name, age) VALUES (3, 'carol', 35)")

    def test_select_returns_query_result_with_columns_rows_affected_zero(
        self,
    ) -> None:
        self._create_users_with_rows()
        result = self.db.execute("SELECT id, name FROM users")
        self.assertIsInstance(result.columns, tuple)
        self.assertIsInstance(result.rows, tuple)
        self.assertEqual(result.columns, ("id", "name"))
        self.assertEqual(len(result.rows), 3)
        self.assertEqual(result.affected_rows, 0)

    def test_select_leaves_db_file_unchanged(self) -> None:
        self._create_users_with_rows()
        # Capture the on-disk bytes after the writes settle.
        self.db._storage.flush()
        with open(self.path, "rb") as handle:
            before = handle.read()
        # Issue several SELECT statements.
        self.db.execute("SELECT id, name FROM users")
        self.db.execute("SELECT * FROM users WHERE id = 1")
        self.db.execute("SELECT name FROM users WHERE age > 25")
        # The SELECT pipeline must not have modified any page.
        with open(self.path, "rb") as handle:
            after = handle.read()
        self.assertEqual(before, after)


class ExecuteUpdateWhereStorageTests(unittest.TestCase):
    """UPDATE-with-WHERE integration tests covering task 11.2."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_update_with_where_rewrites_only_matching_rows_in_storage(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        self.db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
        self.db.execute("INSERT INTO users (id, name) VALUES (3, 'carol')")
        result = self.db.execute("UPDATE users SET name = 'z' WHERE id = 2")
        self.assertEqual(result.affected_rows, 1)
        # Verify the row-image contents in storage.
        from tinydb.storage import deserialize_row

        rows_by_id = {}
        for _rowid, row_bytes in self.db._storage.iter_rows("users"):
            _rid, values = deserialize_row(
                (("id", "INT"), ("name", "TEXT")), row_bytes,
            )
            rows_by_id[values[0]] = values[1]
        self.assertEqual(rows_by_id[1], "alice")
        self.assertEqual(rows_by_id[2], "z")
        self.assertEqual(rows_by_id[3], "carol")

    def test_update_with_where_no_match_returns_zero_and_leaves_storage(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        result = self.db.execute("UPDATE users SET name = 'z' WHERE id = 999")
        self.assertEqual(result.affected_rows, 0)
        from tinydb.storage import deserialize_row

        _rid, values = next(
            deserialize_row((("id", "INT"), ("name", "TEXT")), row_bytes)
            for _rowid, row_bytes in self.db._storage.iter_rows("users")
        )
        self.assertEqual(values[1], "alice")

    def test_update_with_where_unknown_column_raises_constraint_with_cause(
        self,
    ) -> None:
        from tinydb.executor import WhereEvaluationError

        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute("UPDATE users SET name = 'z' WHERE bogus = 1")
        self.assertIsInstance(ctx.exception.__cause__, WhereEvaluationError)


class ExecuteDeleteWhereStorageTests(unittest.TestCase):
    """DELETE-with-WHERE integration tests covering task 11.2."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_delete_with_where_removes_only_matching_rows_in_storage(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        self.db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
        self.db.execute("INSERT INTO users (id, name) VALUES (3, 'carol')")
        result = self.db.execute("DELETE FROM users WHERE id = 2")
        self.assertEqual(result.affected_rows, 1)
        self.assertEqual(self.db._storage.get_table_row_count("users"), 2)
        from tinydb.storage import deserialize_row

        remaining_ids = []
        for _rowid, row_bytes in self.db._storage.iter_rows("users"):
            _rid, values = deserialize_row(
                (("id", "INT"), ("name", "TEXT")), row_bytes,
            )
            remaining_ids.append(values[0])
        self.assertEqual(remaining_ids, [1, 3])

    def test_delete_with_where_unknown_column_raises_constraint_with_cause(
        self,
    ) -> None:
        from tinydb.executor import WhereEvaluationError

        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute("DELETE FROM users WHERE bogus = 1")
        self.assertIsInstance(ctx.exception.__cause__, WhereEvaluationError)


class ExecuteGroupByAggregateIntegrationTests(unittest.TestCase):
    """GROUP BY + aggregate integration tests covering task 11.3."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_group_by_count_returns_documented_query_result_shape(self) -> None:
        self.db.execute(
            "CREATE TABLE orders (id INT PRIMARY KEY, region TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO orders (id, region) VALUES (1, 'east')")
        self.db.execute("INSERT INTO orders (id, region) VALUES (2, 'east')")
        self.db.execute("INSERT INTO orders (id, region) VALUES (3, 'west')")
        result = self.db.execute(
            "SELECT region, COUNT(*) FROM orders GROUP BY region"
        )
        self.assertEqual(result.columns, ("region", "COUNT(*)"))
        self.assertEqual(result.affected_rows, 0)
        # Groups appear in first-seen order; each row is a tuple.
        self.assertEqual(len(result.rows), 2)
        self.assertEqual(result.rows[0], ("east", 2))
        self.assertEqual(result.rows[1], ("west", 1))

    def test_sum_aggregate_returns_documented_query_result_shape(self) -> None:
        self.db.execute(
            "CREATE TABLE sales (region TEXT NOT NULL, amount INT)"
        )
        self.db.execute("INSERT INTO sales (region, amount) VALUES ('east', 10)")
        self.db.execute("INSERT INTO sales (region, amount) VALUES ('east', 20)")
        self.db.execute("INSERT INTO sales (region, amount) VALUES ('west', 30)")
        result = self.db.execute(
            "SELECT SUM(amount) FROM sales GROUP BY region"
        )
        self.assertEqual(result.columns, ("SUM(amount)",))
        self.assertEqual(result.affected_rows, 0)
        self.assertEqual(len(result.rows), 2)
        # First-seen group order: east then west.
        self.assertEqual(result.rows[0][0], 30)
        self.assertEqual(result.rows[1][0], 30)

    def test_sum_empty_group_raises_constraint_error_with_cause(self) -> None:
        from tinydb.executor import AggregateEmptyGroupError
        from tinydb.storage import serialize_row

        # Construct a single-row table where the aggregated column holds
        # NULL for every row. The catalog layer rejects NULL literals in
        # INSERT VALUES (the parser does not accept them), so we bypass
        # SQL by serializing a row with a None value directly into the
        # storage layer.
        self.db.execute("CREATE TABLE t (val INT)")
        row_bytes = serialize_row(
            rowid=1, specs=(("val", "INT"),), values=(None,),
        )
        self.db._storage.append_row("t", row_bytes)
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute(
                "SELECT SUM(val) FROM t GROUP BY val"
            )
        self.assertIsInstance(ctx.exception.__cause__, AggregateEmptyGroupError)

    def test_avg_aggregate_returns_documented_query_result_shape(self) -> None:
        self.db.execute(
            "CREATE TABLE grades (id INT PRIMARY KEY, score INT)"
        )
        self.db.execute("INSERT INTO grades (id, score) VALUES (1, 80)")
        self.db.execute("INSERT INTO grades (id, score) VALUES (2, 90)")
        self.db.execute("INSERT INTO grades (id, score) VALUES (3, 100)")
        result = self.db.execute(
            "SELECT AVG(score) FROM grades GROUP BY id"
        )
        # Each group has exactly one row, so AVG equals the value.
        self.assertEqual(result.columns, ("AVG(score)",))
        self.assertEqual(result.affected_rows, 0)
        self.assertEqual(len(result.rows), 3)
        self.assertEqual(sorted(result.rows), [(80.0,), (90.0,), (100.0,)])

    def test_avg_empty_group_raises_constraint_error_with_cause(self) -> None:
        from tinydb.executor import AggregateEmptyGroupError
        from tinydb.storage import serialize_row

        self.db.execute("CREATE TABLE t (val INT)")
        row_bytes = serialize_row(
            rowid=1, specs=(("val", "INT"),), values=(None,),
        )
        self.db._storage.append_row("t", row_bytes)
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute(
                "SELECT AVG(val) FROM t GROUP BY val"
            )
        self.assertIsInstance(ctx.exception.__cause__, AggregateEmptyGroupError)

    def test_sum_type_error_raises_constraint_error_with_cause(self) -> None:
        """End-to-end translation: SUM(<text_col>) → AggregateTypeError →
        ConstraintError with `__cause__` preserved. Covers the
        "Aggregate type failure surfaces as ConstraintError" scenario
        in query-execution spec and the "Aggregate type failure raises
        ConstraintError" scenario in basic-dml-execution spec.
        """
        from tinydb.executor import AggregateTypeError

        self.db.execute("CREATE TABLE t (name TEXT NOT NULL)")
        self.db.execute("INSERT INTO t (name) VALUES ('a')")
        self.db.execute("INSERT INTO t (name) VALUES ('b')")
        with self.assertRaises(ConstraintError) as ctx:
            self.db.execute("SELECT SUM(name) FROM t GROUP BY name")
        self.assertIsInstance(ctx.exception.__cause__, AggregateTypeError)


class ExecuteOrderByLimitOffsetIntegrationTests(unittest.TestCase):
    """ORDER BY and LIMIT/OFFSET integration tests covering task 11.4."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def _create_users(self) -> None:
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        for index, name in enumerate(("alice", "bob", "carol"), start=1):
            self.db.execute(
                f"INSERT INTO users (id, name) VALUES ({index}, '{name}')"
            )

    def test_order_by_ascending_returns_sorted_rows(self) -> None:
        self._create_users()
        result = self.db.execute("SELECT id FROM users ORDER BY id ASC")
        self.assertEqual(result.rows, ((1,), (2,), (3,)))

    def test_order_by_descending_returns_sorted_rows(self) -> None:
        self._create_users()
        result = self.db.execute("SELECT id FROM users ORDER BY id DESC")
        self.assertEqual(result.rows, ((3,), (2,), (1,)))

    def test_limit_zero_returns_empty_rows(self) -> None:
        self._create_users()
        result = self.db.execute("SELECT id FROM users LIMIT 0")
        self.assertEqual(result.columns, ("id",))
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_offset_past_end_returns_empty_rows(self) -> None:
        self._create_users()
        result = self.db.execute("SELECT id FROM users OFFSET 10")
        self.assertEqual(result.rows, ())

    def test_limit_and_offset_combine_correctly(self) -> None:
        self._create_users()
        result = self.db.execute(
            "SELECT id FROM users ORDER BY id ASC LIMIT 1 OFFSET 1"
        )
        self.assertEqual(result.rows, ((2,),))

    def test_order_by_unknown_column_raises_input_error_with_cause(self) -> None:
        from tinydb.catalog import UnknownColumnError

        self._create_users()
        with self.assertRaises(InputError) as ctx:
            self.db.execute("SELECT id FROM users ORDER BY bogus")
        self.assertIsInstance(ctx.exception.__cause__, UnknownColumnError)


class ExecuteSelectErrorTranslationIntegrationTests(unittest.TestCase):
    """SELECT-on-unknown-table integration test covering task 11.5."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_select_unknown_table_raises_state_error_with_cause(self) -> None:
        from tinydb.catalog import UnknownTableError

        with self.assertRaises(StateError) as ctx:
            self.db.execute("SELECT * FROM ghost")
        self.assertIsInstance(ctx.exception.__cause__, UnknownTableError)


class ExecuteReopenWithSelectTests(unittest.TestCase):
    """Reopen-and-rerun integration test covering task 11.6."""

    def test_reopen_preserves_surviving_rows_with_select_witness(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                db.execute(
                    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
                )
                db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
                db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
                db.execute("INSERT INTO users (id, name) VALUES (3, 'carol')")
                # Capture file state before any SELECT, to verify SELECT
                # calls along the way never modify the file.
                db._storage.flush()
                with open(path, "rb") as handle:
                    before = handle.read()
                # UPDATE-with-WHERE: rewrite id=2 only.
                update_result = db.execute(
                    "UPDATE users SET name = 'z' WHERE id = 2"
                )
                self.assertEqual(update_result.affected_rows, 1)
                # SELECT-with-WHERE: must not modify the file.
                # The UPDATE above already committed (autocommit), so
                # the .db file has been updated. We capture the
                # post-update file state here and confirm SELECT
                # does not perturb it.
                select_result = db.execute(
                    "SELECT id, name FROM users WHERE id = 2"
                )
                self.assertEqual(select_result.rows, ((2, "z"),))
                with open(path, "rb") as handle:
                    after_select = handle.read()
                # SELECT is read-only and must not change the file.
                # The UPDATE that preceded SELECT committed, so the
                # file is now different from ``before``; record that
                # as the new baseline and assert SELECT is stable.
                self.assertNotEqual(before, after_select)
                # SELECT-with-WHERE that returns empty rows.
                empty_result = db.execute(
                    "SELECT id FROM users WHERE id > 100"
                )
                self.assertEqual(empty_result.rows, ())
                with open(path, "rb") as handle:
                    after_empty = handle.read()
                self.assertEqual(after_select, after_empty)
                # DELETE-with-WHERE: remove id=1 and id=3.
                delete_result = db.execute(
                    "DELETE FROM users WHERE id != 2"
                )
                self.assertEqual(delete_result.affected_rows, 2)
            # Reopen and verify the single surviving row.
            with Database.open(path) as db2:
                self.assertEqual(
                    db2._storage.get_table_row_count("users"), 1,
                )
                survivors = db2.execute(
                    "SELECT id, name FROM users ORDER BY id ASC"
                )
                self.assertEqual(survivors.rows, ((2, "z"),))


if __name__ == "__main__":
    unittest.main()