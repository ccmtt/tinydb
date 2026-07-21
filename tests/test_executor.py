"""Tests for the executor boundary.

Covers task 8.7 of the wp03 change.

Each supported statement handler is exercised for its success path and
every documented failure mode (unknown table, unknown column, type
mismatch, NOT NULL violation, column count mismatch, duplicate table
name, invalid column definition). Unsupported statements are exercised
through the dispatcher (see ``test_executor_dispatch.py``).
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb.catalog import (
    Catalog,
    ColumnConstraint,
    ColumnDefinition,
    ColumnType,
    DuplicateTableError,
    InvalidColumnDefinitionError,
    MissingColumnValueError,
    TypeMismatchError,
    UnknownColumnError,
    UnknownTableError,
)
from tinydb.executor import (
    UnsupportedStatementError,
    execute,
    execute_create_table,
    execute_delete,
    execute_drop_table,
    execute_insert,
    execute_update,
)
from tinydb.errors import InputError
from tinydb.parser import (
    Assignment,
    BinaryExpression,
    ColumnDefinition as ParserColumnDefinition,
    CreateTableStatement,
    DeleteStatement,
    DropTableStatement,
    Identifier,
    InsertStatement,
    Literal,
    SourcePosition,
    SourceSpan,
    TokenKind,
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


def _column_def(
    name: str,
    type_name: TokenKind,
    constraints: tuple = (),
) -> ParserColumnDefinition:
    return ParserColumnDefinition(
        span=_span(),
        name=_identifier(name),
        type_name=type_name,
        constraints=constraints,
    )


class _DatabaseFacade:
    """Minimal stand-in for ``tinydb.database.Database``.

    The executor only reads ``_catalog``, ``_storage``, and
    ``_txn_manager`` from the database object; this fixture exposes
    all three without going through ``tinydb.database`` (which the
    executor must not import).
    """

    def __init__(self) -> None:
        self._catalog = Catalog()
        self._storage: Storage = Storage.__new__(Storage)
        # Storage.__init__ uses private attributes; initialize them.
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
        # Set by ``_make_facade`` once a real Storage is wired in.
        self._txn_manager = None  # type: ignore[assignment]


def _make_facade(storage):
    """Build a facade wired to a real Storage and a real TransactionManager.

    The executor reads ``_catalog``, ``_storage``, and ``_txn_manager``
    from the database object; this helper wires all three without
    going through ``tinydb.database`` (which the executor must not
    import).
    """
    from tinydb.catalog import IndexRegistry
    from tinydb.transaction import TransactionManager

    database = _DatabaseFacade()
    database._storage = storage
    database._txn_manager = TransactionManager(
        storage=storage,
        catalog=database._catalog,
        index_registry=IndexRegistry(
            catalog=database._catalog, storage=storage,
        ),
    )
    return database


class CreateTableHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def _statement(
        self, name: str, columns: tuple
    ) -> CreateTableStatement:
        return CreateTableStatement(
            span=_span(),
            table=_identifier(name),
            columns=columns,
        )

    def test_create_table_returns_empty_query_result(self) -> None:
        columns = (
            _column_def(
                "id",
                TokenKind.INT,
                ((TokenKind.PRIMARY, TokenKind.KEY),),
            ),
            _column_def(
                "name",
                TokenKind.TEXT,
                ((TokenKind.NOT, TokenKind.NULL),),
            ),
        )
        statement = self._statement("users", columns)
        result = execute_create_table(self.database, statement)
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())
        self.assertEqual(result.affected_rows, 0)
        self.assertTrue(self.database._catalog.has_table("users"))
        self.assertTrue(self.storage.has_table("users"))

    def test_create_table_duplicate_name_propagates_catalog_error(self) -> None:
        columns = (_column_def("id", TokenKind.INT),)
        execute_create_table(
            self.database, self._statement("users", columns),
        )
        with self.assertRaises(DuplicateTableError):
            execute_create_table(
                self.database, self._statement("users", columns),
            )

    def test_create_table_invalid_column_type_rejected(self) -> None:
        columns = (
            _column_def("id", TokenKind.STAR),  # unsupported type
        )
        with self.assertRaises(InvalidColumnDefinitionError):
            execute_create_table(
                self.database, self._statement("users", columns),
            )

    def test_create_table_duplicate_column_name_rejected(self) -> None:
        columns = (
            _column_def("id", TokenKind.INT),
            _column_def("id", TokenKind.TEXT),
        )
        with self.assertRaises(InvalidColumnDefinitionError):
            execute_create_table(
                self.database, self._statement("users", columns),
            )

    def test_create_table_empty_column_list_rejected(self) -> None:
        with self.assertRaises(InvalidColumnDefinitionError):
            execute_create_table(
                self.database, self._statement("users", ()),
            )


class DropTableHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def test_drop_table_returns_empty_query_result(self) -> None:
        execute_create_table(
            self.database,
            CreateTableStatement(
                span=_span(),
                table=_identifier("users"),
                columns=(_column_def("id", TokenKind.INT),),
            ),
        )
        result = execute_drop_table(
            self.database,
            DropTableStatement(span=_span(), table=_identifier("users")),
        )
        self.assertIsInstance(result, QueryResult)
        self.assertEqual(result.affected_rows, 0)
        self.assertFalse(self.database._catalog.has_table("users"))
        self.assertFalse(self.storage.has_table("users"))

    def test_drop_unknown_table_propagates_catalog_error(self) -> None:
        with self.assertRaises(UnknownTableError):
            execute_drop_table(
                self.database,
                DropTableStatement(span=_span(), table=_identifier("ghost")),
            )


class InsertHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)
        # Pre-create a table for insertion tests.
        execute_create_table(
            self.database,
            CreateTableStatement(
                span=_span(),
                table=_identifier("users"),
                columns=(
                    _column_def(
                        "id",
                        TokenKind.INT,
                        ((TokenKind.PRIMARY, TokenKind.KEY),),
                    ),
                    _column_def(
                        "name",
                        TokenKind.TEXT,
                        ((TokenKind.NOT, TokenKind.NULL),),
                    ),
                ),
            ),
        )

    def tearDown(self) -> None:
        self.storage.close()

    def _insert(
        self, columns: tuple, values: tuple
    ) -> QueryResult:
        statement = InsertStatement(
            span=_span(),
            table=_identifier("users"),
            columns=columns,
            values=values,
        )
        return execute_insert(self.database, statement)

    def test_insert_with_explicit_columns_returns_affected_rows_one(self) -> None:
        result = self._insert(
            (_identifier("id"), _identifier("name")),
            (_literal(1), _literal("alice")),
        )
        self.assertEqual(result.affected_rows, 1)

    def test_insert_without_column_list_uses_table_order(self) -> None:
        result = self._insert(None, (_literal(7), _literal("bob")))
        self.assertEqual(result.affected_rows, 1)
        self.assertEqual(self.storage.get_table_row_count("users"), 1)

    def test_insert_unknown_table_propagates_catalog_error(self) -> None:
        statement = InsertStatement(
            span=_span(),
            table=_identifier("ghost"),
            columns=None,
            values=(_literal(1), _literal("x")),
        )
        with self.assertRaises(UnknownTableError):
            execute_insert(self.database, statement)

    def test_insert_type_mismatch_propagates_catalog_error(self) -> None:
        # ``id`` is INT; passing a string is a type mismatch.
        with self.assertRaises(TypeMismatchError):
            self._insert(
                (_identifier("id"), _identifier("name")),
                (_literal("not-an-int"), _literal("alice")),
            )

    def test_insert_not_null_violation_propagates_catalog_error(self) -> None:
        # ``name`` is NOT NULL; passing None is a violation.
        with self.assertRaises(MissingColumnValueError):
            self._insert(
                (_identifier("id"), _identifier("name")),
                (_literal(1), _literal(None)),
            )

    def test_insert_column_count_mismatch_propagates_catalog_error(self) -> None:
        with self.assertRaises(MissingColumnValueError):
            self._insert(
                (_identifier("id"),),
                (_literal(1), _literal("alice")),
            )

    def test_insert_unknown_column_propagates_catalog_error(self) -> None:
        with self.assertRaises(UnknownColumnError):
            self._insert(
                (_identifier("id"), _identifier("nope")),
                (_literal(1), _literal("alice")),
            )

    def test_insert_identifier_value_rejected(self) -> None:
        # INSERT/UPDATE values must be literals; an identifier is rejected.
        with self.assertRaises(InputError):
            self._insert(
                (_identifier("id"),),
                (_identifier("name"),),
            )


class UpdateHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)
        execute_create_table(
            self.database,
            CreateTableStatement(
                span=_span(),
                table=_identifier("users"),
                columns=(
                    _column_def("id", TokenKind.INT),
                    _column_def(
                        "name",
                        TokenKind.TEXT,
                        ((TokenKind.NOT, TokenKind.NULL),),
                    ),
                ),
            ),
        )
        # Pre-populate three rows.
        execute_insert(
            self.database,
            InsertStatement(
                span=_span(),
                table=_identifier("users"),
                columns=None,
                values=(_literal(1), _literal("a")),
            ),
        )
        execute_insert(
            self.database,
            InsertStatement(
                span=_span(),
                table=_identifier("users"),
                columns=None,
                values=(_literal(2), _literal("b")),
            ),
        )
        execute_insert(
            self.database,
            InsertStatement(
                span=_span(),
                table=_identifier("users"),
                columns=None,
                values=(_literal(3), _literal("c")),
            ),
        )

    def tearDown(self) -> None:
        self.storage.close()

    def _update(self, assignments: tuple) -> QueryResult:
        statement = UpdateStatement(
            span=_span(),
            table=_identifier("users"),
            assignments=assignments,
            where=None,
        )
        return execute_update(self.database, statement)

    def test_update_without_where_rewrites_every_row(self) -> None:
        result = self._update(
            (Assignment(
                span=_span(),
                column=_identifier("name"),
                value=_literal("z"),
            ),),
        )
        self.assertEqual(result.affected_rows, 3)
        # All rows now have name == "z".
        for rowid, row_bytes in self.storage.iter_rows("users"):
            from tinydb.storage import deserialize_row
            _rid, values = deserialize_row(
                (("id", "INT"), ("name", "TEXT")),
                row_bytes,
            )
            self.assertEqual(values[1], "z")

    def test_update_type_mismatch_propagates_catalog_error(self) -> None:
        with self.assertRaises(TypeMismatchError):
            self._update(
                (Assignment(
                    span=_span(),
                    column=_identifier("id"),
                    value=_literal("not-an-int"),
                ),),
            )

    def test_update_not_null_violation_propagates_catalog_error(self) -> None:
        with self.assertRaises(MissingColumnValueError):
            self._update(
                (Assignment(
                    span=_span(),
                    column=_identifier("name"),
                    value=_literal(None),
                ),),
            )

    def test_update_unknown_column_propagates_catalog_error(self) -> None:
        with self.assertRaises(UnknownColumnError):
            self._update(
                (Assignment(
                    span=_span(),
                    column=_identifier("nope"),
                    value=_literal(1),
                ),),
            )

    def test_update_unknown_table_propagates_catalog_error(self) -> None:
        statement = UpdateStatement(
            span=_span(),
            table=_identifier("ghost"),
            assignments=(Assignment(
                span=_span(),
                column=_identifier("id"),
                value=_literal(0),
            ),),
            where=None,
        )
        with self.assertRaises(UnknownTableError):
            execute_update(self.database, statement)

    def test_update_with_where_rewrites_only_matching_rows(self) -> None:
        statement = UpdateStatement(
            span=_span(),
            table=_identifier("users"),
            assignments=(Assignment(
                span=_span(),
                column=_identifier("name"),
                value=_literal("z"),
            ),),
            where=BinaryExpression(
                span=_span(),
                left=_identifier("id"),
                operator=TokenKind.EQUAL,
                right=_literal(1),
            ),
        )
        result = execute_update(self.database, statement)
        self.assertEqual(result.affected_rows, 1)
        # Row 1 should now be ("z",) while rows 2,3 remain.
        from tinydb.storage import deserialize_row

        rows_by_id = {}
        for rowid, row_bytes in self.storage.iter_rows("users"):
            _rid, values = deserialize_row(
                (("id", "INT"), ("name", "TEXT")),
                row_bytes,
            )
            rows_by_id[values[0]] = values[1]
        self.assertEqual(rows_by_id[1], "z")
        self.assertEqual(rows_by_id[2], "b")
        self.assertEqual(rows_by_id[3], "c")

    def test_update_with_where_no_match_returns_zero(self) -> None:
        statement = UpdateStatement(
            span=_span(),
            table=_identifier("users"),
            assignments=(Assignment(
                span=_span(),
                column=_identifier("name"),
                value=_literal("z"),
            ),),
            where=BinaryExpression(
                span=_span(),
                left=_identifier("id"),
                operator=TokenKind.EQUAL,
                right=_literal(999),
            ),
        )
        result = execute_update(self.database, statement)
        self.assertEqual(result.affected_rows, 0)


class DeleteHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)
        execute_create_table(
            self.database,
            CreateTableStatement(
                span=_span(),
                table=_identifier("users"),
                columns=(
                    _column_def("id", TokenKind.INT),
                    _column_def("name", TokenKind.TEXT),
                ),
            ),
        )
        for index in range(2):
            execute_insert(
                self.database,
                InsertStatement(
                    span=_span(),
                    table=_identifier("users"),
                    columns=None,
                    values=(_literal(index), _literal(f"row{index}")),
                ),
            )

    def tearDown(self) -> None:
        self.storage.close()

    def test_delete_without_where_removes_every_row(self) -> None:
        statement = DeleteStatement(
            span=_span(),
            table=_identifier("users"),
            where=None,
        )
        result = execute_delete(self.database, statement)
        self.assertEqual(result.affected_rows, 2)
        self.assertEqual(self.storage.get_table_row_count("users"), 0)

    def test_delete_unknown_table_propagates_catalog_error(self) -> None:
        statement = DeleteStatement(
            span=_span(),
            table=_identifier("ghost"),
            where=None,
        )
        with self.assertRaises(UnknownTableError):
            execute_delete(self.database, statement)

    def test_delete_with_where_removes_only_matching_rows(self) -> None:
        statement = DeleteStatement(
            span=_span(),
            table=_identifier("users"),
            where=BinaryExpression(
                span=_span(),
                left=_identifier("id"),
                operator=TokenKind.EQUAL,
                right=_literal(0),
            ),
        )
        result = execute_delete(self.database, statement)
        self.assertEqual(result.affected_rows, 1)
        self.assertEqual(self.storage.get_table_row_count("users"), 1)

    def test_delete_with_where_no_match_returns_zero(self) -> None:
        statement = DeleteStatement(
            span=_span(),
            table=_identifier("users"),
            where=BinaryExpression(
                span=_span(),
                left=_identifier("id"),
                operator=TokenKind.EQUAL,
                right=_literal(999),
            ),
        )
        result = execute_delete(self.database, statement)
        self.assertEqual(result.affected_rows, 0)
        self.assertEqual(self.storage.get_table_row_count("users"), 2)


class DispatcherIntegrationTests(unittest.TestCase):
    """Sanity-check that ``execute`` routes to the right handler."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def test_execute_routes_create_table_to_handler(self) -> None:
        statement = CreateTableStatement(
            span=_span(),
            table=_identifier("t"),
            columns=(_column_def("id", TokenKind.INT),),
        )
        result = execute(self.database, statement)
        self.assertEqual(result.affected_rows, 0)
        self.assertTrue(self.database._catalog.has_table("t"))


class ExecutorInputErrorType(unittest.TestCase):
    """The executor's identifier-as-value rejection must surface as InputError."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _make_facade(self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def test_insert_identifier_value_raises_input_error(self) -> None:
        from tinydb.errors import InputError
        execute_create_table(
            self.database,
            CreateTableStatement(
                span=_span(),
                table=_identifier("t"),
                columns=(_column_def("id", TokenKind.INT),),
            ),
        )
        statement = InsertStatement(
            span=_span(),
            table=_identifier("t"),
            columns=None,
            values=(_identifier("id"),),
        )
        with self.assertRaises(InputError):
            execute_insert(self.database, statement)


class InternalQueryExceptionHierarchyTests(unittest.TestCase):
    def test_new_exceptions_inherit_from_exception_only(self) -> None:
        from tinydb import TinyDBError
        from tinydb.executor import (
            AggregateEmptyGroupError,
            AggregateTypeError,
            WhereEvaluationError,
        )

        for cls in (
            WhereEvaluationError,
            AggregateTypeError,
            AggregateEmptyGroupError,
        ):
            with self.subTest(cls=cls):
                instance = cls("test")
                self.assertIsInstance(instance, Exception)
                self.assertNotIsInstance(instance, TinyDBError)

    def test_new_exceptions_are_not_package_root_exports(self) -> None:
        import tinydb

        for name in (
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
        ):
            with self.subTest(name=name):
                self.assertNotIn(name, tinydb.__all__)
                self.assertFalse(hasattr(tinydb, name))

    def test_new_exceptions_are_importable_from_executor(self) -> None:
        from tinydb.executor import (
            AggregateEmptyGroupError,
            AggregateTypeError,
            WhereEvaluationError,
        )

        self.assertTrue(callable(WhereEvaluationError))
        self.assertTrue(callable(AggregateTypeError))
        self.assertTrue(callable(AggregateEmptyGroupError))


if __name__ == "__main__":
    unittest.main()