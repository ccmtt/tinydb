"""Tests for the ``Database.open(path)`` lifecycle and parameterless ``Database()``.

Covers task 11.5 of the wp03 change.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb import Database
from tinydb.errors import StorageError
from tinydb.storage import Storage


class DatabaseOpenTests(unittest.TestCase):
    def test_database_open_creates_file_for_new_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            self.assertFalse(os.path.exists(path))
            db = Database.open(path)
            try:
                self.assertTrue(os.path.exists(path))
                self.assertIsInstance(db._storage, Storage)
                self.assertIsNotNone(db._catalog)
            finally:
                db.close()

    def test_database_open_loads_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            db = Database.open(path)
            try:
                db.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)")
                db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
            finally:
                db.close()

            db2 = Database.open(path)
            try:
                self.assertTrue(db2._catalog.has_table("users"))
                self.assertEqual(
                    db2._storage.get_table_row_count("users"), 1,
                )
            finally:
                db2.close()


class DatabaseCloseTests(unittest.TestCase):
    def test_close_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            db = Database.open(path)
            db.close()
            db.close()  # second close must not raise

    def test_close_releases_file_handle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            db = Database.open(path)
            db.close()
            self.assertTrue(db._storage._closed)


class DatabaseContextManagerTests(unittest.TestCase):
    def test_with_statement_calls_close_on_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            with Database.open(path) as db:
                db.execute(
                    "CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL)"
                )
                db.execute("INSERT INTO t (id, name) VALUES (1, 'alice')")
            self.assertTrue(db._storage._closed)

            # Reopen and verify persistence.
            with Database.open(path) as db2:
                self.assertEqual(
                    db2._storage.get_table_row_count("t"), 1,
                )


class DatabaseParameterlessTests(unittest.TestCase):
    def test_parameterless_database_creates_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            before = set(os.listdir(directory))
            Database()
            after = set(os.listdir(directory))
            self.assertEqual(after, before)

    def test_execute_on_unopened_database_raises_storage_error(self) -> None:
        db = Database()
        with self.assertRaises(StorageError) as ctx:
            db.execute("SELECT 1")
        self.assertIn("not opened", str(ctx.exception).lower())


class DatabaseExecuteAfterCloseTests(unittest.TestCase):
    def test_execute_after_close_raises_storage_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            db = Database.open(path)
            db.close()
            with self.assertRaises(StorageError) as ctx:
                db.execute("CREATE TABLE t (id INT)")
            self.assertIn("closed", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()