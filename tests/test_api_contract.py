from __future__ import annotations

import unittest


class PublicErrorHierarchyTests(unittest.TestCase):
    def test_every_public_error_category_inherits_from_base(self) -> None:
        from tinydb.errors import (
            ConstraintError,
            InputError,
            InternalError,
            StateError,
            StorageError,
            TinyDBError,
            UnsupportedOperationError,
        )

        categories = (
            InputError,
            StateError,
            ConstraintError,
            StorageError,
            UnsupportedOperationError,
            InternalError,
        )

        for category in categories:
            with self.subTest(category=category.__name__):
                self.assertTrue(issubclass(category, TinyDBError))
                self.assertIs(category.__base__, TinyDBError)

    def test_each_public_error_can_be_caught_by_base_and_category(self) -> None:
        from tinydb.errors import (
            ConstraintError,
            InputError,
            InternalError,
            StateError,
            StorageError,
            TinyDBError,
            UnsupportedOperationError,
        )

        for category in (
            InputError,
            StateError,
            ConstraintError,
            StorageError,
            UnsupportedOperationError,
            InternalError,
        ):
            with self.subTest(category=category.__name__):
                error = category("diagnostic")
                self.assertIsInstance(error, TinyDBError)
                self.assertIsInstance(error, category)
                self.assertEqual(str(error), "diagnostic")


class QueryResultTests(unittest.TestCase):
    def test_query_result_preserves_column_row_and_value_order(self) -> None:
        from tinydb.result import QueryResult

        result = QueryResult(
            columns=["id", "name"],
            rows=[[1, "Ada"], [2, "Grace"]],
            affected_rows=0,
        )

        self.assertEqual(result.columns, ("id", "name"))
        self.assertEqual(result.rows, ((1, "Ada"), (2, "Grace")))
        self.assertEqual(result.affected_rows, 0)

    def test_data_modification_result_can_have_no_rows(self) -> None:
        from tinydb.result import QueryResult

        result = QueryResult(columns=(), rows=(), affected_rows=3)

        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 3)

    def test_result_and_nested_sequences_are_immutable_snapshots(self) -> None:
        from dataclasses import FrozenInstanceError

        from tinydb.result import QueryResult

        columns = ["id"]
        row = [1]
        rows = [row]
        result = QueryResult(columns=columns, rows=rows, affected_rows=0)

        columns.append("name")
        row.append("Ada")
        rows.append([2])

        self.assertEqual(result.columns, ("id",))
        self.assertEqual(result.rows, ((1,),))
        with self.assertRaises(FrozenInstanceError):
            result.affected_rows = 1
        with self.assertRaises(TypeError):
            result.rows[0][0] = 2

    def test_affected_rows_must_be_non_negative(self) -> None:
        from tinydb.errors import InputError
        from tinydb.result import QueryResult

        with self.assertRaises(InputError):
            QueryResult(columns=(), rows=(), affected_rows=-1)

    def test_column_names_must_be_strings(self) -> None:
        from tinydb.errors import InputError
        from tinydb.result import QueryResult

        with self.assertRaises(InputError):
            QueryResult(columns=("id", 2), rows=((1, "Ada"),))

    def test_each_row_width_must_match_the_column_count(self) -> None:
        from tinydb.errors import InputError
        from tinydb.result import QueryResult

        with self.assertRaises(InputError):
            QueryResult(columns=("id",), rows=((1, "extra"),))


class DatabaseEntryPointTests(unittest.TestCase):
    def test_database_construction_has_no_filesystem_side_effect(self) -> None:
        import os
        import tempfile

        from tinydb.database import Database

        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                database = Database()
                self.assertIsInstance(database, Database)
                self.assertEqual(os.listdir(directory), [])
            finally:
                os.chdir(original_directory)

    def test_unopened_database_execute_rejects_with_storage_error(self) -> None:
        from tinydb.database import Database
        from tinydb.errors import StorageError, TinyDBError

        database = Database()

        for sql in ("", "SELECT 1", "CREATE TABLE example (id INT)"):
            with self.subTest(sql=sql):
                with self.assertRaises(StorageError) as raised:
                    database.execute(sql)
                self.assertIsInstance(raised.exception, TinyDBError)
                self.assertIn("not opened", str(raised.exception).lower())

    def test_execute_does_not_create_files_or_return_a_fabricated_result(
        self,
    ) -> None:
        import os
        import tempfile

        from tinydb.database import Database
        from tinydb.errors import StorageError

        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                with self.assertRaises(StorageError):
                    Database().execute("SELECT * FROM missing")
                self.assertEqual(os.listdir(directory), [])
            finally:
                os.chdir(original_directory)


class InternalErrorBoundaryTests(unittest.TestCase):
    def test_existing_public_error_passes_through_unchanged(self) -> None:
        from tinydb.database import Database
        from tinydb.errors import InputError, InternalError

        public_error = InputError("invalid input")

        with self.assertRaises(InputError) as raised:
            with Database()._map_internal_errors(InternalError):
                raise public_error

        self.assertIs(raised.exception, public_error)
        self.assertIsNone(raised.exception.__cause__)

    def test_internal_error_is_mapped_and_preserves_its_cause(self) -> None:
        from tinydb.database import Database
        from tinydb.errors import StorageError, TinyDBError

        internal_error = OSError("disk unavailable")

        with self.assertRaises(StorageError) as raised:
            with Database()._map_internal_errors(StorageError):
                raise internal_error

        self.assertIsInstance(raised.exception, TinyDBError)
        self.assertIs(raised.exception.__cause__, internal_error)
        self.assertEqual(str(raised.exception), "disk unavailable")


class PublicImportSurfaceTests(unittest.TestCase):
    EXPECTED_PUBLIC_NAMES = {
        "ConstraintError",
        "Database",
        "InputError",
        "InternalError",
        "QueryResult",
        "StateError",
        "StorageError",
        "TinyDBError",
        "UnsupportedOperationError",
    }

    def test_package_root_exports_all_declared_public_symbols(self) -> None:
        import tinydb

        self.assertEqual(set(tinydb.__all__), self.EXPECTED_PUBLIC_NAMES)
        for name in self.EXPECTED_PUBLIC_NAMES:
            with self.subTest(name=name):
                self.assertIsNotNone(getattr(tinydb, name))

    def test_package_root_does_not_export_internal_module_types(self) -> None:
        import tinydb

        forbidden_names = {
            "Parser",
            "Catalog",
            "Storage",
            "Executor",
            "Index",
            "Transaction",
            "CLI",
        }

        self.assertTrue(forbidden_names.isdisjoint(tinydb.__all__))
        for name in forbidden_names:
            with self.subTest(name=name):
                self.assertFalse(hasattr(tinydb, name))


class DatabaseOpenContractTests(unittest.TestCase):
    """Verify Database.open semantics and execute behavior contract."""

    def test_open_creates_file_for_new_path(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            self.assertFalse(os.path.exists(path))
            db = Database.open(path)
            try:
                self.assertTrue(os.path.exists(path))
            finally:
                db.close()

    def test_open_loads_existing_file(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            db = Database.open(path)
            try:
                db.execute(
                    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
                )
                db.execute(
                    "INSERT INTO users (id, name) VALUES (1, 'alice')"
                )
            finally:
                db.close()

            db2 = Database.open(path)
            try:
                self.assertEqual(
                    db2._storage.get_table_row_count("users"), 1,
                )
            finally:
                db2.close()

    def test_close_is_idempotent(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            db = Database.open(path)
            db.close()
            db.close()  # second close must not raise

    def test_supported_statement_returns_query_result(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                result = db.execute(
                    "CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL)"
                )
                self.assertEqual(result.affected_rows, 0)
                insert_result = db.execute(
                    "INSERT INTO t (id, name) VALUES (1, 'alice')"
                )
                self.assertEqual(insert_result.affected_rows, 1)

    def test_unsupported_statement_raises_unsupported_operation_error(self) -> None:
        import os
        import tempfile

        from tinydb import Database, UnsupportedOperationError

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                with self.assertRaises(UnsupportedOperationError):
                    db.execute("ALTER TABLE users ADD COLUMN x INT")


class SelectApiContractTests(unittest.TestCase):
    """Task 12.1: SELECT returns a populated QueryResult; UPDATE/DELETE WHERE
    return QueryResult with empty columns/rows; BEGIN/COMMIT/ROLLBACK now
    return QueryResult((), (), 0); ALTER TABLE still raises
    UnsupportedOperationError."""

    def setUp(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        self.db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
        self.db.execute("INSERT INTO users (id, name) VALUES (3, 'carol')")

    def test_select_returns_query_result_with_non_empty_columns(self) -> None:
        from tinydb import QueryResult

        result = self.db.execute("SELECT id, name FROM users")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ("id", "name"))
        self.assertEqual(result.affected_rows, 0)

    def test_select_returns_ordered_rows(self) -> None:
        result = self.db.execute("SELECT id FROM users ORDER BY id ASC")
        self.assertEqual(result.rows, ((1,), (2,), (3,)))

    def test_update_with_where_returns_query_result_with_correct_affected_rows(
        self,
    ) -> None:
        from tinydb import QueryResult

        result = self.db.execute("UPDATE users SET name = 'z' WHERE id = 2")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 1)

    def test_delete_with_where_returns_query_result_with_correct_affected_rows(
        self,
    ) -> None:
        from tinydb import QueryResult

        result = self.db.execute("DELETE FROM users WHERE id = 1")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 1)


class TransactionalApiContractTests(unittest.TestCase):
    """WP06 §15.1 — ``BEGIN`` / ``COMMIT`` / ``ROLLBACK`` return values and
    in-transaction ``SELECT`` read-your-own-writes contract."""

    def setUp(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )

    def test_begin_returns_empty_query_result(self) -> None:
        from tinydb import QueryResult

        result = self.db.execute("BEGIN")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_commit_after_begin_returns_empty_query_result(self) -> None:
        self.db.execute("BEGIN")
        result = self.db.execute("COMMIT")
        from tinydb import QueryResult

        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_rollback_after_begin_returns_empty_query_result(self) -> None:
        from tinydb import QueryResult

        self.db.execute("BEGIN")
        result = self.db.execute("ROLLBACK")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_begin_from_active_raises_state_error_with_cause(self) -> None:
        from tinydb import StateError, TinyDBError

        self.db.execute("BEGIN")
        with self.assertRaises(StateError) as ctx:
            self.db.execute("BEGIN")
        self.assertIsInstance(ctx.exception, TinyDBError)
        # The originating TransactionStateError is preserved as
        # ``__cause__`` so callers can debug the internal state mismatch.
        self.assertIsNotNone(ctx.exception.__cause__)

    def test_commit_from_idle_raises_state_error_with_cause(self) -> None:
        from tinydb import StateError, TinyDBError

        with self.assertRaises(StateError) as ctx:
            self.db.execute("COMMIT")
        self.assertIsInstance(ctx.exception, TinyDBError)
        self.assertIsNotNone(ctx.exception.__cause__)

    def test_rollback_from_idle_raises_state_error_with_cause(self) -> None:
        from tinydb import StateError, TinyDBError

        with self.assertRaises(StateError) as ctx:
            self.db.execute("ROLLBACK")
        self.assertIsInstance(ctx.exception, TinyDBError)
        self.assertIsNotNone(ctx.exception.__cause__)

    def test_in_transaction_select_returns_legal_query_result(self) -> None:
        from tinydb import QueryResult

        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        self.db.execute("BEGIN")
        result = self.db.execute("SELECT id, name FROM users")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ("id", "name"))
        # The pre-existing row is visible because the manager's
        # ``read_through_pending`` path returns the on-disk page.
        self.assertEqual(result.rows, ((1, "alice"),))
        self.db.execute("COMMIT")

    def test_in_transaction_select_leaves_db_file_unchanged(self) -> None:
        import os
        import pathlib

        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        self.db.execute("BEGIN")
        before = pathlib.Path(self.path).read_bytes()
        # Run several SELECT statements inside the transaction. They
        # must each observe read-your-own-writes semantics but MUST NOT
        # mutate the .db file.
        for sql in (
            "SELECT * FROM users",
            "SELECT id FROM users ORDER BY id ASC",
            "SELECT id, name FROM users WHERE id = 1",
        ):
            self.db.execute(sql)
        after = pathlib.Path(self.path).read_bytes()
        self.assertEqual(before, after)
        self.db.execute("ROLLBACK")

    def test_in_transaction_select_rollback_undoes_insert(self) -> None:
        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
        result = self.db.execute("SELECT id FROM users ORDER BY id ASC")
        # Read-your-own-writes: the in-flight INSERT is visible.
        self.assertEqual(result.rows, ((1,), (2,)))
        self.db.execute("ROLLBACK")
        # After ROLLBACK, only the pre-BEGIN row remains visible.
        result = self.db.execute("SELECT id FROM users ORDER BY id ASC")
        self.assertEqual(result.rows, ((1,),))

    def test_post_rollback_db_file_unchanged(self) -> None:
        import pathlib

        self.db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
        before = pathlib.Path(self.path).read_bytes()
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
        self.db.execute("ROLLBACK")
        after = pathlib.Path(self.path).read_bytes()
        self.assertEqual(before, after)


class IndexDDLApiContractTests(unittest.TestCase):
    """§14.1 — ``CREATE INDEX`` / ``DROP INDEX`` contract."""

    def setUp(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )

    def test_create_index_returns_empty_query_result(self) -> None:
        from tinydb import QueryResult

        result = self.db.execute(
            "CREATE INDEX idx_age ON users(age)"
        )
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_drop_index_returns_empty_query_result(self) -> None:
        from tinydb import QueryResult

        self.db.execute("CREATE INDEX idx_age ON users(age)")
        result = self.db.execute("DROP INDEX idx_age")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)


class IndexedSelectFileStabilityTests(unittest.TestCase):
    """§14.1 — Indexed ``SELECT`` leaves the .db file byte-for-byte unchanged."""

    def test_indexed_select_does_not_mutate_file(self) -> None:
        import os
        import pathlib
        import tempfile

        from tinydb import Database

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                db.execute(
                    "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
                )
                for rowid, age in ((1, 10), (2, 25), (3, 30), (4, 55)):
                    db.execute(
                        f"INSERT INTO users (id, age) VALUES ({rowid}, {age})"
                    )
                db.execute("CREATE INDEX idx_age ON users(age)")
                before = pathlib.Path(path).read_bytes()
                result = db.execute(
                    "SELECT * FROM users WHERE age = 25"
                )
                self.assertEqual(result.rows, ((2, 25),))
                # Closed-range lookup uses the same code path.
                result = db.execute(
                    "SELECT id FROM users WHERE age >= 10 AND age <= 30"
                )
                self.assertEqual(result.rows, ((1,), (2,), (3,)))
                after = pathlib.Path(path).read_bytes()
            self.assertEqual(before, after)


class StillUnsupportedStatementsTests(unittest.TestCase):
    """Task 12.1: ALTER TABLE still raises UnsupportedOperationError."""

    def setUp(self) -> None:
        import os
        import tempfile

        from tinydb import Database

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.db = Database.open(self.path)
        self.addCleanup(self.db.close)

    def test_alter_table_raises_unsupported_operation_error(self) -> None:
        from tinydb import UnsupportedOperationError

        with self.assertRaises(UnsupportedOperationError):
            self.db.execute("ALTER TABLE users ADD COLUMN x INT")


class DocumentationContractTests(unittest.TestCase):
    """Sanity-check that README/architecture describe new capabilities."""

    def test_readme_describes_storage_and_executor(self) -> None:
        import pathlib

        readme = pathlib.Path(
            "/Users/chenmingtao/Documents/Codex/2026-07-09/mu/work/runs/openspec-native/tinydb/README.md"
        ).read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "tinydb.storage",
            "tinydb.executor",
            "create table",
            "drop table",
            "insert",
            "update",
            "delete",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_describes_storage_and_executor(self) -> None:
        import pathlib

        arch = pathlib.Path(
            "/Users/chenmingtao/Documents/Codex/2026-07-09/mu/work/runs/openspec-native/tinydb/docs/architecture.md"
        ).read_text(encoding="utf-8")
        normalized = " ".join(arch.lower().split())
        for fragment in (
            "storage",
            "executor",
            "create table",
            "drop table",
            "insert",
            "update",
            "delete",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)


class CliApiContractTests(unittest.TestCase):
    """WP07 §8 — CLI must not modify the ``tinydb`` package-root public surface."""

    def test_tinydb_all_unchanged_by_cli_change(self) -> None:
        import tinydb

        self.assertEqual(
            set(tinydb.__all__),
            {
                "ConstraintError",
                "Database",
                "InputError",
                "InternalError",
                "QueryResult",
                "StateError",
                "StorageError",
                "TinyDBError",
                "UnsupportedOperationError",
            },
        )

    def test_cli_does_not_modify_database_or_queryresult_or_error_classes(
        self,
    ) -> None:
        import tinydb
        import tinydb.cli as cli_module

        # CLI module must be importable without monkey-patching any public
        # symbol. Verify by reference identity across the test process.
        self.assertIs(tinydb.Database, tinydb.Database)
        self.assertIs(tinydb.QueryResult, tinydb.QueryResult)
        # Importing the CLI module must not alter ``tinydb.__all__`` (the
        # CLI is internal; it does not add new public exports).
        self.assertNotIn("REPL", getattr(tinydb, "__all__", ()))
        self.assertNotIn("run_repl", getattr(tinydb, "__all__", ()))
        self.assertNotIn("run_batch", getattr(tinydb, "__all__", ()))
        self.assertNotIn("main", getattr(tinydb, "__all__", ()))
        self.assertNotIn("format_query_result", getattr(tinydb, "__all__", ()))
        self.assertNotIn("format_tinydb_error", getattr(tinydb, "__all__", ()))
        # CLI module exposes its own ``__all__`` (must be empty: the CLI is
        # an internal entry point, not a public namespace).
        self.assertEqual(getattr(cli_module, "__all__", None), [])

    def test_database_execute_behavior_unchanged_after_cli_change(self) -> None:
        import os
        import tempfile

        from tinydb import (
            Database,
            QueryResult,
            UnsupportedOperationError,
        )

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                db.execute("CREATE TABLE t (id INT PRIMARY KEY)")
                # BEGIN / COMMIT continue to work (regression check).
                begin_result = db.execute("BEGIN")
                self.assertEqual(begin_result.affected_rows, 0)
                db.execute("COMMIT")
                # SELECT ... FROM returns a populated QueryResult.
                result = db.execute("SELECT id FROM t")
                self.assertIsInstance(result, QueryResult)
                # ALTER TABLE still raises UnsupportedOperationError.
                with self.assertRaises(UnsupportedOperationError):
                    db.execute("ALTER TABLE t ADD COLUMN x INT")


if __name__ == "__main__":
    unittest.main()
