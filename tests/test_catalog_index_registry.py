"""Tests for catalog IndexRegistry (catalog-level index metadata).

Covers task group 2 of the wp05 change (catalog index registry: tasks 2.1-2.6).
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb.catalog import (
    Catalog,
    ColumnDefinition,
    ColumnType,
    IndexDefinition,
    IndexRegistry,
    InvalidColumnDefinitionError,
    UnknownColumnError,
    UnknownIndexError,
    UnknownTableError,
)
from tinydb.storage import Storage


_COLUMN_TYPE_TOKEN = {
    ColumnType.INT: 0,
    ColumnType.FLOAT: 1,
    ColumnType.BOOL: 2,
    ColumnType.TEXT: 3,
}


class _RegistryHarness:
    """Build a paired (Catalog, IndexRegistry, Storage) over a temp file."""

    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.catalog = Catalog()
        self.registry = IndexRegistry(
            catalog=self.catalog, storage=self.storage,
        )

    def add_table(
        self,
        name: str,
        columns: list,
    ) -> None:
        specs = tuple(
            (column.name, column.type.name) for column in columns
        )
        self.storage.register_table(name, specs)
        self.catalog.create_table(name, columns)

    def close(self) -> None:
        self.storage.close()
        self._tmp.cleanup()


class IndexDefinitionValueObjectTests(unittest.TestCase):
    def test_index_definition_is_frozen(self) -> None:
        import dataclasses
        definition = IndexDefinition(
            name="idx_age",
            table_name="users",
            column_name="age",
            column_type=ColumnType.INT,
            root_page_id=7,
        )
        with self.assertRaises(dataclasses.FrozenInstanceError):
            definition.name = "other"  # type: ignore[misc]

    def test_index_definition_fields_are_accessible(self) -> None:
        definition = IndexDefinition(
            name="idx",
            table_name="t",
            column_name="c",
            column_type=ColumnType.TEXT,
            root_page_id=42,
        )
        self.assertEqual(definition.name, "idx")
        self.assertEqual(definition.table_name, "t")
        self.assertEqual(definition.column_name, "c")
        self.assertIs(definition.column_type, ColumnType.TEXT)
        self.assertEqual(definition.root_page_id, 42)


class IndexDefinitionNotPublicExportTests(unittest.TestCase):
    def test_index_definition_not_re_exported_from_package_root(self) -> None:
        import tinydb

        self.assertFalse(hasattr(tinydb, "IndexDefinition"))


class IndexRegistryBasicOperationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _RegistryHarness()
        self.harness.add_table(
            "users",
            [
                ColumnDefinition(name="id", type=ColumnType.INT),
                ColumnDefinition(name="age", type=ColumnType.INT),
                ColumnDefinition(name="name", type=ColumnType.TEXT),
            ],
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_register_index_returns_definition(self) -> None:
        definition = self.harness.registry.register_index(
            "idx_age", "users", "age", ColumnType.INT,
        )
        self.assertIsInstance(definition, IndexDefinition)
        self.assertEqual(definition.name, "idx_age")
        self.assertEqual(definition.table_name, "users")
        self.assertEqual(definition.column_name, "age")
        self.assertIs(definition.column_type, ColumnType.INT)

    def test_register_index_starts_with_root_page_id_zero(self) -> None:
        # Until Index.build writes the metadata page, root_page_id is 0.
        definition = self.harness.registry.register_index(
            "idx_age", "users", "age", ColumnType.INT,
        )
        self.assertEqual(definition.root_page_id, 0)

    def test_get_index_returns_definition(self) -> None:
        self.harness.registry.register_index(
            "idx_age", "users", "age", ColumnType.INT,
        )
        definition = self.harness.registry.get_index("idx_age")
        self.assertEqual(definition.name, "idx_age")

    def test_get_index_unknown_raises(self) -> None:
        with self.assertRaises(UnknownIndexError):
            self.harness.registry.get_index("missing")

    def test_list_indexes_returns_tuple(self) -> None:
        self.harness.registry.register_index(
            "idx_age", "users", "age", ColumnType.INT,
        )
        self.harness.registry.register_index(
            "idx_name", "users", "name", ColumnType.TEXT,
        )
        names = tuple(
            definition.name
            for definition in self.harness.registry.list_indexes()
        )
        self.assertEqual(set(names), {"idx_age", "idx_name"})

    def test_list_indexes_for_table_filters_by_table(self) -> None:
        self.harness.add_table(
            "orders",
            [ColumnDefinition(name="id", type=ColumnType.INT)],
        )
        self.harness.registry.register_index(
            "idx_users_age", "users", "age", ColumnType.INT,
        )
        self.harness.registry.register_index(
            "idx_orders_id", "orders", "id", ColumnType.INT,
        )
        users_indexes = tuple(
            d.name
            for d in self.harness.registry.list_indexes(table_name="users")
        )
        self.assertEqual(users_indexes, ("idx_users_age",))

    def test_drop_index_removes_definition(self) -> None:
        self.harness.registry.register_index(
            "idx_age", "users", "age", ColumnType.INT,
        )
        self.harness.registry.drop_index("idx_age")
        with self.assertRaises(UnknownIndexError):
            self.harness.registry.get_index("idx_age")

    def test_drop_index_unknown_raises(self) -> None:
        with self.assertRaises(UnknownIndexError):
            self.harness.registry.drop_index("missing")


class IndexRegistryValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _RegistryHarness()
        self.harness.add_table(
            "users",
            [
                ColumnDefinition(name="id", type=ColumnType.INT),
                ColumnDefinition(name="age", type=ColumnType.INT),
                ColumnDefinition(name="name", type=ColumnType.TEXT),
            ],
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_duplicate_index_name_rejected(self) -> None:
        self.harness.registry.register_index(
            "idx_age", "users", "age", ColumnType.INT,
        )
        with self.assertRaises(Exception):
            self.harness.registry.register_index(
                "idx_age", "users", "age", ColumnType.INT,
            )

    def test_unknown_table_rejected(self) -> None:
        with self.assertRaises(UnknownTableError):
            self.harness.registry.register_index(
                "idx", "missing", "age", ColumnType.INT,
            )

    def test_unknown_column_rejected(self) -> None:
        with self.assertRaises(UnknownColumnError):
            self.harness.registry.register_index(
                "idx", "users", "missing_col", ColumnType.INT,
            )

    def test_non_indexable_column_type_rejected(self) -> None:
        # All four column types are indexable per design; non-indexable
        # would be a future type. We exercise type validation by passing
        # a non-ColumnType sentinel.
        with self.assertRaises(InvalidColumnDefinitionError):
            self.harness.registry.register_index(
                "idx", "users", "age", "INT",  # type: ignore[arg-type]
            )


class IndexRegistryPersistenceTests(unittest.TestCase):
    def test_register_persists_to_storage_and_reloads_on_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            catalog = Catalog()
            catalog.create_table(
                "users",
                [
                    ColumnDefinition(name="id", type=ColumnType.INT),
                    ColumnDefinition(name="age", type=ColumnType.INT),
                ],
            )
            storage.register_table(
                "users",
                (("id", "INT"), ("age", "INT")),
            )
            registry = IndexRegistry(catalog=catalog, storage=storage)
            registry.register_index("idx_age", "users", "age", ColumnType.INT)
            storage.flush()
            storage.close()

            # Reopen and rebuild catalog + registry from persisted state.
            storage2 = Storage.open(path)
            catalog2 = Catalog()
            for table_name in storage2.list_tables():
                specs = storage2.get_table_specs(table_name)
                columns = [
                    ColumnDefinition(
                        name=n,
                        type=ColumnType[t],
                        constraints=(),
                    )
                    for n, t in specs
                ]
                catalog2.create_table(table_name, columns)
            registry2 = IndexRegistry(catalog=catalog2, storage=storage2)
            definition = registry2.get_index("idx_age")
            self.assertEqual(definition.table_name, "users")
            self.assertEqual(definition.column_name, "age")
            self.assertIs(definition.column_type, ColumnType.INT)
            storage2.close()

    def test_drop_persists_to_storage_and_reloads_on_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            catalog = Catalog()
            catalog.create_table(
                "users",
                [ColumnDefinition(name="age", type=ColumnType.INT)],
            )
            storage.register_table("users", (("age", "INT"),))
            registry = IndexRegistry(catalog=catalog, storage=storage)
            registry.register_index("idx_age", "users", "age", ColumnType.INT)
            registry.drop_index("idx_age")
            storage.flush()
            storage.close()

            storage2 = Storage.open(path)
            catalog2 = Catalog()
            for table_name in storage2.list_tables():
                specs = storage2.get_table_specs(table_name)
                columns = [
                    ColumnDefinition(
                        name=n, type=ColumnType[t], constraints=(),
                    )
                    for n, t in specs
                ]
                catalog2.create_table(table_name, columns)
            registry2 = IndexRegistry(catalog=catalog2, storage=storage2)
            self.assertEqual(
                list(registry2.list_indexes()), [],
            )
            storage2.close()


if __name__ == "__main__":
    unittest.main()