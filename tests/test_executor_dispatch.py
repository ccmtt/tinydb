"""Tests for the executor dispatcher and UnsupportedStatementError.

Covers task 9.3 of the wp03 change.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tinydb.catalog import Catalog
from tinydb.errors import TinyDBError
from tinydb.executor import (
    UnsupportedStatementError,
    execute,
)
from tinydb.parser import (
    AllColumns,
    DeleteStatement,
    Identifier,
    Literal,
    SelectStatement,
    SourcePosition,
    SourceSpan,
    UpdateStatement,
    Assignment,
)
from tinydb.storage import Storage


def _span() -> SourceSpan:
    return SourceSpan.point(SourcePosition(offset=0, line=1, column=1))


def _identifier(name: str) -> Identifier:
    return Identifier(span=_span(), name=name)


def _literal(value):
    return Literal(span=_span(), value=value)


class _DatabaseFacade:
    """Minimal stand-in for ``tinydb.database.Database`` for dispatch tests."""

    def __init__(self, storage: Storage) -> None:
        self._catalog = Catalog()
        self._storage = storage


class UnsupportedStatementErrorHierarchyTests(unittest.TestCase):
    def test_unsupported_statement_error_inherits_from_exception_only(self) -> None:
        self.assertTrue(issubclass(UnsupportedStatementError, Exception))
        self.assertFalse(issubclass(UnsupportedStatementError, TinyDBError))

    def test_unsupported_statement_error_is_not_exported_from_package_root(
        self,
    ) -> None:
        import tinydb

        self.assertNotIn("UnsupportedStatementError", tinydb.__all__)
        self.assertFalse(
            hasattr(tinydb, "UnsupportedStatementError"),
            "tinydb.UnsupportedStatementError must not be reachable from the package root",
        )


class DispatchRejectionTests(unittest.TestCase):
    """The dispatcher rejects every unsupported statement category."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _DatabaseFacade(self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def test_unknown_statement_type_rejected(self) -> None:
        # A bare Statement instance is not a recognized subtype.
        from tinydb.parser import Statement as ParserStatement
        statement = ParserStatement(span=_span())
        with self.assertRaises(UnsupportedStatementError):
            execute(self.database, statement)


class DispatcherRoutesSupportedStatements(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.database = _DatabaseFacade(self.storage)

    def tearDown(self) -> None:
        self.storage.close()

    def test_dispatch_returns_query_result_for_supported(self) -> None:
        from tinydb.parser import (
            ColumnDefinition as ParserColumnDefinition,
            CreateTableStatement,
            TokenKind,
        )

        statement = CreateTableStatement(
            span=_span(),
            table=_identifier("t"),
            columns=(
                ParserColumnDefinition(
                    span=_span(),
                    name=_identifier("id"),
                    type_name=TokenKind.INT,
                    constraints=(),
                ),
            ),
        )
        result = execute(self.database, statement)
        self.assertEqual(result.affected_rows, 0)
        self.assertEqual(result.columns, ())
        self.assertEqual(result.rows, ())


if __name__ == "__main__":
    unittest.main()