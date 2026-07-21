from __future__ import annotations

import dataclasses
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import Any


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _column(name: str, type_: Any, *constraints: Any) -> Any:
    from tinydb.catalog import ColumnDefinition, ColumnType

    return ColumnDefinition(name=name, type=type_, constraints=constraints)


def _build_catalog() -> Any:
    from tinydb.catalog import Catalog

    return Catalog()


def _build_int_table(*, name: str = "users", not_null: bool = True) -> Any:
    from tinydb.catalog import ColumnConstraint, ColumnType

    constraints = (ColumnConstraint.NOT_NULL,) if not_null else ()
    catalog = _build_catalog()
    catalog.create_table(name, [_column("id", ColumnType.INT, *constraints)])
    return catalog


class ColumnTypeEnumTests(unittest.TestCase):
    def test_column_type_exposes_exactly_four_members(self) -> None:
        from tinydb.catalog import ColumnType

        self.assertEqual(
            {member.name for member in ColumnType},
            {"INT", "FLOAT", "TEXT", "BOOL"},
        )


class ColumnConstraintEnumTests(unittest.TestCase):
    def test_column_constraint_exposes_exactly_three_members(self) -> None:
        from tinydb.catalog import ColumnConstraint

        self.assertEqual(
            {member.name for member in ColumnConstraint},
            {"PRIMARY_KEY", "NOT_NULL", "UNIQUE"},
        )


class CatalogErrorHierarchyTests(unittest.TestCase):
    def test_each_subclass_inherits_from_catalog_error_only(self) -> None:
        from tinydb.catalog import (
            CatalogError,
            ConstraintConflictError,
            DuplicateTableError,
            InvalidColumnDefinitionError,
            MissingColumnValueError,
            TypeMismatchError,
            UnknownColumnError,
            UnknownTableError,
        )

        subclasses = (
            DuplicateTableError,
            UnknownTableError,
            UnknownColumnError,
            InvalidColumnDefinitionError,
            ConstraintConflictError,
            TypeMismatchError,
            MissingColumnValueError,
        )

        for subclass in subclasses:
            with self.subTest(subclass=subclass.__name__):
                self.assertTrue(issubclass(subclass, CatalogError))
                self.assertIs(subclass.__base__, CatalogError)
                self.assertIsNotNone(subclass.__name__)

    def test_catalog_error_is_not_a_tinydb_public_error(self) -> None:
        from tinydb.catalog import CatalogError
        from tinydb.errors import TinyDBError

        self.assertFalse(issubclass(CatalogError, TinyDBError))
        self.assertFalse(issubclass(CatalogError, Exception) is False)

    def test_each_failure_mode_raises_a_distinct_subclass(self) -> None:
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
            ConstraintConflictError,
            DuplicateTableError,
            InvalidColumnDefinitionError,
            MissingColumnValueError,
            TypeMismatchError,
            UnknownColumnError,
            UnknownTableError,
        )

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [_column("id", ColumnType.INT, ColumnConstraint.PRIMARY_KEY)],
        )

        with self.assertRaises(DuplicateTableError):
            catalog.create_table(
                "people",
                [_column("id", ColumnType.INT, ColumnConstraint.PRIMARY_KEY)],
            )

        with self.assertRaises(UnknownTableError):
            catalog.get_table("missing")

        with self.assertRaises(UnknownColumnError):
            catalog.get_column("people", "nope")

        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table("bad", [_column("", ColumnType.INT)])

        with self.assertRaises(ConstraintConflictError):
            catalog.create_table(
                "two_pks",
                [
                    _column("a", ColumnType.INT, ColumnConstraint.PRIMARY_KEY),
                    _column("b", ColumnType.INT, ColumnConstraint.PRIMARY_KEY),
                ],
            )

        with self.assertRaises(TypeMismatchError):
            catalog.validate_insert(
                catalog.get_table("people"), None, ["not-an-int"]
            )

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_insert(catalog.get_table("people"), None, [None])


class CatalogPackageSurfaceTests(unittest.TestCase):
    def test_catalog_symbols_are_not_in_package_root_all(self) -> None:
        import tinydb

        forbidden = {
            "Catalog",
            "CatalogError",
            "ColumnType",
            "ColumnConstraint",
            "ColumnDefinition",
            "TableSchema",
            "DuplicateTableError",
            "UnknownTableError",
            "UnknownColumnError",
            "InvalidColumnDefinitionError",
            "ConstraintConflictError",
            "TypeMismatchError",
            "MissingColumnValueError",
            "create_table",
            "drop_table",
            "validate_insert",
            "validate_update",
        }

        for name in forbidden:
            with self.subTest(name=name):
                self.assertNotIn(name, tinydb.__all__)

    def test_catalog_symbols_are_reachable_only_via_internal_module(self) -> None:
        # All catalog types must be importable from tinydb.catalog.
        from tinydb.catalog import (  # noqa: F401
            Catalog,
            CatalogError,
            ColumnConstraint,
            ColumnDefinition,
            ColumnType,
            ConstraintConflictError,
            DuplicateTableError,
            InvalidColumnDefinitionError,
            MissingColumnValueError,
            TableSchema,
            TypeMismatchError,
            UnknownColumnError,
            UnknownTableError,
        )

        # And tinydb does not re-export any of them.
        import tinydb

        exposed = {
            name
            for name in (
                "Catalog",
                "CatalogError",
                "ColumnType",
                "ColumnConstraint",
                "ColumnDefinition",
                "TableSchema",
            )
            if hasattr(tinydb, name)
        }
        self.assertEqual(exposed, set())


class ImmutableValueObjectTests(unittest.TestCase):
    def test_column_definition_is_frozen(self) -> None:
        from tinydb.catalog import ColumnType

        column = _column("id", ColumnType.INT)

        with self.assertRaises(dataclasses.FrozenInstanceError):
            column.name = "renamed"  # type: ignore[misc]

    def test_table_schema_is_frozen(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table("t", [_column("id", ColumnType.INT)])
        schema = catalog.get_table("t")

        with self.assertRaises(dataclasses.FrozenInstanceError):
            schema.name = "renamed"  # type: ignore[misc]

    def test_table_schema_preserves_column_order(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "ordering",
            [
                _column("c", ColumnType.INT),
                _column("a", ColumnType.INT),
                _column("b", ColumnType.INT),
            ],
        )

        columns = [column.name for column in catalog.get_table("ordering").columns]
        self.assertEqual(columns, ["c", "a", "b"])

    def test_primary_key_implies_not_null_and_unique(self) -> None:
        from tinydb.catalog import ColumnConstraint, ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "widgets",
            [_column("id", ColumnType.INT, ColumnConstraint.PRIMARY_KEY)],
        )
        schema = catalog.get_table("widgets")

        self.assertEqual(schema.primary_key_columns, ("id",))
        self.assertIn("id", schema.not_null_columns)
        self.assertIn("id", schema.unique_columns)

    def test_redundant_not_null_on_primary_key_is_not_a_conflict(self) -> None:
        from tinydb.catalog import ColumnConstraint, ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "explicit_pk",
            [
                _column(
                    "id",
                    ColumnType.INT,
                    ColumnConstraint.PRIMARY_KEY,
                    ColumnConstraint.NOT_NULL,
                )
            ],
        )
        schema = catalog.get_table("explicit_pk")

        constraints = list(schema.columns[0].constraints)
        self.assertIn(ColumnConstraint.PRIMARY_KEY, constraints)
        self.assertIn(ColumnConstraint.NOT_NULL, constraints)
        self.assertIn("id", schema.not_null_columns)
        self.assertIn("id", schema.unique_columns)

    def test_duplicate_not_null_declarations_are_deduplicated(self) -> None:
        from tinydb.catalog import ColumnConstraint, ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "dup",
            [
                _column(
                    "name",
                    ColumnType.TEXT,
                    ColumnConstraint.NOT_NULL,
                    ColumnConstraint.NOT_NULL,
                )
            ],
        )

        constraints = list(catalog.get_table("dup").columns[0].constraints)
        self.assertEqual(constraints.count(ColumnConstraint.NOT_NULL), 1)


class CatalogStateContainerTests(unittest.TestCase):
    def test_new_catalog_starts_empty(self) -> None:
        catalog = _build_catalog()

        self.assertEqual(catalog.list_tables(), ())
        self.assertEqual(len(catalog.list_tables()), 0)

    def test_catalog_lists_tables_in_registration_order(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table("alpha", [_column("id", ColumnType.INT)])
        catalog.create_table("beta", [_column("id", ColumnType.INT)])
        catalog.create_table("gamma", [_column("id", ColumnType.INT)])

        self.assertEqual(catalog.list_tables(), ("alpha", "beta", "gamma"))

    def test_create_table_returns_a_frozen_table_schema(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        schema = catalog.create_table(
            "frozen", [_column("id", ColumnType.INT)]
        )

        with self.assertRaises(dataclasses.FrozenInstanceError):
            schema.name = "other"  # type: ignore[misc]


class CreateTableValidationTests(unittest.TestCase):
    def test_duplicate_table_name_is_rejected(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table("dup", [_column("id", ColumnType.INT)])

        with self.assertRaises(Exception) as ctx:
            catalog.create_table("dup", [_column("id", ColumnType.INT)])

        from tinydb.catalog import DuplicateTableError

        self.assertIsInstance(ctx.exception, DuplicateTableError)
        # Original schema preserved.
        self.assertEqual(
            [c.name for c in catalog.get_table("dup").columns], ["id"]
        )

    def test_empty_column_list_is_rejected(self) -> None:
        from tinydb.catalog import InvalidColumnDefinitionError

        catalog = _build_catalog()
        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table("empty", [])

    def test_empty_table_name_is_rejected(self) -> None:
        from tinydb.catalog import ColumnType, InvalidColumnDefinitionError

        catalog = _build_catalog()
        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table("", [_column("id", ColumnType.INT)])

    def test_duplicate_column_name_is_rejected(self) -> None:
        from tinydb.catalog import ColumnType, InvalidColumnDefinitionError

        catalog = _build_catalog()
        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table(
                "dup_col",
                [
                    _column("id", ColumnType.INT),
                    _column("id", ColumnType.TEXT),
                ],
            )

    def test_empty_column_name_is_rejected(self) -> None:
        from tinydb.catalog import ColumnType, InvalidColumnDefinitionError

        catalog = _build_catalog()
        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table("bad", [_column("", ColumnType.INT)])

    def test_multiple_primary_key_columns_are_rejected(self) -> None:
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
            ConstraintConflictError,
        )

        catalog = _build_catalog()
        with self.assertRaises(ConstraintConflictError):
            catalog.create_table(
                "two_pks",
                [
                    _column(
                        "a", ColumnType.INT, ColumnConstraint.PRIMARY_KEY
                    ),
                    _column(
                        "b", ColumnType.INT, ColumnConstraint.PRIMARY_KEY
                    ),
                ],
            )

    def test_unsupported_column_type_is_rejected(self) -> None:
        from tinydb.catalog import InvalidColumnDefinitionError

        catalog = _build_catalog()
        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table("bad_type", [_column("id", "BLOB")])

    def test_unsupported_constraint_is_rejected(self) -> None:
        from tinydb.catalog import (
            ColumnType,
            InvalidColumnDefinitionError,
        )

        catalog = _build_catalog()
        with self.assertRaises(InvalidColumnDefinitionError):
            catalog.create_table("bad_con", [_column("id", ColumnType.INT, "FOREIGN_KEY")])

    def test_failed_create_leaves_catalog_state_unchanged(self) -> None:
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
        )

        catalog = _build_catalog()
        catalog.create_table("first", [_column("id", ColumnType.INT)])

        with self.assertRaises(Exception):
            catalog.create_table(
                "bad",
                [
                    _column(
                        "a",
                        ColumnType.INT,
                        ColumnConstraint.PRIMARY_KEY,
                    ),
                    _column(
                        "b",
                        ColumnType.INT,
                        ColumnConstraint.PRIMARY_KEY,
                    ),
                ],
            )

        self.assertEqual(catalog.list_tables(), ("first",))


class DropTableTests(unittest.TestCase):
    def test_existing_table_can_be_dropped(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table("doomed", [_column("id", ColumnType.INT)])

        catalog.drop_table("doomed")

        self.assertNotIn("doomed", catalog.list_tables())
        self.assertFalse(catalog.has_table("doomed"))

    def test_dropping_unknown_table_raises(self) -> None:
        from tinydb.catalog import UnknownTableError

        catalog = _build_catalog()
        with self.assertRaises(UnknownTableError):
            catalog.drop_table("ghost")

    def test_double_drop_raises(self) -> None:
        from tinydb.catalog import ColumnType, UnknownTableError

        catalog = _build_catalog()
        catalog.create_table("once", [_column("id", ColumnType.INT)])
        catalog.drop_table("once")

        with self.assertRaises(UnknownTableError):
            catalog.drop_table("once")


class NameResolutionTests(unittest.TestCase):
    def test_has_table_returns_false_for_unknown(self) -> None:
        catalog = _build_catalog()
        self.assertFalse(catalog.has_table("absent"))

    def test_get_table_raises_for_unknown(self) -> None:
        from tinydb.catalog import UnknownTableError

        catalog = _build_catalog()
        with self.assertRaises(UnknownTableError):
            catalog.get_table("absent")

    def test_get_column_raises_for_unknown_column(self) -> None:
        from tinydb.catalog import ColumnType, UnknownColumnError

        catalog = _build_catalog()
        catalog.create_table("t", [_column("id", ColumnType.INT)])

        with self.assertRaises(UnknownColumnError):
            catalog.get_column("t", "nope")

    def test_registered_names_resolve(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table("t", [_column("id", ColumnType.INT)])

        self.assertTrue(catalog.has_table("t"))
        schema = catalog.get_table("t")
        column = catalog.get_column("t", "id")
        self.assertEqual(schema.name, "t")
        self.assertEqual(column.name, "id")
        self.assertIs(column, schema.columns[0])

    def test_names_are_case_sensitive(self) -> None:
        from tinydb.catalog import ColumnType, UnknownTableError

        catalog = _build_catalog()
        catalog.create_table("Users", [_column("id", ColumnType.INT)])

        self.assertTrue(catalog.has_table("Users"))
        self.assertFalse(catalog.has_table("users"))
        self.assertFalse(catalog.has_table("USERS"))

        with self.assertRaises(UnknownTableError):
            catalog.get_table("users")

        # Column names are also case-sensitive.
        self.assertTrue(
            catalog.get_column("Users", "id").name == "id"
        )
        with self.assertRaises(Exception):
            catalog.get_column("Users", "ID")


class InsertValidationTests(unittest.TestCase):
    def test_insert_with_matching_columns_and_types_succeeds(self) -> None:
        from tinydb.catalog import ColumnConstraint, ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column("id", ColumnType.INT, ColumnConstraint.PRIMARY_KEY),
                _column("name", ColumnType.TEXT),
            ],
        )

        catalog.validate_insert(
            catalog.get_table("people"), None, [1, "Ada"]
        )
        catalog.validate_insert(
            catalog.get_table("people"), ["id", "name"], [2, "Grace"]
        )

    def test_insert_with_mismatched_lengths_raises(self) -> None:
        from tinydb.catalog import ColumnType, MissingColumnValueError

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column("id", ColumnType.INT),
                _column("name", ColumnType.TEXT),
            ],
        )

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_insert(
                catalog.get_table("people"), ["id"], [1, "Ada"]
            )

    def test_insert_with_unknown_target_column_raises(self) -> None:
        from tinydb.catalog import ColumnType, UnknownColumnError

        catalog = _build_catalog()
        catalog.create_table("people", [_column("id", ColumnType.INT)])

        with self.assertRaises(UnknownColumnError):
            catalog.validate_insert(
                catalog.get_table("people"), ["nope"], [1]
            )

    def test_insert_with_type_incompatible_value_raises(self) -> None:
        from tinydb.catalog import ColumnType, TypeMismatchError

        catalog = _build_catalog()
        catalog.create_table("people", [_column("id", ColumnType.INT)])

        with self.assertRaises(TypeMismatchError):
            catalog.validate_insert(
                catalog.get_table("people"), None, ["not-an-int"]
            )

    def test_insert_with_null_into_not_null_column_raises(self) -> None:
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
            MissingColumnValueError,
        )

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column(
                    "id",
                    ColumnType.INT,
                    ColumnConstraint.NOT_NULL,
                )
            ],
        )

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_insert(
                catalog.get_table("people"), None, [None]
            )

    def test_insert_with_null_into_primary_key_column_raises(self) -> None:
        # Spec R11.S1 sub-case: a None value supplied to a PRIMARY KEY
        # column is a not-null violation because PRIMARY KEY implies
        # NOT NULL. The catalog raises MissingColumnValueError, the same
        # class it raises for None into an explicit NOT NULL column.
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
            MissingColumnValueError,
        )

        catalog = _build_catalog()
        catalog.create_table(
            "widgets",
            [
                _column(
                    "id",
                    ColumnType.INT,
                    ColumnConstraint.PRIMARY_KEY,
                )
            ],
        )

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_insert(
                catalog.get_table("widgets"), None, [None]
            )

    def test_insert_with_omitted_columns_requires_full_row(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column("id", ColumnType.INT),
                _column("name", ColumnType.TEXT),
            ],
        )

        # Matching length, all types OK.
        catalog.validate_insert(
            catalog.get_table("people"), None, [1, "Ada"]
        )

        # Length mismatch raises.
        from tinydb.catalog import MissingColumnValueError

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_insert(
                catalog.get_table("people"), None, [1]
            )

    def test_successful_insert_validation_does_not_mutate(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column("id", ColumnType.INT),
                _column("name", ColumnType.TEXT),
            ],
        )
        before = list(catalog.get_table("people").columns)

        catalog.validate_insert(
            catalog.get_table("people"), None, [1, "Ada"]
        )

        after = list(catalog.get_table("people").columns)
        self.assertEqual(before, after)
        self.assertEqual(catalog.list_tables(), ("people",))


class UpdateValidationTests(unittest.TestCase):
    def test_update_with_valid_assignments_succeeds(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column("id", ColumnType.INT),
                _column("name", ColumnType.TEXT),
            ],
        )

        catalog.validate_update(
            catalog.get_table("people"),
            [("name", "New")],
        )

    def test_update_with_unknown_assigned_column_raises(self) -> None:
        from tinydb.catalog import ColumnType, UnknownColumnError

        catalog = _build_catalog()
        catalog.create_table("people", [_column("id", ColumnType.INT)])

        with self.assertRaises(UnknownColumnError):
            catalog.validate_update(
                catalog.get_table("people"),
                [("nope", 1)],
            )

    def test_update_with_type_incompatible_value_raises(self) -> None:
        from tinydb.catalog import ColumnType, TypeMismatchError

        catalog = _build_catalog()
        catalog.create_table("people", [_column("id", ColumnType.INT)])

        with self.assertRaises(TypeMismatchError):
            catalog.validate_update(
                catalog.get_table("people"),
                [("id", "not-an-int")],
            )

    def test_update_with_null_into_not_null_column_raises(self) -> None:
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
            MissingColumnValueError,
        )

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column(
                    "id",
                    ColumnType.INT,
                    ColumnConstraint.NOT_NULL,
                )
            ],
        )

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_update(
                catalog.get_table("people"),
                [("id", None)],
            )

    def test_update_with_null_into_primary_key_column_raises(self) -> None:
        # Mirror of the INSERT counterpart for the spec R11.S1 sub-case:
        # UPDATE ... id = NULL against a PRIMARY KEY column is rejected
        # with MissingColumnValueError because PRIMARY KEY implies NOT NULL.
        from tinydb.catalog import (
            ColumnConstraint,
            ColumnType,
            MissingColumnValueError,
        )

        catalog = _build_catalog()
        catalog.create_table(
            "widgets",
            [
                _column(
                    "id",
                    ColumnType.INT,
                    ColumnConstraint.PRIMARY_KEY,
                )
            ],
        )

        with self.assertRaises(MissingColumnValueError):
            catalog.validate_update(
                catalog.get_table("widgets"),
                [("id", None)],
            )

    def test_successful_update_validation_does_not_mutate(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "people",
            [
                _column("id", ColumnType.INT),
                _column("name", ColumnType.TEXT),
            ],
        )
        before = list(catalog.get_table("people").columns)

        catalog.validate_update(
            catalog.get_table("people"),
            [("name", "Updated")],
        )

        after = list(catalog.get_table("people").columns)
        self.assertEqual(before, after)
        self.assertEqual(catalog.list_tables(), ("people",))


class TypeCompatibilityTruthTableTests(unittest.TestCase):
    def test_each_native_python_type_matches_its_column_type(self) -> None:
        from tinydb.catalog import is_type_compatible, ColumnType

        cases = (
            (True, ColumnType.BOOL),
            (1, ColumnType.INT),
            (1.0, ColumnType.FLOAT),
            ("x", ColumnType.TEXT),
        )
        for value, column_type in cases:
            with self.subTest(value=type(value).__name__, column=column_type.name):
                self.assertTrue(is_type_compatible(value, column_type))

    def test_cross_type_pairs_are_rejected(self) -> None:
        from tinydb.catalog import is_type_compatible, ColumnType

        # bool is NOT int, int is NOT float, str is NOT int, etc.
        rejected = (
            (True, ColumnType.INT),
            (True, ColumnType.FLOAT),
            (True, ColumnType.TEXT),
            (1, ColumnType.BOOL),
            (1, ColumnType.FLOAT),
            (1, ColumnType.TEXT),
            (1.0, ColumnType.BOOL),
            (1.0, ColumnType.INT),
            (1.0, ColumnType.TEXT),
            ("x", ColumnType.BOOL),
            ("x", ColumnType.INT),
            ("x", ColumnType.FLOAT),
        )
        for value, column_type in rejected:
            with self.subTest(value=type(value).__name__, column=column_type.name):
                self.assertFalse(is_type_compatible(value, column_type))

    def test_none_is_compatible_with_every_type_at_the_type_check_layer(self) -> None:
        from tinydb.catalog import is_type_compatible, ColumnType

        for column_type in ColumnType:
            with self.subTest(column=column_type.name):
                self.assertTrue(is_type_compatible(None, column_type))


class SchemaQueryTests(unittest.TestCase):
    def test_list_columns_returns_declaration_order(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "t",
            [
                _column("c", ColumnType.INT),
                _column("a", ColumnType.INT),
                _column("b", ColumnType.INT),
            ],
        )

        names = [c.name for c in catalog.get_columns("t")]
        self.assertEqual(names, ["c", "a", "b"])

    def test_constraint_sets_match_declarations(self) -> None:
        from tinydb.catalog import ColumnConstraint, ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "t",
            [
                _column("id", ColumnType.INT, ColumnConstraint.PRIMARY_KEY),
                _column("name", ColumnType.TEXT, ColumnConstraint.NOT_NULL),
                _column("email", ColumnType.TEXT, ColumnConstraint.UNIQUE),
            ],
        )

        self.assertEqual(
            catalog.get_primary_key_columns("t"),
            ("id",),
        )
        self.assertEqual(
            set(catalog.get_not_null_columns("t")),
            {"id", "name"},
        )
        self.assertEqual(
            set(catalog.get_unique_columns("t")),
            {"id", "email"},
        )

    def test_querying_does_not_modify_catalog_state(self) -> None:
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table(
            "t",
            [
                _column("a", ColumnType.INT),
                _column("b", ColumnType.TEXT),
            ],
        )
        before = catalog.list_tables()

        # Issue a series of read-only queries.
        _ = catalog.list_tables()
        _ = catalog.get_table("t")
        _ = catalog.get_columns("t")
        _ = catalog.get_primary_key_columns("t")
        _ = catalog.get_not_null_columns("t")
        _ = catalog.get_unique_columns("t")
        _ = catalog.has_table("t")
        _ = catalog.get_column("t", "a")

        self.assertEqual(before, catalog.list_tables())


class NonPrimitiveInputRejectionTests(unittest.TestCase):
    def test_create_table_rejects_non_string_table_name(self) -> None:
        from tinydb.catalog import Catalog, ColumnType

        catalog = Catalog()
        with self.assertRaises(TypeError):
            catalog.create_table(123, [_column("id", ColumnType.INT)])  # type: ignore[arg-type]

    def test_create_table_rejects_non_column_definitions(self) -> None:
        from tinydb.catalog import Catalog

        catalog = Catalog()
        with self.assertRaises(TypeError):
            catalog.create_table("t", [{"name": "id", "type": "INT"}])  # type: ignore[arg-type]

    def test_create_table_rejects_non_enum_column_type(self) -> None:
        from tinydb.catalog import Catalog

        catalog = Catalog()
        with self.assertRaises(TypeError):
            catalog.create_table("t", [_column("id", "INT")])  # type: ignore[arg-type]

    def test_create_table_rejects_non_tuple_constraints(self) -> None:
        from tinydb.catalog import Catalog, ColumnConstraint, ColumnType

        catalog = Catalog()
        with self.assertRaises(TypeError):
            catalog.create_table(
                "t",
                [
                    type(
                        "BadColumn",
                        (),
                        {
                            "name": "id",
                            "type": ColumnType.INT,
                            "constraints": [ColumnConstraint.NOT_NULL],
                        },
                    )()
                ],
            )


class InMemoryOnlyTests(unittest.TestCase):
    def test_catalog_construction_creates_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            before = set(os.listdir(directory))
            code = (
                "import os; "
                "from tinydb.catalog import Catalog; "
                "Catalog(); "
                "assert set(os.listdir('.')) == set(os.listdir(os.getcwd()))"
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = str(PROJECT_ROOT)
            completed = subprocess.run(
                [sys.executable, "-c", code],
                cwd=directory,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(set(os.listdir(directory)), before)

    def test_full_catalog_lifecycle_creates_no_files(self) -> None:
        from tinydb.catalog import (
            Catalog,
            ColumnConstraint,
            ColumnType,
        )

        with tempfile.TemporaryDirectory() as directory:
            before = set(os.listdir(directory))
            catalog = Catalog()
            catalog.create_table(
                "t",
                [
                    _column(
                        "id",
                        ColumnType.INT,
                        ColumnConstraint.PRIMARY_KEY,
                    ),
                    _column("name", ColumnType.TEXT),
                ],
            )
            catalog.validate_insert(
                catalog.get_table("t"),
                None,
                [1, "Ada"],
            )
            catalog.validate_update(
                catalog.get_table("t"),
                [("name", "Updated")],
            )
            _ = catalog.list_tables()
            _ = catalog.get_columns("t")
            catalog.drop_table("t")
            self.assertEqual(set(os.listdir(directory)), before)


class DatabaseExecuteIsolationTests(unittest.TestCase):
    def test_database_execute_on_unopened_instance_rejects_with_storage_error(
        self,
    ) -> None:
        from tinydb import Database, StorageError
        from tinydb.catalog import ColumnType

        catalog = _build_catalog()
        catalog.create_table("t", [_column("id", ColumnType.INT)])

        with self.assertRaises(StorageError) as raised:
            Database().execute("SELECT * FROM t")
        self.assertIn("not opened", str(raised.exception).lower())


if __name__ == "__main__":
    unittest.main()
