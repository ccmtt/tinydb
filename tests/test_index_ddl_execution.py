"""Tests for index DDL execution (task group 8 of the wp05 change).

Covers ``Database.execute`` round-trips for ``CREATE INDEX`` /
``DROP INDEX`` plus the cascade behavior added to ``DROP TABLE``,
asserting on the public ``TinyDBError`` categories, ``__cause__``
preservation, and persistence across ``Database.open``.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from typing import Iterable
from unittest import mock

import tinydb
from tinydb import Database, QueryResult
from tinydb.errors import (
    ConstraintError,
    InputError,
    StateError,
    TinyDBError,
)
from tinydb.index import (
    IndexMaintenanceError,
    IndexNotFoundError,
)
from tinydb.storage import Storage


class _DatabaseHarness:
    """Open a fresh ``Database`` bound to a temporary ``.db`` file."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = str(pathlib.Path(self._tmp.name) / "tiny.db")
        self.database = Database.open(self.path)

    def close(self) -> None:
        self.database.close()
        self._tmp.cleanup()


def _fresh_harness() -> _DatabaseHarness:
    harness = _DatabaseHarness()
    return harness


class CreateIndexHappyPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _fresh_harness()
        self.db = self.harness.database
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT, "
            "name TEXT)"
        )
        self.db.execute("INSERT INTO users VALUES (1, 10, 'alice')")
        self.db.execute("INSERT INTO users VALUES (2, 25, 'bob')")
        self.db.execute("INSERT INTO users VALUES (3, 30, 'carol')")

    def tearDown(self) -> None:
        self.harness.close()

    def test_create_index_returns_empty_query_result(self) -> None:
        result = self.db.execute("CREATE INDEX idx_age ON users(age)")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_create_index_persists_on_reopen(self) -> None:
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        self.db.close()
        # Reopen and verify the index is still registered.
        reopened = Database.open(self.harness.path)
        try:
            entries = reopened._storage.list_indexes()  # noqa: SLF001
        finally:
            reopened.close()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.name, "idx_age")
        self.assertEqual(entry.table_name, "users")
        self.assertEqual(entry.column_name, "age")
        self.assertGreater(entry.root_index_metadata_page_id, 0)

    def test_create_index_does_not_mutate_storage_rows(self) -> None:
        # Snapshot table-row ids; ensure creating an index does not
        # change the row count nor the rows' positions.
        before = sorted(
            rowid for rowid, _ in self.db._storage.iter_rows("users")  # noqa: SLF001
        )
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        after = sorted(
            rowid for rowid, _ in self.db._storage.iter_rows("users")  # noqa: SLF001
        )
        self.assertEqual(before, after)

    def test_create_index_releases_orphan_pages_on_duplicate_name(
        self,
    ) -> None:
        # Register an index normally, then try to register another
        # index with the same name. The half-built second index must
        # release every page it allocated so no orphan pages remain.
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        page_ids_before = {
            entry.root_index_metadata_page_id
            for entry in self.db._storage.list_indexes()  # noqa: SLF001
        }
        with self.assertRaises(StateError):
            self.db.execute("CREATE INDEX idx_age ON users(age)")
        # No new index entries should have leaked into the registry.
        names = sorted(
            entry.name
            for entry in self.db._storage.list_indexes()  # noqa: SLF001
        )
        self.assertEqual(names, ["idx_age"])
        # And no new metadata page id should have been persisted.
        page_ids_after = {
            entry.root_index_metadata_page_id
            for entry in self.db._storage.list_indexes()  # noqa: SLF001
        }
        self.assertEqual(page_ids_after, page_ids_before)


class DropIndexHappyPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _fresh_harness()
        self.db = self.harness.database
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )
        self.db.execute("INSERT INTO users VALUES (1, 10)")
        self.db.execute("INSERT INTO users VALUES (2, 20)")
        self.db.execute("CREATE INDEX idx_age ON users(age)")

    def tearDown(self) -> None:
        self.harness.close()

    def test_drop_index_returns_empty_query_result(self) -> None:
        result = self.db.execute("DROP INDEX idx_age")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)

    def test_drop_index_removes_registry_entry(self) -> None:
        self.db.execute("DROP INDEX idx_age")
        entries = self.db._storage.list_indexes()  # noqa: SLF001
        self.assertEqual(tuple(entries), ())

    def test_drop_unknown_index_raises_state_error(self) -> None:
        with self.assertRaises(StateError) as ctx:
            self.db.execute("DROP INDEX idx_missing")
        # The originating catalog ``UnknownIndexError`` is preserved
        # as __cause__; it lives in ``tinydb.catalog`` and is NOT a
        # ``TinyDBError`` subclass.
        cause = ctx.exception.__cause__
        self.assertIsNotNone(cause)
        self.assertEqual(
            type(cause).__module__,
            "tinydb.catalog",
        )


class CreateIndexValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _fresh_harness()
        self.db = self.harness.database
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_unknown_table_raises_input_error(self) -> None:
        with self.assertRaises(InputError) as ctx:
            self.db.execute("CREATE INDEX idx_age ON missing(age)")
        self.assertIsInstance(ctx.exception, InputError)
        self.assertIn("missing", str(ctx.exception))

    def test_unknown_column_raises_input_error(self) -> None:
        with self.assertRaises(InputError) as ctx:
            self.db.execute(
                "CREATE INDEX idx_missing ON users(missing)"
            )
        self.assertIsInstance(ctx.exception, InputError)
        # The originating catalog exception is preserved as __cause__.
        cause = ctx.exception.__cause__
        self.assertIsNotNone(cause)
        self.assertEqual(
            type(cause).__module__, "tinydb.catalog",
        )

    def test_duplicate_index_name_raises_state_error(self) -> None:
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        with self.assertRaises(StateError) as ctx:
            self.db.execute("CREATE INDEX idx_age ON users(age)")
        cause = ctx.exception.__cause__
        self.assertIsNotNone(cause)
        self.assertEqual(
            type(cause).__module__, "tinydb.catalog",
        )


class DropTableIndexCascadeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _fresh_harness()
        self.db = self.harness.database
        self.db.execute(
            "CREATE TABLE users ("
            "id INT PRIMARY KEY, age INT, name TEXT)"
        )
        self.db.execute("INSERT INTO users VALUES (1, 10, 'alice')")
        self.db.execute("INSERT INTO users VALUES (2, 25, 'bob')")
        self.db.execute(
            "CREATE TABLE orders (oid INT PRIMARY KEY, qty INT)"
        )
        self.db.execute("INSERT INTO orders VALUES (1, 100)")

    def tearDown(self) -> None:
        self.harness.close()

    def test_drop_table_cascades_two_indexes(self) -> None:
        # Two indexes on the same table; both must be released and
        # their registry entries removed by the DROP TABLE cascade.
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        self.db.execute("CREATE INDEX idx_name ON users(name)")
        storage = self.db._storage  # noqa: SLF001
        self.assertEqual(len(storage.list_indexes()), 2)
        # DROP TABLE
        result = self.db.execute("DROP TABLE users")
        self.assertEqual(result.affected_rows, 0)
        # Both IndexDefinitions gone.
        names_for_table = sorted(
            entry.name
            for entry in storage.list_indexes()
        )
        self.assertEqual(names_for_table, [])
        # The unrelated ``orders`` index state is untouched (none
        # were registered, so the registry stays empty).
        self.assertEqual(tuple(storage.list_indexes()), ())

    def test_drop_table_with_no_indexes_matches_pre_wp05_behavior(
        self,
    ) -> None:
        # No indexes registered for ``orders``; the cascade must be a
        # no-op and not raise. Verify by running DROP TABLE cleanly.
        result = self.db.execute("DROP TABLE orders")
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.affected_rows, 0)
        # Tables list confirms ``orders`` is gone, ``users`` remains.
        self.assertNotIn("orders", self.db._catalog.list_tables())  # noqa: SLF001
        self.assertIn("users", self.db._catalog.list_tables())  # noqa: SLF001

    def test_drop_table_cascade_surfaces_constraint_error_with_cause(
        self,
    ) -> None:
        self.db.execute("CREATE INDEX idx_age ON users(age)")
        # Force Index.drop to raise IndexMaintenanceError from the
        # cascade path. The ``Database`` composition root must
        # translate it to ConstraintError with __cause__ preserved.
        with mock.patch(
            "tinydb.executor.Index.drop",
            side_effect=IndexMaintenanceError("synthetic"),
        ):
            with self.assertRaises(ConstraintError) as ctx:
                self.db.execute("DROP TABLE users")
        self.assertIsInstance(ctx.exception.__cause__, IndexMaintenanceError)


class IndexErrorTranslationTests(unittest.TestCase):
    """Direct ``Database.execute`` translation tests for index errors."""

    def setUp(self) -> None:
        self.harness = _fresh_harness()
        self.db = self.harness.database
        self.db.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, age INT)"
        )
        self.db.execute("INSERT INTO users VALUES (1, 10)")
        self.db.execute("CREATE INDEX idx_age ON users(age)")

    def tearDown(self) -> None:
        self.harness.close()

    def test_index_maintenance_error_translates_to_constraint_error(
        self,
    ) -> None:
        with mock.patch(
            "tinydb.executor.Index.drop",
            side_effect=IndexMaintenanceError("synthetic-maint"),
        ):
            with self.assertRaises(ConstraintError) as ctx:
                self.db.execute("DROP INDEX idx_age")
        self.assertIsInstance(ctx.exception.__cause__, IndexMaintenanceError)
        self.assertIn("synthetic-maint", str(ctx.exception.__cause__))

    def test_index_not_found_error_translates_to_constraint_error(
        self,
    ) -> None:
        with mock.patch(
            "tinydb.executor.Index.drop",
            side_effect=IndexNotFoundError("synthetic-not-found"),
        ):
            with self.assertRaises(ConstraintError) as ctx:
                self.db.execute("DROP INDEX idx_age")
        self.assertIsInstance(ctx.exception.__cause__, IndexNotFoundError)
        self.assertIn(
            "synthetic-not-found", str(ctx.exception.__cause__),
        )


class IndexPublicSurfaceIsolationTests(unittest.TestCase):
    """Index-internal exceptions and value objects are not re-exported."""

    def test_index_exceptions_not_in_package_root(self) -> None:
        for name in ("IndexMaintenanceError", "IndexNotFoundError"):
            self.assertFalse(hasattr(tinydb, name))
        self.assertNotIn("IndexMaintenanceError", tinydb.__all__)
        self.assertNotIn("IndexNotFoundError", tinydb.__all__)


if __name__ == "__main__":
    unittest.main()
