"""catalog: schema and metadata models boundary.

The catalog boundary owns the in-memory representation of table, column,
type, and constraint metadata. It performs name resolution, table creation
and drop, and value-type validation for ``INSERT`` and ``UPDATE``. It does
not parse SQL, does not read from or write to storage or index, does not
start or coordinate transactions, and does not invoke the executor or the
CLI. No symbol defined here is part of the ``tinydb`` package-root public
API; callers reach the catalog exclusively through this internal module.
"""

from __future__ import annotations

import dataclasses
from enum import Enum
from typing import Any, Iterable, Tuple


class ColumnType(Enum):
    """Supported column value types."""

    INT = "INT"
    FLOAT = "FLOAT"
    TEXT = "TEXT"
    BOOL = "BOOL"


class ColumnConstraint(Enum):
    """Supported column constraints."""

    PRIMARY_KEY = "PRIMARY_KEY"
    NOT_NULL = "NOT_NULL"
    UNIQUE = "UNIQUE"


_COLUMN_TYPE_NAMES = frozenset(member.name for member in ColumnType)
_COLUMN_CONSTRAINT_NAMES = frozenset(member.name for member in ColumnConstraint)


# ---------------------------------------------------------------------------
# Internal error hierarchy
# ---------------------------------------------------------------------------


class CatalogError(Exception):
    """Base class for catalog-internal failures.

    Catalog exceptions are not part of the public ``tinydb`` error tree. They
    are translated into public categories by the ``Database`` composition
    root in a later change.
    """


class DuplicateTableError(CatalogError):
    """A table with the requested name already exists."""


class UnknownTableError(CatalogError):
    """The requested table name is not registered in the catalog."""


class UnknownColumnError(CatalogError):
    """The requested column is not part of the resolved table."""


class InvalidColumnDefinitionError(CatalogError):
    """A column or table definition violates a structural rule."""


class ConstraintConflictError(CatalogError):
    """The requested definition produces an unresolvable constraint set."""


class TypeMismatchError(CatalogError):
    """A supplied value's Python type is not compatible with its column."""


class MissingColumnValueError(CatalogError):
    """A required value is absent or column-count mismatches the row."""


class UnknownIndexError(CatalogError):
    """The requested index name is not in the catalog index registry."""


# ---------------------------------------------------------------------------
# Immutable value objects
# ---------------------------------------------------------------------------


def _dedupe_preserving_order(items: Iterable[Any]) -> Tuple[Any, ...]:
    seen: set = set()
    ordered: list = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        ordered.append(item)
    return tuple(ordered)


@dataclasses.dataclass(frozen=True)
class ColumnDefinition:
    """Immutable column descriptor."""

    name: str
    type: ColumnType
    constraints: Tuple[ColumnConstraint, ...] = ()

    def __post_init__(self) -> None:
        normalized = _dedupe_preserving_order(self.constraints)
        object.__setattr__(self, "constraints", normalized)


@dataclasses.dataclass(frozen=True)
class TableSchema:
    """Immutable description of a registered table."""

    name: str
    columns: Tuple[ColumnDefinition, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.columns, tuple):
            object.__setattr__(self, "columns", tuple(self.columns))

    @property
    def primary_key_columns(self) -> Tuple[str, ...]:
        return tuple(
            column.name
            for column in self.columns
            if ColumnConstraint.PRIMARY_KEY in column.constraints
        )

    @property
    def not_null_columns(self) -> Tuple[str, ...]:
        return tuple(
            column.name
            for column in self.columns
            if ColumnConstraint.NOT_NULL in column.constraints
            or ColumnConstraint.PRIMARY_KEY in column.constraints
        )

    @property
    def unique_columns(self) -> Tuple[str, ...]:
        return tuple(
            column.name
            for column in self.columns
            if ColumnConstraint.UNIQUE in column.constraints
            or ColumnConstraint.PRIMARY_KEY in column.constraints
        )


# ---------------------------------------------------------------------------
# Index metadata (catalog-side mirror of the persisted index registry)
# ---------------------------------------------------------------------------


# Stable mapping from the storage layer's column-type tokens to the
# catalog's ColumnType enum. Must match the inverse table in
# ``tinydb.storage._encode_schema_specs``.
_COLUMN_TYPE_TOKEN_TO_ENUM = {
    0: ColumnType.INT,
    1: ColumnType.FLOAT,
    2: ColumnType.BOOL,
    3: ColumnType.TEXT,
}
_COLUMN_TYPE_ENUM_TO_TOKEN = {
    ColumnType.INT: 0,
    ColumnType.FLOAT: 1,
    ColumnType.BOOL: 2,
    ColumnType.TEXT: 3,
}


@dataclasses.dataclass(frozen=True)
class IndexDefinition:
    """Immutable description of a registered single-column index.

    ``root_page_id`` is the page identifier of the index's
    ``INDEX_METADATA_PAGE`` (zero until ``Index.build`` has written it).
    """

    name: str
    table_name: str
    column_name: str
    column_type: ColumnType
    root_page_id: int = 0


class IndexRegistry:
    """In-memory registry of single-column B-tree indexes.

    Maintains the catalog-side mirror of the persisted index-registry
    section in the storage snapshot. The registry delegates persistence
    to a runtime-supplied storage object (duck-typed; the catalog
    module never imports ``tinydb.storage``).
    """

    def __init__(self, *, catalog: "Catalog", storage: Any) -> None:
        self._catalog = catalog
        self._storage = storage
        self._definitions: dict = {}
        self._by_table: dict = {}
        # Reload any persisted entries.
        for entry in storage.list_indexes():
            column_type = _COLUMN_TYPE_TOKEN_TO_ENUM.get(
                entry.column_type_token
            )
            if column_type is None:
                continue  # skip unknown tokens (forward compatibility)
            definition = IndexDefinition(
                name=entry.name,
                table_name=entry.table_name,
                column_name=entry.column_name,
                column_type=column_type,
                root_page_id=entry.root_index_metadata_page_id,
            )
            self._definitions[definition.name] = definition
            self._by_table.setdefault(
                definition.table_name, []
            ).append(definition.name)

    # -- read-only helpers ------------------------------------------------

    def has_index(self, name: str) -> bool:
        return name in self._definitions

    def get_index(self, name: str) -> IndexDefinition:
        if name not in self._definitions:
            raise UnknownIndexError(f"unknown index {name!r}")
        return self._definitions[name]

    def list_indexes(
        self, table_name: str = "",
    ) -> Tuple[IndexDefinition, ...]:
        if table_name == "":
            return tuple(self._definitions.values())
        names = self._by_table.get(table_name, ())
        return tuple(self._definitions[name] for name in names)

    def find_index_for_column(
        self, table_name: str, column_name: str,
    ) -> IndexDefinition:
        for definition in self.list_indexes(table_name=table_name):
            if definition.column_name == column_name:
                return definition
        raise UnknownIndexError(
            f"no index for column {column_name!r} in table {table_name!r}"
        )

    # -- state-mutating operations ----------------------------------------

    def register_index(
        self,
        name: str,
        table_name: str,
        column_name: str,
        column_type: ColumnType,
        root_page_id: int = 0,
    ) -> IndexDefinition:
        if not isinstance(name, str) or name == "":
            raise InvalidColumnDefinitionError(
                "index name must be a non-empty string"
            )
        if not isinstance(table_name, str) or table_name == "":
            raise InvalidColumnDefinitionError(
                "table_name must be a non-empty string"
            )
        if not isinstance(column_name, str) or column_name == "":
            raise InvalidColumnDefinitionError(
                "column_name must be a non-empty string"
            )
        if name in self._definitions:
            raise UnknownIndexError(
                f"register_index: index {name!r} already exists"
            )
        if not isinstance(column_type, ColumnType):
            raise InvalidColumnDefinitionError(
                f"column_type must be a ColumnType, got {type(column_type).__name__}"
            )
        if column_type not in (
            ColumnType.INT,
            ColumnType.FLOAT,
            ColumnType.TEXT,
            ColumnType.BOOL,
        ):
            raise InvalidColumnDefinitionError(
                f"column type {column_type.name!r} is not indexable"
            )
        # Validate against the live catalog.
        try:
            table = self._catalog.get_table(table_name)
        except UnknownTableError:
            raise UnknownTableError(
                f"register_index: table {table_name!r} is not registered"
            )
        try:
            column = self._catalog.get_column(table_name, column_name)
        except UnknownColumnError:
            raise UnknownColumnError(
                f"register_index: column {column_name!r} is not in table "
                f"{table_name!r}"
            )
        if column.type is not column_type:
            raise InvalidColumnDefinitionError(
                f"register_index: column {column_name!r} has type "
                f"{column.type.name!r}, not {column_type.name!r}"
            )
        _ = table  # silence unused warning
        definition = IndexDefinition(
            name=name,
            table_name=table_name,
            column_name=column_name,
            column_type=column_type,
            root_page_id=root_page_id,
        )
        self._definitions[name] = definition
        self._by_table.setdefault(table_name, []).append(name)
        # Persist to storage. The storage layer already validates that
        # the table exists and that the name is unique; if either
        # precondition fails, undo the in-memory addition.
        type_token = _COLUMN_TYPE_ENUM_TO_TOKEN[column_type]
        try:
            self._storage.register_index(
                name=name,
                table_name=table_name,
                column_name=column_name,
                column_type_token=type_token,
                root_index_metadata_page_id=root_page_id,
            )
        except Exception:
            self._definitions.pop(name, None)
            by_table = self._by_table.get(table_name, [])
            if name in by_table:
                by_table.remove(name)
            raise
        return definition

    def drop_index(self, name: str) -> None:
        if name not in self._definitions:
            raise UnknownIndexError(f"unknown index {name!r}")
        definition = self._definitions[name]
        try:
            self._storage.drop_index(name)
        finally:
            self._definitions.pop(name, None)
            by_table = self._by_table.get(definition.table_name, [])
            if name in by_table:
                by_table.remove(name)


# ---------------------------------------------------------------------------
# Type compatibility
# ---------------------------------------------------------------------------


def is_type_compatible(value: Any, column_type: ColumnType) -> bool:
    """Return ``True`` only for the strict Python→column-type matches.

    ``None`` is compatible with every column type at this layer; ``NOT NULL``
    enforcement is performed separately by the validation entry points.
    """
    if value is None:
        return True
    actual = type(value)
    # Use exact-type identity. ``isinstance(True, int)`` is True in Python;
    # we want strict, non-coercing matches.
    if actual is bool:
        return column_type is ColumnType.BOOL
    if actual is int:
        return column_type is ColumnType.INT
    if actual is float:
        return column_type is ColumnType.FLOAT
    if actual is str:
        return column_type is ColumnType.TEXT
    return False


def _column_disallows_null(column: ColumnDefinition) -> bool:
    return (
        ColumnConstraint.NOT_NULL in column.constraints
        or ColumnConstraint.PRIMARY_KEY in column.constraints
    )


# ---------------------------------------------------------------------------
# Catalog state container
# ---------------------------------------------------------------------------


def _validate_column_for_create(column: Any) -> None:
    if not isinstance(column, ColumnDefinition):
        raise TypeError(
            "table columns must be ColumnDefinition instances, "
            f"got {type(column).__name__}"
        )
    if not isinstance(column.type, ColumnType):
        if isinstance(column.type, str) and column.type in _COLUMN_TYPE_NAMES:
            raise TypeError(
                f"column type for {column.name!r} must be a ColumnType "
                f"instance, got str {column.type!r}"
            )
        raise InvalidColumnDefinitionError(
            f"column type for {column.name!r} is not supported: "
            f"{column.type!r}"
        )
    for constraint in column.constraints:
        if isinstance(constraint, ColumnConstraint):
            continue
        if (
            isinstance(constraint, str)
            and constraint in _COLUMN_CONSTRAINT_NAMES
        ):
            raise TypeError(
                f"constraint for {column.name!r} must be a "
                f"ColumnConstraint instance, got str {constraint!r}"
            )
        raise InvalidColumnDefinitionError(
            f"constraint for {column.name!r} is not supported: "
            f"{constraint!r}"
        )


class Catalog:
    """In-memory container of registered table schemas."""

    def __init__(self) -> None:
        self._tables: dict = {}
        self._order: list = []

    # -- read-only query helpers ------------------------------------------

    def list_tables(self) -> Tuple[str, ...]:
        return tuple(self._order)

    def has_table(self, name: str) -> bool:
        return name in self._tables

    def get_table(self, name: str) -> TableSchema:
        if name not in self._tables:
            raise UnknownTableError(f"unknown table {name!r}")
        return self._tables[name]

    def get_column(self, table_name: str, column_name: str) -> ColumnDefinition:
        schema = self.get_table(table_name)
        for column in schema.columns:
            if column.name == column_name:
                return column
        raise UnknownColumnError(
            f"unknown column {column_name!r} in table {table_name!r}"
        )

    def get_columns(self, table_name: str) -> Tuple[ColumnDefinition, ...]:
        return self.get_table(table_name).columns

    def get_primary_key_columns(self, table_name: str) -> Tuple[str, ...]:
        return self.get_table(table_name).primary_key_columns

    def get_not_null_columns(self, table_name: str) -> Tuple[str, ...]:
        return self.get_table(table_name).not_null_columns

    def get_unique_columns(self, table_name: str) -> Tuple[str, ...]:
        return self.get_table(table_name).unique_columns

    # -- state-mutating operations -----------------------------------------

    def create_table(
        self,
        name: str,
        columns: Iterable[ColumnDefinition],
    ) -> TableSchema:
        if not isinstance(name, str):
            raise TypeError(
                f"table name must be str, got {type(name).__name__}"
            )
        if not isinstance(columns, (list, tuple)):
            raise TypeError(
                "columns must be a list or tuple of ColumnDefinition, "
                f"got {type(columns).__name__}"
            )

        for column in columns:
            _validate_column_for_create(column)

        if name == "":
            raise InvalidColumnDefinitionError("table name must be non-empty")
        if len(columns) == 0:
            raise InvalidColumnDefinitionError(
                "table must declare at least one column"
            )

        seen_names: set = set()
        for column in columns:
            if column.name == "":
                raise InvalidColumnDefinitionError(
                    "column name must be non-empty"
                )
            if column.name in seen_names:
                raise InvalidColumnDefinitionError(
                    f"duplicate column name {column.name!r} in table {name!r}"
                )
            seen_names.add(column.name)

        primary_key_count = sum(
            1
            for column in columns
            if ColumnConstraint.PRIMARY_KEY in column.constraints
        )
        if primary_key_count > 1:
            raise ConstraintConflictError(
                f"table {name!r} declares more than one PRIMARY KEY column"
            )

        if name in self._tables:
            raise DuplicateTableError(f"table {name!r} already exists")

        schema = TableSchema(name=name, columns=tuple(columns))
        self._tables[name] = schema
        self._order.append(name)
        return schema

    def drop_table(self, name: str) -> None:
        if not isinstance(name, str):
            raise TypeError(
                f"table name must be str, got {type(name).__name__}"
            )
        if name not in self._tables:
            raise UnknownTableError(f"unknown table {name!r}")
        del self._tables[name]
        self._order.remove(name)

    # -- value validation entry points ------------------------------------

    def validate_insert(
        self,
        table: TableSchema,
        column_names: Any,
        values: Iterable[Any],
    ) -> None:
        if not isinstance(table, TableSchema):
            raise TypeError(
                "validate_insert requires a TableSchema, "
                f"got {type(table).__name__}"
            )
        values_tuple = tuple(values)

        if column_names is None:
            target_columns = tuple(table.columns)
            if len(values_tuple) != len(target_columns):
                raise MissingColumnValueError(
                    f"row provides {len(values_tuple)} values, but table "
                    f"{table.name!r} declares {len(target_columns)} columns"
                )
        else:
            if not isinstance(column_names, (list, tuple)):
                raise TypeError(
                    "column_names must be a sequence of str or None, "
                    f"got {type(column_names).__name__}"
                )
            target_columns = []
            lookup = {column.name: column for column in table.columns}
            for col_name in column_names:
                if not isinstance(col_name, str):
                    raise TypeError(
                        "column name must be str, "
                        f"got {type(col_name).__name__}"
                    )
                if col_name not in lookup:
                    raise UnknownColumnError(
                        f"unknown column {col_name!r} in table "
                        f"{table.name!r}"
                    )
                target_columns.append(lookup[col_name])
            if len(values_tuple) != len(target_columns):
                raise MissingColumnValueError(
                    f"column list names {len(target_columns)} columns, "
                    f"row provides {len(values_tuple)} values for table "
                    f"{table.name!r}"
                )

        for column, value in zip(target_columns, values_tuple):
            if value is None and _column_disallows_null(column):
                raise MissingColumnValueError(
                    f"None is not allowed for NOT NULL column "
                    f"{column.name!r} in table {table.name!r}"
                )
            if not is_type_compatible(value, column.type):
                actual_label = (
                    "None" if value is None else type(value).__name__
                )
                raise TypeMismatchError(
                    f"value of type {actual_label} is not compatible with "
                    f"column {column.name!r} ({column.type.name}) in table "
                    f"{table.name!r}"
                )

    def validate_update(
        self,
        table: TableSchema,
        assignments: Iterable[Tuple[str, Any]],
    ) -> None:
        if not isinstance(table, TableSchema):
            raise TypeError(
                "validate_update requires a TableSchema, "
                f"got {type(table).__name__}"
            )
        lookup = {column.name: column for column in table.columns}
        for entry in assignments:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise TypeError(
                    "each assignment must be a (column_name, value) tuple, "
                    f"got {type(entry).__name__}"
                )
            col_name, value = entry
            if not isinstance(col_name, str):
                raise TypeError(
                    f"column name must be str, got {type(col_name).__name__}"
                )
            if col_name not in lookup:
                raise UnknownColumnError(
                    f"unknown column {col_name!r} in table {table.name!r}"
                )
            column = lookup[col_name]
            if value is None and _column_disallows_null(column):
                raise MissingColumnValueError(
                    f"None is not allowed for NOT NULL column "
                    f"{column.name!r} in table {table.name!r}"
                )
            if not is_type_compatible(value, column.type):
                actual_label = (
                    "None" if value is None else type(value).__name__
                )
                raise TypeMismatchError(
                    f"value of type {actual_label} is not compatible with "
                    f"column {column.name!r} ({column.type.name}) in table "
                    f"{table.name!r}"
                )
