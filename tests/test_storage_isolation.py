"""Storage boundary isolation tests.

Covers task 7.1 of the wp03 change.

Asserts that ``tinydb.storage`` does not import any other internal
boundary (``parser``, ``executor``, ``catalog``, ``index``,
``transaction``, ``cli``, ``database``) and that no storage symbol is
reachable from the public ``tinydb`` package root.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
import unittest

import tinydb

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE_ROOT = PROJECT_ROOT / "tinydb"
STORAGE_PATH = PACKAGE_ROOT / "storage.py"

FORBIDDEN_STORAGE_IMPORTS = frozenset({
    "tinydb",
    "tinydb.parser",
    "tinydb.executor",
    "tinydb.catalog",
    "tinydb.index",
    "tinydb.transaction",
    "tinydb.cli",
    "tinydb.database",
    "tinydb.result",
    "tinydb.errors",
})


def _storage_imports() -> set[str]:
    source = STORAGE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("tinydb"):
                    imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith("tinydb") or node.level:
                full = module if not node.level else f"<relative:{node.level}>"
                imports.add(full)
    return imports


class StorageImportDirectionTests(unittest.TestCase):
    def test_storage_does_not_import_other_boundaries_or_database(self) -> None:
        storage_imports = _storage_imports()
        self.assertEqual(
            storage_imports & FORBIDDEN_STORAGE_IMPORTS,
            set(),
            f"storage imports forbidden modules: {storage_imports & FORBIDDEN_STORAGE_IMPORTS}",
        )


class StoragePublicSurfaceTests(unittest.TestCase):
    def test_storage_module_level_symbols_are_not_exported_from_package_root(self) -> None:
        # The public API exposes only the storage exception category as
        # ``tinydb.StorageError`` (which is the public class from
        # ``tinydb.errors``); none of the storage module's other
        # symbols may be re-exported from the package root.
        forbidden = {
            "Storage",
            "PAGE_SIZE",
            "FILE_MAGIC",
            "FILE_VERSION",
            "BUFFER_POOL_CAPACITY",
            "NO_NEXT_PAGE",
            "SLOT_ENTRY_SIZE",
            "serialize_row",
            "deserialize_row",
            "_BufferPool",
            "_CatalogEntry",
            "_ColumnSpec",
        }
        leaked = forbidden & set(getattr(tinydb, "__all__", ()))
        self.assertEqual(leaked, set())

    def test_storage_internal_exception_classes_are_not_reachable_via_tinydb(
        self,
    ) -> None:
        # Each internal storage exception name (other than the public
        # ``StorageError``) must not be reachable as an attribute of
        # the package root.
        for name in (
            "InvalidStoragePathError",
            "UnknownTableError",
            "UnknownRowError",
            "StorageIOError",
            "CorruptDatabaseError",
            "RowTooLargeError",
        ):
            with self.subTest(name=name):
                self.assertFalse(
                    hasattr(tinydb, name),
                    f"tinydb.{name} should not be importable from package root",
                )

    def test_storage_internal_and_public_storage_error_are_distinct_classes(
        self,
    ) -> None:
        # The public ``tinydb.StorageError`` is the user-facing
        # category; the storage layer defines its own internal
        # ``StorageError`` that inherits from ``Exception`` (not from
        # ``TinyDBError``). The two classes must be distinct so that
        # ``except tinydb.StorageError`` does not accidentally catch
        # the internal one and vice versa.
        from tinydb.errors import StorageError as PublicStorageError
        from tinydb.storage import StorageError as InternalStorageError

        self.assertIsNot(InternalStorageError, PublicStorageError)
        self.assertFalse(
            issubclass(InternalStorageError, PublicStorageError)
        )
        self.assertFalse(
            issubclass(PublicStorageError, InternalStorageError)
        )


class StorageStandaloneOperationTests(unittest.TestCase):
    def test_storage_module_imports_without_parser_executor_catalog(self) -> None:
        # Importing tinydb.storage must not transitively load parser,
        # executor, catalog, index, transaction, cli, or database.
        import sys
        before = set(sys.modules)
        try:
            importlib.import_module("tinydb.storage")
            after = set(sys.modules)
            forbidden_prefixes = (
                "tinydb.parser",
                "tinydb.executor",
                "tinydb.catalog",
                "tinydb.index",
                "tinydb.transaction",
                "tinydb.cli",
                "tinydb.database",
            )
            for module_name in after - before:
                for forbidden in forbidden_prefixes:
                    if module_name == forbidden or module_name.startswith(
                        forbidden + "."
                    ):
                        self.fail(
                            f"tinydb.storage transitively imported {module_name}"
                        )
        finally:
            # No persistent state to clean up.
            pass


if __name__ == "__main__":
    unittest.main()