from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tinydb.parser import (
    AllColumns,
    BeginStatement,
    BinaryExpression,
    CommitStatement,
    CreateTableStatement,
    DeleteStatement,
    DiagnosticCategory,
    DropTableStatement,
    InsertStatement,
    ParenthesizedExpression,
    RollbackStatement,
    SQLDiagnostic,
    SelectStatement,
    SourcePosition,
    SourceSpan,
    TokenKind,
    UpdateStatement,
    parse,
    tokenize,
)


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]


def source_position(source: str, offset: int) -> SourcePosition:
    prefix = source[:offset]
    return SourcePosition(
        offset=offset,
        line=prefix.count("\n") + 1,
        column=len(prefix.rsplit("\n", 1)[-1]) + 1,
    )


def source_span(
    source: str, text: str, occurrence: int = 0
) -> SourceSpan:
    start = -1
    search_from = 0
    for _ in range(occurrence + 1):
        start = source.index(text, search_from)
        search_from = start + 1
    end = start + len(text)
    return SourceSpan(source_position(source, start), source_position(source, end))


class SqlParserScenarioTests(unittest.TestCase):
    def assert_syntax_failure(
        self,
        sql: str,
        *,
        actual: str,
        span: SourceSpan,
        expected: tuple[str, ...],
    ) -> SQLDiagnostic:
        result = None
        with self.assertRaises(SQLDiagnostic) as raised:
            result = parse(sql)
        diagnostic = raised.exception
        self.assertIsNone(result)
        self.assertEqual(diagnostic.category, DiagnosticCategory.SYNTAX)
        self.assertTrue(diagnostic.message)
        self.assertEqual(diagnostic.actual, actual)
        self.assertEqual(diagnostic.span, span)
        self.assertEqual(diagnostic.expected, expected)
        return diagnostic

    def assert_lexical_failure(
        self,
        sql: str,
        *,
        actual: str,
        span: SourceSpan,
    ) -> SQLDiagnostic:
        result = None
        with self.assertRaises(SQLDiagnostic) as raised:
            result = tokenize(sql)
        diagnostic = raised.exception
        self.assertIsNone(result)
        self.assertEqual(diagnostic.category, DiagnosticCategory.LEXICAL)
        self.assertTrue(diagnostic.message)
        self.assertEqual(diagnostic.actual, actual)
        self.assertEqual(diagnostic.span, span)
        self.assertEqual(diagnostic.expected, ())
        return diagnostic

    def test_mixed_case_sql_is_tokenized_with_positions(self) -> None:
        sql = "SeLeCt\nTRUE FrOm users"
        tokens = tokenize(sql)
        self.assertEqual(
            [token.kind for token in tokens],
            [
                TokenKind.SELECT,
                TokenKind.TRUE,
                TokenKind.FROM,
                TokenKind.IDENTIFIER,
                TokenKind.EOF,
            ],
        )
        self.assertEqual(tokens[0].span, source_span(sql, "SeLeCt"))
        self.assertEqual(tokens[1].span, source_span(sql, "TRUE"))
        self.assertEqual(tokens[2].span, source_span(sql, "FrOm"))
        self.assertEqual(tokens[3].span, source_span(sql, "users"))
        eof = SourceSpan.point(source_position(sql, len(sql)))
        self.assertEqual(tokens[4].span, eof)

    def test_identifier_and_literal_values_remain_distinguishable(self) -> None:
        sql = "abc_1 12 3.5 'it''s' FALSE ( ) , ; * + - = != <> < <= > >="
        tokens = tokenize(sql)
        self.assertEqual(
            [(token.kind, token.value) for token in tokens[:-1]],
            [
                (TokenKind.IDENTIFIER, "abc_1"),
                (TokenKind.INTEGER, 12),
                (TokenKind.DECIMAL, 3.5),
                (TokenKind.STRING, "it's"),
                (TokenKind.FALSE, False),
                (TokenKind.LEFT_PAREN, "("),
                (TokenKind.RIGHT_PAREN, ")"),
                (TokenKind.COMMA, ","),
                (TokenKind.SEMICOLON, ";"),
                (TokenKind.STAR, "*"),
                (TokenKind.PLUS, "+"),
                (TokenKind.MINUS, "-"),
                (TokenKind.EQUAL, "="),
                (TokenKind.NOT_EQUAL, "!="),
                (TokenKind.NOT_EQUAL, "<>"),
                (TokenKind.LESS, "<"),
                (TokenKind.LESS_EQUAL, "<="),
                (TokenKind.GREATER, ">"),
                (TokenKind.GREATER_EQUAL, ">="),
            ],
        )

    def test_invalid_character_stops_tokenization(self) -> None:
        sql = "SELECT @ FROM users"
        self.assert_lexical_failure(
            sql, actual="@", span=SourceSpan.point(source_position(sql, 7))
        )

    def test_exact_literal_and_identifier_forms_are_represented(self) -> None:
        sql = "abc_1 12 3.5 'it''s' TRUE FALSE"
        tokens = tokenize(sql)
        expected = (
            (TokenKind.IDENTIFIER, "abc_1", "abc_1"),
            (TokenKind.INTEGER, 12, "12"),
            (TokenKind.DECIMAL, 3.5, "3.5"),
            (TokenKind.STRING, "it's", "'it''s'"),
            (TokenKind.TRUE, True, "TRUE"),
            (TokenKind.FALSE, False, "FALSE"),
        )
        for token, (kind, value, text) in zip(tokens[:-1], expected):
            with self.subTest(text=text):
                self.assertEqual(token.kind, kind)
                self.assertEqual(token.value, value)
                self.assertEqual(token.span, source_span(sql, text))

    def test_unsupported_lexical_form_is_rejected(self) -> None:
        cases = (
            ('"name"', '"', 0),
            ("-- comment", "-", 0),
            ("1e2", "e", 1),
            ("0x10", "x", 1),
            ("1_000", "_", 1),
            ("1.2.3", ".", 3),
            ("1.", "EOF", 2),
            ("'missing", "EOF", 0),
        )
        for sql, actual, offset in cases:
            with self.subTest(sql=sql):
                self.assert_lexical_failure(
                    sql,
                    actual=actual,
                    span=SourceSpan.point(source_position(sql, offset)),
                )

    def test_statement_with_optional_terminator_parses(self) -> None:
        without = parse("SELECT id FROM users")
        with_terminator = parse("SELECT id FROM users;")
        self.assertIsInstance(without, SelectStatement)
        self.assertEqual(without, with_terminator)

    def test_multiple_statements_are_rejected(self) -> None:
        sql = "SELECT * FROM users; DELETE FROM users"
        self.assert_syntax_failure(
            sql,
            actual="DELETE",
            span=source_span(sql, "DELETE"),
            expected=(TokenKind.EOF.value,),
        )

    def test_repeated_terminator_is_rejected(self) -> None:
        sql = "SELECT * FROM users;;"
        self.assert_syntax_failure(
            sql,
            actual=";",
            span=source_span(sql, ";", occurrence=1),
            expected=(TokenKind.EOF.value,),
        )

    def test_non_select_trailing_unsupported_clause_is_rejected(self) -> None:
        for sql, first_token in (
            ("UPDATE users SET name = 'x' JOIN other", "JOIN"),
            ("DELETE FROM users GROUP BY id", "GROUP"),
            ("INSERT INTO users (id) VALUES (1) ORDER BY id", "ORDER"),
        ):
            with self.subTest(sql=sql):
                self.assert_syntax_failure(
                    sql,
                    actual=first_token,
                    span=source_span(sql, first_token),
                    expected=(TokenKind.EOF.value,),
                )

    def test_unsupported_top_level_statement_is_rejected(self) -> None:
        sql = "ALTER TABLE users"
        self.assert_syntax_failure(
            sql,
            actual="ALTER",
            span=source_span(sql, "ALTER"),
            expected=(
                "CREATE",
                "DROP",
                "INSERT",
                "SELECT",
                "UPDATE",
                "DELETE",
                "BEGIN",
                "COMMIT",
                "ROLLBACK",
            ),
        )

    def test_parsed_structure_preserves_order_and_spans(self) -> None:
        create_sql = "CREATE TABLE users (id INT, name TEXT)"
        create = parse(create_sql)
        self.assertEqual([item.name.name for item in create.columns], ["id", "name"])
        self.assertEqual(create.columns[0].span, source_span(create_sql, "id INT"))
        self.assertEqual(create.columns[1].span, source_span(create_sql, "name TEXT"))

        insert_sql = "INSERT INTO users VALUES (1, 'Ada')"
        insert = parse(insert_sql)
        self.assertEqual([item.value for item in insert.values], [1, "Ada"])
        self.assertEqual(insert.values[0].span, source_span(insert_sql, "1"))
        self.assertEqual(insert.values[1].span, source_span(insert_sql, "'Ada'"))

        select_sql = "SELECT id, name FROM users"
        select = parse(select_sql)
        self.assertEqual([item.name for item in select.projections], ["id", "name"])
        self.assertEqual(select.projections[0].span, source_span(select_sql, "id"))
        self.assertEqual(select.projections[1].span, source_span(select_sql, "name"))

        update_sql = "UPDATE users SET name = 'Ada', active = TRUE"
        update = parse(update_sql)
        self.assertEqual([item.column.name for item in update.assignments], ["name", "active"])
        self.assertEqual(update.assignments[0].span, source_span(update_sql, "name = 'Ada'"))
        self.assertEqual(update.assignments[1].span, source_span(update_sql, "active = TRUE"))

    def test_caller_attempts_to_mutate_an_ast(self) -> None:
        statement = parse("CREATE TABLE users (id INT, name TEXT)")
        original = statement
        original_columns = statement.columns
        with self.assertRaises(FrozenInstanceError):
            statement.table = statement.columns[0].name
        with self.assertRaises(TypeError):
            statement.columns[0] = statement.columns[1]
        self.assertEqual(statement, original)
        self.assertIs(statement.columns, original_columns)
        self.assertEqual([item.name.name for item in statement.columns], ["id", "name"])

    def test_public_package_surface_is_inspected(self) -> None:
        import tinydb

        internal_names = {
            "tokenize",
            "parse",
            "Token",
            "TokenKind",
            "SourcePosition",
            "SourceSpan",
            "SQLDiagnostic",
            "Statement",
            "Expression",
            "SelectStatement",
        }
        self.assertTrue(internal_names.isdisjoint(tinydb.__all__))
        for name in internal_names:
            self.assertFalse(hasattr(tinydb, name), name)

    def test_create_table_is_represented(self) -> None:
        import sys

        sql = (
            "CREATE TABLE users (id INT PRIMARY KEY, score FLOAT UNIQUE, "
            "name TEXT NOT NULL, active BOOL)"
        )
        catalog_loaded = "tinydb.catalog" in sys.modules
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                statement = parse(sql)
                self.assertIsInstance(statement, CreateTableStatement)
                self.assertEqual(statement.table.name, "users")
                self.assertEqual(
                    [item.name.name for item in statement.columns],
                    ["id", "score", "name", "active"],
                )
                self.assertEqual(
                    [item.type_name for item in statement.columns],
                    [TokenKind.INT, TokenKind.FLOAT, TokenKind.TEXT, TokenKind.BOOL],
                )
                self.assertEqual(
                    [item.constraints for item in statement.columns],
                    [
                        ((TokenKind.PRIMARY, TokenKind.KEY),),
                        ((TokenKind.UNIQUE,),),
                        ((TokenKind.NOT, TokenKind.NULL),),
                        (),
                    ],
                )
                self.assertEqual(os.listdir(directory), [])
                self.assertEqual("tinydb.catalog" in sys.modules, catalog_loaded)
            finally:
                os.chdir(previous)

    def test_drop_table_is_represented(self) -> None:
        import sys

        sql = "DROP TABLE users"
        catalog_loaded = "tinydb.catalog" in sys.modules
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            marker = pathlib.Path(directory, "unrelated.state")
            marker.write_text("unchanged", encoding="utf-8")
            os.chdir(directory)
            try:
                statement = parse(sql)
                self.assertIsInstance(statement, DropTableStatement)
                self.assertEqual(statement.table.name, "users")
                self.assertEqual(statement.span, source_span(sql, sql))
                self.assertEqual(marker.read_text(encoding="utf-8"), "unchanged")
                self.assertEqual(os.listdir(directory), ["unrelated.state"])
                self.assertEqual("tinydb.catalog" in sys.modules, catalog_loaded)
            finally:
                os.chdir(previous)

    def test_create_table_is_incomplete(self) -> None:
        cases = (
            ("CREATE TABLE", "EOF", None, ("identifier",)),
            ("CREATE TABLE users", "EOF", None, ("(",)),
            ("CREATE TABLE users ()", ")", ")", ("identifier",)),
            ("CREATE TABLE users (id)", ")", ")", ("INT", "FLOAT", "TEXT", "BOOL")),
            ("CREATE TABLE users (id INT PRIMARY)", ")", ")", ("KEY",)),
        )
        for sql, actual, token_text, expected in cases:
            with self.subTest(sql=sql):
                span = (
                    SourceSpan.point(source_position(sql, len(sql)))
                    if token_text is None
                    else source_span(sql, token_text)
                )
                self.assert_syntax_failure(
                    sql, actual=actual, span=span, expected=expected
                )

    def test_unsupported_type_spelling_is_rejected_syntactically(self) -> None:
        import sys

        sql = "CREATE TABLE users (id VARCHAR)"
        catalog_loaded = "tinydb.catalog" in sys.modules
        self.assert_syntax_failure(
            sql,
            actual="VARCHAR",
            span=source_span(sql, "VARCHAR"),
            expected=("INT", "FLOAT", "TEXT", "BOOL"),
        )
        self.assertEqual("tinydb.catalog" in sys.modules, catalog_loaded)

    def test_insert_with_explicit_columns_is_represented(self) -> None:
        sql = "INSERT INTO users (id, name) VALUES (1, 'Ada')"
        statement = parse(sql)
        self.assertIsInstance(statement, InsertStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertEqual([item.name for item in statement.columns], ["id", "name"])
        self.assertEqual([item.value for item in statement.values], [1, "Ada"])
        self.assertEqual(statement.columns[0].span, source_span(sql, "id"))
        self.assertEqual(statement.columns[1].span, source_span(sql, "name"))
        self.assertEqual(statement.values[0].span, source_span(sql, "1"))
        self.assertEqual(statement.values[1].span, source_span(sql, "'Ada'"))

    def test_insert_without_explicit_columns_is_represented(self) -> None:
        sql = "INSERT INTO users VALUES (1, 'Ada')"
        statement = parse(sql)
        self.assertIsInstance(statement, InsertStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertIsNone(statement.columns)
        self.assertEqual([item.value for item in statement.values], [1, "Ada"])
        self.assertEqual(statement.values[0].span, source_span(sql, "1"))
        self.assertEqual(statement.values[1].span, source_span(sql, "'Ada'"))

    def test_insert_has_mismatched_list_lengths(self) -> None:
        statement = parse("INSERT INTO users (id, name) VALUES (1)")
        self.assertIsInstance(statement, InsertStatement)
        self.assertEqual([item.name for item in statement.columns], ["id", "name"])
        self.assertEqual([item.value for item in statement.values], [1])

    def test_select_projection_filter_grouping_ordering_and_pagination_are_represented(
        self,
    ) -> None:
        sql = (
            "SELECT dept, COUNT(*) FROM users WHERE active = TRUE "
            "GROUP BY dept ORDER BY dept DESC LIMIT 5 OFFSET 2"
        )
        statement = parse(sql)
        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual(
            [item.name if hasattr(item, "name") else type(item).__name__
             for item in statement.projections],
            ["dept", "CountStar"],
        )
        self.assertEqual(statement.table.name, "users")
        self.assertIsInstance(statement.where, BinaryExpression)
        self.assertEqual(statement.where.operator, TokenKind.EQUAL)
        self.assertEqual(statement.where.left.name, "active")
        self.assertIs(statement.where.right.value, True)
        self.assertEqual(statement.where.span, source_span(sql, "active = TRUE"))
        self.assertEqual([item.name for item in statement.group_by], ["dept"])
        self.assertEqual(len(statement.order_by), 1)
        self.assertEqual(statement.order_by[0].expression.name, "dept")
        self.assertEqual(statement.order_by[0].direction, "DESC")
        self.assertEqual(statement.limit, 5)
        self.assertEqual(statement.offset, 2)

    def test_select_all_columns_without_tail_clauses_is_represented(self) -> None:
        sql = "SELECT * FROM users"
        statement = parse(sql)
        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual(len(statement.projections), 1)
        self.assertIsInstance(statement.projections[0], AllColumns)
        self.assertEqual(statement.projections[0].span, source_span(sql, "*"))
        self.assertEqual(statement.table.name, "users")
        self.assertIsNone(statement.where)
        self.assertEqual(statement.group_by, ())
        self.assertEqual(statement.order_by, ())
        self.assertIsNone(statement.limit)
        self.assertIsNone(statement.offset)

    def test_join_union_subquery_having_distinct_and_alias_are_rejected(self) -> None:
        cases = (
            (
                "SELECT id FROM users JOIN other",
                "JOIN",
                (TokenKind.EOF.value,),
            ),
            (
                "SELECT id FROM users UNION SELECT id FROM other",
                "UNION",
                (TokenKind.EOF.value,),
            ),
            (
                "SELECT id FROM users HAVING COUNT(*) > 0",
                "HAVING",
                (TokenKind.EOF.value,),
            ),
            (
                "SELECT DISTINCT id FROM users",
                "DISTINCT",
                ("identifier", "integer", "decimal", "string", "TRUE", "FALSE", "("),
            ),
            (
                "SELECT id AS alias FROM users",
                "AS",
                ("FROM",),
            ),
            (
                "SELECT id FROM (SELECT id FROM users)",
                "(",
                ("identifier",),
            ),
        )
        for sql, first_token, expected in cases:
            with self.subTest(sql=sql):
                self.assert_syntax_failure(
                    sql,
                    actual=first_token,
                    span=source_span(sql, first_token),
                    expected=expected,
                )

    def test_select_tail_clauses_and_aggregates_are_recorded_not_rejected(
        self,
    ) -> None:
        sql = (
            "SELECT dept, COUNT(*) FROM t WHERE id > 0 "
            "GROUP BY dept ORDER BY dept DESC LIMIT 5 OFFSET 2"
        )
        statement = parse(sql)
        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual(statement.table.name, "t")
        self.assertEqual(statement.where.operator, TokenKind.GREATER)
        self.assertEqual([item.name for item in statement.group_by], ["dept"])
        self.assertEqual(statement.order_by[0].direction, "DESC")
        self.assertEqual(statement.limit, 5)
        self.assertEqual(statement.offset, 2)
        self.assertEqual(len(statement.projections), 2)
        from tinydb.parser import CountStar

        self.assertIsInstance(statement.projections[1], CountStar)

    def test_select_with_tail_clauses_but_no_aggregates_is_represented(
        self,
    ) -> None:
        sql = "SELECT id, name FROM t WHERE id > 0 ORDER BY id DESC LIMIT 10 OFFSET 5"
        statement = parse(sql)
        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual([item.name for item in statement.projections], ["id", "name"])
        self.assertEqual(statement.table.name, "t")
        self.assertIsInstance(statement.where, BinaryExpression)
        self.assertEqual([item.name for item in statement.group_by], [])
        self.assertEqual(statement.order_by[0].direction, "DESC")
        self.assertEqual(statement.limit, 10)
        self.assertEqual(statement.offset, 5)

    def test_select_aggregate_with_group_by_is_represented(self) -> None:
        sql = "SELECT dept, COUNT(*) FROM t GROUP BY dept"
        statement = parse(sql)
        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual(statement.table.name, "t")
        self.assertIsNone(statement.where)
        self.assertEqual([item.name for item in statement.group_by], ["dept"])
        self.assertEqual(statement.order_by, ())
        self.assertIsNone(statement.limit)
        self.assertIsNone(statement.offset)
        from tinydb.parser import CountStar

        self.assertEqual(len(statement.projections), 2)
        self.assertIsInstance(statement.projections[1], CountStar)

    def test_update_assignments_and_filter_are_represented(self) -> None:
        sql = "UPDATE users SET name = 'Ada', active = TRUE WHERE id = 1"
        statement = parse(sql)
        self.assertIsInstance(statement, UpdateStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertEqual([item.column.name for item in statement.assignments], ["name", "active"])
        self.assertEqual([item.value.value for item in statement.assignments], ["Ada", True])
        self.assertEqual(statement.assignments[0].span, source_span(sql, "name = 'Ada'"))
        self.assertEqual(statement.assignments[1].span, source_span(sql, "active = TRUE"))
        self.assertIsInstance(statement.where, BinaryExpression)
        self.assertEqual(statement.where.operator, TokenKind.EQUAL)
        self.assertEqual(statement.where.left.name, "id")
        self.assertEqual(statement.where.right.value, 1)
        self.assertEqual(statement.where.span, source_span(sql, "id = 1"))

    def test_delete_without_where_is_represented_for_full_table_delete(
        self,
    ) -> None:
        sql = "DELETE FROM users"
        statement = parse(sql)
        self.assertIsInstance(statement, DeleteStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertEqual(statement.table.span, source_span(sql, "users"))
        self.assertIsNone(statement.where)

    def test_delete_without_filter_is_represented(self) -> None:
        sql = "DELETE FROM users"
        statement = parse(sql)
        self.assertIsInstance(statement, DeleteStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertIsNone(statement.where)

    def test_update_without_where_is_represented(self) -> None:
        sql = "UPDATE users SET name = 'Ada', active = TRUE"
        statement = parse(sql)
        self.assertIsInstance(statement, UpdateStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertEqual(
            [item.column.name for item in statement.assignments],
            ["name", "active"],
        )
        self.assertIsNone(statement.where)

    def test_update_has_no_assignment(self) -> None:
        sql = "UPDATE users SET"
        self.assert_syntax_failure(
            sql,
            actual="EOF",
            span=SourceSpan.point(source_position(sql, len(sql))),
            expected=("identifier",),
        )

    def assert_transaction_is_side_effect_free(self, sql: str, node_type: type) -> None:
        transaction_loaded = "tinydb.transaction" in sys.modules
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                statement = parse(sql)
                self.assertIsInstance(statement, node_type)
                self.assertEqual(statement.span, source_span(sql, sql))
                self.assertEqual(os.listdir(directory), [])
                self.assertEqual(
                    "tinydb.transaction" in sys.modules, transaction_loaded
                )
            finally:
                os.chdir(previous)

    def test_begin_is_represented_as_beginstatement(self) -> None:
        self.assert_transaction_is_side_effect_free("BEGIN", BeginStatement)

    def test_commit_is_represented_as_commitstatement(self) -> None:
        self.assert_transaction_is_side_effect_free("COMMIT", CommitStatement)

    def test_rollback_is_represented_as_rollbackstatement(self) -> None:
        self.assert_transaction_is_side_effect_free("ROLLBACK", RollbackStatement)

    def test_begin_with_trailing_semicolon_parses(self) -> None:
        statement = parse("BEGIN;")
        self.assertIsInstance(statement, BeginStatement)
        self.assertEqual(statement.span, source_span("BEGIN;", "BEGIN"))

    def test_commit_with_trailing_semicolon_parses(self) -> None:
        statement = parse("COMMIT;")
        self.assertIsInstance(statement, CommitStatement)
        self.assertEqual(statement.span, source_span("COMMIT;", "COMMIT"))

    def test_rollback_with_trailing_semicolon_parses(self) -> None:
        statement = parse("ROLLBACK;")
        self.assertIsInstance(statement, RollbackStatement)
        self.assertEqual(statement.span, source_span("ROLLBACK;", "ROLLBACK"))

    def test_begin_transaction_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "BEGIN TRANSACTION",
            actual="TRANSACTION",
            span=source_span("BEGIN TRANSACTION", "TRANSACTION"),
            expected=(TokenKind.EOF.value,),
        )

    def test_commit_work_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "COMMIT WORK",
            actual="WORK",
            span=source_span("COMMIT WORK", "WORK"),
            expected=(TokenKind.EOF.value,),
        )

    def test_rollback_work_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "ROLLBACK WORK",
            actual="WORK",
            span=source_span("ROLLBACK WORK", "WORK"),
            expected=(TokenKind.EOF.value,),
        )

    def test_start_transaction_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "START TRANSACTION",
            actual="START",
            span=source_span("START TRANSACTION", "START"),
            expected=(
                "CREATE",
                "DROP",
                "INSERT",
                "SELECT",
                "UPDATE",
                "DELETE",
                "BEGIN",
                "COMMIT",
                "ROLLBACK",
            ),
        )

    def test_begin_followed_by_an_unexpected_token_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "BEGIN x",
            actual="x",
            span=source_span("BEGIN x", "x"),
            expected=(TokenKind.EOF.value,),
        )

    def test_commit_followed_by_an_unexpected_token_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "COMMIT x",
            actual="x",
            span=source_span("COMMIT x", "x"),
            expected=(TokenKind.EOF.value,),
        )

    def test_rollback_followed_by_an_unexpected_token_is_rejected(self) -> None:
        self.assert_syntax_failure(
            "ROLLBACK x",
            actual="x",
            span=source_span("ROLLBACK x", "x"),
            expected=(TokenKind.EOF.value,),
        )

    def test_transaction_ast_nodes_are_not_exported_from_the_package_root(self) -> None:
        import tinydb

        for name in ("BeginStatement", "CommitStatement", "RollbackStatement"):
            with self.subTest(name=name):
                self.assertNotIn(name, tinydb.__all__)
                self.assertFalse(hasattr(tinydb, name), name)

    def test_boolean_precedence_is_preserved(self) -> None:
        statement = parse("SELECT * FROM users WHERE a = 1 OR b = 2 AND c = 3")
        expression = statement.where
        self.assertEqual(expression.operator, TokenKind.OR)
        self.assertEqual(expression.left.operator, TokenKind.EQUAL)
        self.assertEqual(expression.left.left.name, "a")
        self.assertEqual(expression.left.right.value, 1)
        self.assertEqual(expression.right.operator, TokenKind.AND)
        self.assertEqual(expression.right.left.operator, TokenKind.EQUAL)
        self.assertEqual(expression.right.left.left.name, "b")
        self.assertEqual(expression.right.left.right.value, 2)
        self.assertEqual(expression.right.right.operator, TokenKind.EQUAL)
        self.assertEqual(expression.right.right.left.name, "c")
        self.assertEqual(expression.right.right.right.value, 3)

    def test_parentheses_override_precedence(self) -> None:
        statement = parse("SELECT * FROM users WHERE (a = 1 OR b = 2) AND c = 3")
        expression = statement.where
        self.assertEqual(expression.operator, TokenKind.AND)
        self.assertIsInstance(expression.left, ParenthesizedExpression)
        grouped = expression.left.expression
        self.assertEqual(grouped.operator, TokenKind.OR)
        self.assertEqual(grouped.left.operator, TokenKind.EQUAL)
        self.assertEqual(grouped.right.operator, TokenKind.EQUAL)
        self.assertEqual(expression.right.operator, TokenKind.EQUAL)

    def test_expression_contains_unknown_names(self) -> None:
        catalog_loaded = "tinydb.catalog" in sys.modules
        statement = parse("SELECT missing FROM absent WHERE unknown = 1")
        self.assertEqual(statement.projections[0].name, "missing")
        self.assertEqual(statement.table.name, "absent")
        self.assertEqual(statement.where.left.name, "unknown")
        self.assertEqual(statement.where.right.value, 1)
        self.assertEqual("tinydb.catalog" in sys.modules, catalog_loaded)

    def test_unexpected_token_reports_its_location(self) -> None:
        sql = "SELECT FROM users"
        self.assert_syntax_failure(
            sql,
            actual="FROM",
            span=source_span(sql, "FROM"),
            expected=("identifier", "integer", "decimal", "string", "TRUE", "FALSE", "("),
        )

    def test_missing_token_at_end_of_input_reports_eof(self) -> None:
        sql = "SELECT * FROM"
        diagnostic = self.assert_syntax_failure(
            sql,
            actual="EOF",
            span=SourceSpan.point(source_position(sql, len(sql))),
            expected=("identifier",),
        )
        self.assertIn("identifier", diagnostic.message)

    def test_unterminated_literal_reports_its_start(self) -> None:
        sql = "SELECT 'missing"
        diagnostic = self.assert_lexical_failure(
            sql,
            actual="EOF",
            span=SourceSpan.point(source_position(sql, 7)),
        )
        self.assertIn("unterminated", diagnostic.message)

    def test_lexical_and_syntax_failures_are_distinguishable(self) -> None:
        lexical_sql = "SELECT @"
        lexical = self.assert_lexical_failure(
            lexical_sql,
            actual="@",
            span=SourceSpan.point(source_position(lexical_sql, 7)),
        )
        syntax_sql = "SELECT FROM users"
        syntax = self.assert_syntax_failure(
            syntax_sql,
            actual="FROM",
            span=source_span(syntax_sql, "FROM"),
            expected=("identifier", "integer", "decimal", "string", "TRUE", "FALSE", "("),
        )
        self.assertNotEqual(lexical.category, syntax.category)

    def test_sql_is_parsed_in_an_empty_directory(self) -> None:
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                tokens = tokenize("SELECT * FROM users")
                statement = parse("SELECT * FROM users")
                self.assertEqual(tokens[-1].kind, TokenKind.EOF)
                self.assertIsInstance(statement, SelectStatement)
                self.assertEqual(os.listdir(directory), [])
            finally:
                os.chdir(previous)

    def test_parser_dependencies_are_inspected(self) -> None:
        source = (PROJECT_ROOT / "tinydb" / "parser.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "<package-root>")
        self.assertEqual(imports, {"__future__", "dataclasses", "enum", "typing"})
        forbidden = {
            "database",
            "executor",
            "catalog",
            "storage",
            "index",
            "transaction",
            "cli",
        }
        self.assertTrue(imports.isdisjoint(forbidden))

    def test_sql_is_submitted_through_database_before_execution_support(self) -> None:
        from tinydb import Database, StorageError

        result = None
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                before = set(os.listdir(directory))
                with self.assertRaises(StorageError):
                    result = Database().execute("SELECT * FROM users")
                self.assertIsNone(result)
                self.assertEqual(set(os.listdir(directory)), before)
            finally:
                os.chdir(previous)

    def test_runtime_dependency_metadata_and_imports_are_inspected(self) -> None:
        pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("dependencies = []", pyproject)
        source = (PROJECT_ROOT / "tinydb" / "parser.py").read_text(encoding="utf-8")
        self.assertNotIn("generated", source.lower())
        tree = ast.parse(source)
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".", 1)[0])
        self.assertEqual(roots, {"__future__", "dataclasses", "enum", "typing"})
        self.assertFalse(list((PROJECT_ROOT / "tinydb").glob("*_parser.*")))

    def test_parser_test_suite_is_enumerated(self) -> None:
        modules = (
            "tests.test_sql_parser",
            "tests.test_sql_parser_scenarios",
        )
        suite = unittest.defaultTestLoader.loadTestsFromNames(modules)

        def collect(item: unittest.TestSuite) -> list[str]:
            result = []
            for child in item:
                if isinstance(child, unittest.TestSuite):
                    result.extend(collect(child))
                else:
                    result.append(child.id())
            return result

        test_ids = collect(suite)
        self.assertGreaterEqual(len(test_ids), 20)
        source = pathlib.Path(__file__).read_text(encoding="utf-8")
        for statement in (
            "CREATE TABLE",
            "DROP TABLE",
            "INSERT INTO",
            "SELECT ",
            "UPDATE ",
            "DELETE FROM",
            '"BEGIN"',
            '"COMMIT"',
            '"ROLLBACK"',
        ):
            with self.subTest(statement=statement):
                self.assertIn(statement, source)

    def test_parser_tests_run_without_database_subsystems(self) -> None:
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(PROJECT_ROOT)
        with tempfile.TemporaryDirectory() as directory:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    "tests.test_sql_parser",
                    "-q",
                ],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(os.listdir(directory), [])


if __name__ == "__main__":
    unittest.main()
