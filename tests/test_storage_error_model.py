"""Tests for the storage layer's internal exception hierarchy.

These tests cover task 1.3 of the wp03 change: the storage layer exposes
its own exception tree rooted at ``StorageError`` (an internal class
inheriting from ``Exception`` and not from the public ``TinyDBError``),
and none of these classes are exported from the ``tinydb`` package root.
"""

from __future__ import annotations

import unittest


class StorageErrorHierarchyTests(unittest.TestCase):
    def test_storage_error_root_inherits_from_exception_only(self) -> None:
        from tinydb.errors import TinyDBError
        from tinydb.storage import (
            CorruptDatabaseError,
            InvalidStoragePathError,
            RowTooLargeError,
            StorageError,
            StorageIOError,
            UnknownRowError,
            UnknownTableError,
        )

        subclasses = (
            InvalidStoragePathError,
            UnknownTableError,
            UnknownRowError,
            StorageIOError,
            CorruptDatabaseError,
            RowTooLargeError,
        )

        for subclass in subclasses:
            with self.subTest(subclass=subclass.__name__):
                self.assertTrue(issubclass(subclass, StorageError))
                self.assertTrue(issubclass(subclass, Exception))
                self.assertFalse(
                    issubclass(subclass, TinyDBError),
                    f"{subclass.__name__} must not inherit from TinyDBError",
                )

        self.assertIs(StorageError.__base__, Exception)

    def test_every_storage_failure_mode_is_distinguishable_by_type(self) -> None:
        from tinydb.storage import (
            CorruptDatabaseError,
            InvalidStoragePathError,
            RowTooLargeError,
            StorageError,
            StorageIOError,
            UnknownRowError,
            UnknownTableError,
        )

        for failure, expected_type in (
            (InvalidStoragePathError("x"), InvalidStoragePathError),
            (UnknownTableError("x"), UnknownTableError),
            (UnknownRowError("x"), UnknownRowError),
            (StorageIOError("x"), StorageIOError),
            (CorruptDatabaseError("x"), CorruptDatabaseError),
            (RowTooLargeError("x"), RowTooLargeError),
        ):
            with self.subTest(expected_type=expected_type.__name__):
                self.assertIsInstance(failure, expected_type)
                self.assertIsInstance(failure, StorageError)


class StorageErrorNonExportTests(unittest.TestCase):
    def test_storage_internal_exception_names_are_not_exported_from_package_root(
        self,
    ) -> None:
        import tinydb

        # The names below are the *internal* storage exception classes
        # defined in ``tinydb.storage``. They must not be reachable as
        # attributes of the ``tinydb`` package root.
        forbidden_internal_names = {
            "InvalidStoragePathError",
            "UnknownTableError",
            "UnknownRowError",
            "StorageIOError",
            "CorruptDatabaseError",
            "RowTooLargeError",
        }
        for name in forbidden_internal_names:
            with self.subTest(name=name):
                self.assertNotIn(name, tinydb.__all__)
                self.assertFalse(
                    hasattr(tinydb, name),
                    f"tinydb.{name} must not be reachable from the package root",
                )

    def test_internal_storage_error_is_a_distinct_class_from_public_storage_error(
        self,
    ) -> None:
        from tinydb.errors import StorageError as PublicStorageError
        from tinydb.errors import TinyDBError
        from tinydb.storage import StorageError as InternalStorageError

        self.assertIsNot(InternalStorageError, PublicStorageError)
        self.assertTrue(issubclass(InternalStorageError, Exception))
        self.assertFalse(issubclass(InternalStorageError, TinyDBError))


if __name__ == "__main__":
    unittest.main()
