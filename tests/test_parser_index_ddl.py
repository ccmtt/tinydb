from __future__ import annotations

import unittest

import tinydb
from tinydb.parser import (
    CreateIndexStatement,
    DiagnosticCategory,
    DropIndexStatement,
    Identifier,
    SQLDiagnostic,
    parse,
)


class CreateIndexParseTests(unittest.TestCase):
    def test_parses_single_column_create_index(self) -> None:
        statement = parse("CREATE INDEX idx_age ON users(age)")

        self.assertIsInstance(statement, CreateIndexStatement)
        self.assertIsInstance(statement.name, Identifier)
        self.assertEqual(statement.name.name, "idx_age")
        self.assertEqual(statement.table_name.name, "users")
        self.assertEqual(statement.column_name.name, "age")

    def test_parses_with_trailing_semicolon(self) -> None:
        statement = parse("CREATE INDEX idx_age ON users(age);")

        self.assertIsInstance(statement, CreateIndexStatement)

    def test_is_case_insensitive(self) -> None:
        statement = parse("cReAtE iNdEx idx_age oN users(age)")

        self.assertIsInstance(statement, CreateIndexStatement)
        self.assertEqual(statement.name.name, "idx_age")
        self.assertEqual(statement.table_name.name, "users")
        self.assertEqual(statement.column_name.name, "age")

    def test_span_covers_whole_statement(self) -> None:
        sql = "CREATE INDEX idx_age ON users(age)"
        statement = parse(sql)

        self.assertEqual(statement.span.start.offset, 0)
        self.assertEqual(statement.span.end.offset, len(sql))


class DropIndexParseTests(unittest.TestCase):
    def test_parses_drop_index(self) -> None:
        statement = parse("DROP INDEX idx_age")

        self.assertIsInstance(statement, DropIndexStatement)
        self.assertIsInstance(statement.name, Identifier)
        self.assertEqual(statement.name.name, "idx_age")

    def test_parses_with_trailing_semicolon(self) -> None:
        statement = parse("DROP INDEX idx_age;")

        self.assertIsInstance(statement, DropIndexStatement)

    def test_is_case_insensitive(self) -> None:
        statement = parse("dRoP iNdEx idx_age")

        self.assertIsInstance(statement, DropIndexStatement)
        self.assertEqual(statement.name.name, "idx_age")


class CreateIndexRejectionTests(unittest.TestCase):
    def _assert_syntax_error(self, sql: str) -> SQLDiagnostic:
        with self.assertRaises(SQLDiagnostic) as caught:
            parse(sql)
        self.assertEqual(caught.exception.category, DiagnosticCategory.SYNTAX)
        return caught.exception

    def test_rejects_unique(self) -> None:
        self._assert_syntax_error("CREATE UNIQUE INDEX idx_age ON users(age)")

    def test_rejects_if_not_exists(self) -> None:
        self._assert_syntax_error("CREATE INDEX IF NOT EXISTS idx_age ON users(age)")

    def test_rejects_multi_column_list(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_ab ON users(a, b)")

    def test_rejects_expression_argument(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_l ON users(*)")

    def test_rejects_where_clause(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_age ON users(age) WHERE age > 0")

    def test_rejects_missing_on(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_age users(age)")

    def test_rejects_missing_table(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_age ON (age)")

    def test_rejects_missing_column(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_age ON users()")

    def test_rejects_missing_parentheses(self) -> None:
        self._assert_syntax_error("CREATE INDEX idx_age ON users age")


class DropIndexRejectionTests(unittest.TestCase):
    def _assert_syntax_error(self, sql: str) -> SQLDiagnostic:
        with self.assertRaises(SQLDiagnostic) as caught:
            parse(sql)
        self.assertEqual(caught.exception.category, DiagnosticCategory.SYNTAX)
        return caught.exception

    def test_rejects_if_exists(self) -> None:
        self._assert_syntax_error("DROP INDEX IF EXISTS idx_age")

    def test_rejects_on_clause(self) -> None:
        self._assert_syntax_error("DROP INDEX idx_age ON users")

    def test_rejects_where_clause(self) -> None:
        self._assert_syntax_error("DROP INDEX idx_age WHERE age > 0")

    def test_rejects_missing_name(self) -> None:
        self._assert_syntax_error("DROP INDEX")


class IndexAstExportTests(unittest.TestCase):
    def test_index_ast_nodes_are_not_package_root_exports(self) -> None:
        self.assertNotIn("CreateIndexStatement", tinydb.__all__)
        self.assertNotIn("DropIndexStatement", tinydb.__all__)
        self.assertFalse(hasattr(tinydb, "CreateIndexStatement"))
        self.assertFalse(hasattr(tinydb, "DropIndexStatement"))


if __name__ == "__main__":
    unittest.main()
