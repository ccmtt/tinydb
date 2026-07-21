"""Tests for the executor SELECT pipeline.

Covers Group 6 of the wp04 change.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb.catalog import (
    Catalog,
    UnknownColumnError,
    UnknownTableError,
)
from tinydb.executor import (
    AggregateEmptyGroupError,
    AggregateTypeError,
    WhereEvaluationError,
    execute_select,
)
from tinydb.parser import (
    AllColumns,
    Assignment,
    BinaryExpression,
    CountStar,
    CreateTableStatement,
    DeleteStatement,
    DropTableStatement,
    Identifier,
    InsertStatement,
    Literal,
    OrderByItem,
    ParenthesizedExpression,
    SelectStatement,
    SourcePosition,
    SourceSpan,
    TokenKind,
    UnaryExpression,
    UpdateStatement,
)
from tinydb.result import QueryResult
from tinydb.storage import Storage


def _span() -> SourceSpan:
    return SourceSpan.point(SourcePosition(offset=0, line=1, column=1))


def _identifier(name: str) -> Identifier:
    return Identifier(span=_span(), name=name)


def _literal(value):
    return Literal(span=_span(), value=value)


def _binary(left, op: TokenKind, right) -> BinaryExpression:
    return BinaryExpression(span=_span(), left=left, operator=op, right=right)


class _DatabaseFacade:
    """Minimal stand-in for ``tinydb.database.Database``.

    ``_txn_manager`` is wired by ``_wire_facade`` once the real Storage
    is opened in ``setUp``.
    """

    def __init__(self) -> None:
        self._catalog = Catalog()
        self._storage: Storage = Storage.__new__(Storage)
        self._storage._path = ""
        self._storage._file = None  # type: ignore[assignment]
        self._storage._pool = None  # type: ignore[assignment]
        self._storage._closed = True
        self._storage._catalog = {}
        self._storage._page_count = 0
        self._storage._catalog_root_page_id = 0
        self._storage._free_list_head = 0
        self._storage._next_rowid = 1
        self._storage._pending_writes = {}
        self._storage._active_tx = None
        self._txn_manager = None  # type: ignore[assignment]


def _wire_facade(database, storage):
    """Attach ``storage`` and a real ``TransactionManager`` to ``database``."""
    from tinydb.catalog import IndexRegistry
    from tinydb.transaction import TransactionManager

    database._storage = storage
    database._txn_manager = TransactionManager(
        storage=storage,
        catalog=database._catalog,
        index_registry=IndexRegistry(
            catalog=database._catalog, storage=storage,
        ),
    )
    return database


class SelectExecutorBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _wire_facade(_DatabaseFacade(), self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def _create_table(
        self,
        name: str,
        columns: tuple,
    ) -> None:
        from tinydb.executor import execute_create_table

        execute_create_table(
            self.database,
            CreateTableStatement(span=_span(), table=_identifier(name), columns=columns),
        )

    def _insert(self, table: str, values: tuple) -> None:
        from tinydb.executor import execute_insert

        execute_insert(
            self.database,
            InsertStatement(
                span=_span(),
                table=_identifier(table),
                columns=None,
                values=tuple(_literal(v) for v in values),
            ),
        )

    def _users_table(self) -> None:
        self._create_table(
            "users",
            (
                _identifier("id"),
            ) and (
                _make_column("id", TokenKind.INT, ((TokenKind.PRIMARY, TokenKind.KEY),)),
                _make_column("name", TokenKind.TEXT),
                _make_column("active", TokenKind.BOOL),
            ),
        )


def _make_column(name: str, type_name: TokenKind, constraints=()):
    from tinydb.parser import ColumnDefinition as ParserColumnDefinition

    return ParserColumnDefinition(
        span=_span(),
        name=_identifier(name),
        type_name=type_name,
        constraints=constraints,
    )


class SelectAllColumnsTests(SelectExecutorBase):
    def test_select_star_returns_all_rows(self) -> None:
        self._users_table()
        self._insert("users", (1, "alice", True))
        self._insert("users", (2, "bob", False))

        statement = SelectStatement(
            span=_span(),
            projections=(AllColumns(span=_span()),),
            table=_identifier("users"),
        )
        result = execute_select(self.database, statement)
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ("id", "name", "active"))
        self.assertEqual(
            result.rows, ((1, "alice", True), (2, "bob", False))
        )
        self.assertEqual(result.affected_rows, 0)


class SelectNamedColumnsTests(SelectExecutorBase):
    def test_select_named_columns_projects_in_source_order(self) -> None:
        self._users_table()
        self._insert("users", (1, "alice", True))
        self._insert("users", (2, "bob", False))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("name"), _identifier("id")),
            table=_identifier("users"),
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.columns, ("name", "id"))
        self.assertEqual(result.rows, (("alice", 1), ("bob", 2)))


class SelectWhereTests(SelectExecutorBase):
    def test_select_where_filters_rows(self) -> None:
        self._users_table()
        self._insert("users", (1, "alice", True))
        self._insert("users", (2, "bob", False))
        self._insert("users", (3, "carol", True))

        statement = SelectStatement(
            span=_span(),
            projections=(AllColumns(span=_span()),),
            table=_identifier("users"),
            where=_binary(_identifier("active"), TokenKind.EQUAL, _literal(True)),
        )
        result = execute_select(self.database, statement)
        self.assertEqual(len(result.rows), 2)
        for row in result.rows:
            self.assertEqual(row[2], True)

    def test_select_where_no_match_returns_empty_rows(self) -> None:
        self._users_table()
        self._insert("users", (1, "alice", True))

        statement = SelectStatement(
            span=_span(),
            projections=(AllColumns(span=_span()),),
            table=_identifier("users"),
            where=_binary(_identifier("id"), TokenKind.EQUAL, _literal(999)),
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.rows, ())


class SelectGroupByTests(SelectExecutorBase):
    def _dept_table(self) -> None:
        self._create_table(
            "dept",
            (
                _make_column("id", TokenKind.INT),
                _make_column("dept", TokenKind.TEXT),
                _make_column("amount", TokenKind.FLOAT),
            ),
        )

    def test_select_group_by_count_star(self) -> None:
        self._dept_table()
        self._insert("dept", (1, "x", 1.0))
        self._insert("dept", (2, "x", 2.0))
        self._insert("dept", (3, "y", 3.0))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("dept"), CountStar(span=_span())),
            table=_identifier("dept"),
            group_by=(_identifier("dept"),),
        )
        result = execute_select(self.database, statement)
        self.assertEqual(len(result.rows), 2)


class SelectOrderByTests(SelectExecutorBase):
    def test_select_order_by_asc(self) -> None:
        self._users_table()
        self._insert("users", (3, "c", True))
        self._insert("users", (1, "a", True))
        self._insert("users", (2, "b", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            order_by=(
                OrderByItem(
                    span=_span(),
                    expression=_identifier("id"),
                    direction="ASC",
                ),
            ),
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.rows, ((1,), (2,), (3,)))

    def test_select_order_by_desc(self) -> None:
        self._users_table()
        self._insert("users", (1, "a", True))
        self._insert("users", (2, "b", True))
        self._insert("users", (3, "c", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            order_by=(
                OrderByItem(
                    span=_span(),
                    expression=_identifier("id"),
                    direction="DESC",
                ),
            ),
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.rows, ((3,), (2,), (1,)))


class SelectLimitOffsetTests(SelectExecutorBase):
    def test_select_limit_truncates(self) -> None:
        self._users_table()
        for index in range(5):
            self._insert("users", (index, f"u{index}", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            limit=2,
        )
        result = execute_select(self.database, statement)
        self.assertEqual(len(result.rows), 2)

    def test_select_limit_zero_returns_empty(self) -> None:
        self._users_table()
        self._insert("users", (1, "a", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            limit=0,
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.rows, ())

    def test_select_offset_past_end_returns_empty(self) -> None:
        self._users_table()
        self._insert("users", (1, "a", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            offset=10,
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.rows, ())

    def test_select_limit_offset_combined(self) -> None:
        self._users_table()
        for index in range(5):
            self._insert("users", (index, f"u{index}", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            order_by=(
                OrderByItem(
                    span=_span(),
                    expression=_identifier("id"),
                    direction="ASC",
                ),
            ),
            limit=2,
            offset=1,
        )
        result = execute_select(self.database, statement)
        self.assertEqual(result.rows, ((1,), (2,)))


class SelectErrorTests(SelectExecutorBase):
    def test_select_unknown_table_raises_catalog_error(self) -> None:
        statement = SelectStatement(
            span=_span(),
            projections=(AllColumns(span=_span()),),
            table=_identifier("missing"),
        )
        with self.assertRaises(UnknownTableError):
            execute_select(self.database, statement)

    def test_select_unknown_order_by_column_raises(self) -> None:
        self._users_table()
        self._insert("users", (1, "alice", True))

        statement = SelectStatement(
            span=_span(),
            projections=(_identifier("id"),),
            table=_identifier("users"),
            order_by=(
                OrderByItem(
                    span=_span(),
                    expression=_identifier("ghost"),
                    direction="ASC",
                ),
            ),
        )
        with self.assertRaises(UnknownColumnError):
            execute_select(self.database, statement)


class SelectReadOnlyTests(SelectExecutorBase):
    def test_select_does_not_modify_database_file(self) -> None:
        self._users_table()
        self._insert("users", (1, "alice", True))
        with open(self.path, "rb") as f:
            before = f.read()

        statement = SelectStatement(
            span=_span(),
            projections=(AllColumns(span=_span()),),
            table=_identifier("users"),
            where=_binary(_identifier("id"), TokenKind.EQUAL, _literal(1)),
        )
        execute_select(self.database, statement)

        with open(self.path, "rb") as f:
            after = f.read()
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()