from __future__ import annotations

from dataclasses import FrozenInstanceError
import os
import tempfile
import unittest

from tinydb.parser import (
    AggregateFunction,
    AllColumns,
    Assignment,
    BeginStatement,
    BinaryExpression,
    ColumnDefinition,
    CommitStatement,
    CountStar,
    CreateTableStatement,
    DiagnosticCategory,
    DropTableStatement,
    Identifier,
    InsertStatement,
    Literal,
    OrderByItem,
    ParenthesizedExpression,
    RollbackStatement,
    SelectStatement,
    SourcePosition,
    SourceSpan,
    SQLDiagnostic,
    TokenKind,
    UnaryExpression,
    UpdateStatement,
    parse,
    DeleteStatement,
    tokenize,
)


def _span(sql: str, text: str) -> SourceSpan:
    start = sql.index(text)
    end = start + len(text)
    return SourceSpan(
        SourcePosition(start, 1, start + 1),
        SourcePosition(end, 1, end + 1),
    )


class SourcePositionTests(unittest.TestCase):
    def test_positions_use_zero_based_offsets_and_one_based_lines_and_columns(self) -> None:
        position = SourcePosition(offset=0, line=1, column=1)

        self.assertEqual((position.offset, position.line, position.column), (0, 1, 1))

    def test_span_is_half_open_and_immutable(self) -> None:
        span = SourceSpan(
            start=SourcePosition(offset=2, line=1, column=3),
            end=SourcePosition(offset=5, line=1, column=6),
        )

        self.assertEqual(span.start.offset, 2)
        self.assertEqual(span.end.offset, 5)
        with self.assertRaises(FrozenInstanceError):
            span.start = SourcePosition(offset=0, line=1, column=1)

    def test_position_validation_rejects_invalid_coordinate_bases(self) -> None:
        for arguments in (
            {"offset": -1, "line": 1, "column": 1},
            {"offset": 0, "line": 0, "column": 1},
            {"offset": 0, "line": 1, "column": 0},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    SourcePosition(**arguments)

    def test_span_validation_rejects_reversed_offsets(self) -> None:
        with self.assertRaises(ValueError):
            SourceSpan(
                start=SourcePosition(offset=3, line=1, column=4),
                end=SourcePosition(offset=2, line=1, column=3),
            )


class SQLDiagnosticTests(unittest.TestCase):
    def test_lexical_and_syntax_diagnostics_are_distinguishable(self) -> None:
        span = SourceSpan.point(SourcePosition(offset=4, line=2, column=1))
        lexical = SQLDiagnostic(
            category=DiagnosticCategory.LEXICAL,
            message="invalid character",
            span=span,
            actual="@",
        )
        syntax = SQLDiagnostic(
            category=DiagnosticCategory.SYNTAX,
            message="expected table name",
            span=span,
            actual="EOF",
            expected=("identifier",),
        )

        self.assertEqual(lexical.category.value, "lexical")
        self.assertEqual(syntax.category.value, "syntax")
        self.assertEqual(syntax.expected, ("identifier",))

    def test_diagnostic_is_an_immutable_exception_value(self) -> None:
        diagnostic = SQLDiagnostic(
            category=DiagnosticCategory.LEXICAL,
            message="unterminated string literal",
            span=SourceSpan.point(SourcePosition(offset=0, line=1, column=1)),
        )

        self.assertIsInstance(diagnostic, Exception)
        self.assertIn("unterminated string literal", str(diagnostic))
        with self.assertRaises(FrozenInstanceError):
            diagnostic.message = "changed"

    def test_diagnostic_rejects_empty_messages(self) -> None:
        with self.assertRaises(ValueError):
            SQLDiagnostic(
                category=DiagnosticCategory.SYNTAX,
                message="",
                span=SourceSpan.point(SourcePosition(offset=0, line=1, column=1)),
            )


class TokenizerTests(unittest.TestCase):
    def test_mixed_case_keywords_multiline_positions_and_eof(self) -> None:
        tokens = tokenize("SeLeCt\nTRUE FROM t")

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
        self.assertEqual(tokens[0].span.start, SourcePosition(0, 1, 1))
        self.assertEqual(tokens[0].span.end, SourcePosition(6, 1, 7))
        self.assertEqual(tokens[1].span.start, SourcePosition(7, 2, 1))
        self.assertEqual(tokens[-1].span.start, SourcePosition(18, 2, 12))
        self.assertEqual(tokens[-1].span.start, tokens[-1].span.end)

    def test_identifier_and_literal_values_are_preserved_or_decoded(self) -> None:
        tokens = tokenize("abc_1 12 3.5 'it''s' FALSE")

        self.assertEqual(
            [(token.kind, token.value) for token in tokens[:-1]],
            [
                (TokenKind.IDENTIFIER, "abc_1"),
                (TokenKind.INTEGER, 12),
                (TokenKind.DECIMAL, 3.5),
                (TokenKind.STRING, "it's"),
                (TokenKind.FALSE, False),
            ],
        )

    def test_all_supported_operators_and_punctuation_are_tokenized(self) -> None:
        tokens = tokenize("( ) , ; * + - = != <> < <= > >=")

        self.assertEqual(
            [token.kind for token in tokens[:-1]],
            [
                TokenKind.LEFT_PAREN,
                TokenKind.RIGHT_PAREN,
                TokenKind.COMMA,
                TokenKind.SEMICOLON,
                TokenKind.STAR,
                TokenKind.PLUS,
                TokenKind.MINUS,
                TokenKind.EQUAL,
                TokenKind.NOT_EQUAL,
                TokenKind.NOT_EQUAL,
                TokenKind.LESS,
                TokenKind.LESS_EQUAL,
                TokenKind.GREATER,
                TokenKind.GREATER_EQUAL,
            ],
        )

    def test_invalid_character_is_a_positioned_lexical_error(self) -> None:
        with self.assertRaises(SQLDiagnostic) as raised:
            tokenize("SELECT @")

        self.assertEqual(raised.exception.category, DiagnosticCategory.LEXICAL)
        self.assertEqual(raised.exception.actual, "@")
        self.assertEqual(raised.exception.span.start, SourcePosition(7, 1, 8))

    def test_quoted_identifiers_comments_and_malformed_decimals_are_rejected(self) -> None:
        cases = {
            '"name"': (0, '"'),
            "-- comment": (0, "-"),
            "1e2": (1, "e"),
            "0x10": (1, "x"),
            "1_000": (1, "_"),
            "1.2.3": (3, "."),
        }
        for sql, (offset, actual) in cases.items():
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    tokenize(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.LEXICAL)
                self.assertEqual(raised.exception.actual, actual)
                self.assertEqual(
                    raised.exception.span,
                    SourceSpan.point(SourcePosition(offset, 1, offset + 1)),
                )

    def test_unterminated_string_reports_its_start(self) -> None:
        with self.assertRaises(SQLDiagnostic) as raised:
            tokenize("SELECT 'missing")

        self.assertEqual(raised.exception.category, DiagnosticCategory.LEXICAL)
        self.assertEqual(raised.exception.span.start, SourcePosition(7, 1, 8))
        self.assertIn("unterminated", raised.exception.message)


class AstValueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.span = SourceSpan(
            SourcePosition(0, 1, 1), SourcePosition(2, 1, 3)
        )
        self.identifier = Identifier(span=self.span, name="users")
        self.literal = Literal(span=self.span, value=1)

    def test_expression_nodes_are_explicit_immutable_and_positioned(self) -> None:
        unary = UnaryExpression(
            span=self.span, operator=TokenKind.MINUS, operand=self.literal
        )
        binary = BinaryExpression(
            span=self.span,
            left=unary,
            operator=TokenKind.EQUAL,
            right=self.literal,
        )
        all_columns = AllColumns(span=self.span)

        self.assertEqual(binary.left, unary)
        self.assertEqual(binary.right, self.literal)
        self.assertEqual(all_columns.span, self.span)
        with self.assertRaises(FrozenInstanceError):
            binary.operator = TokenKind.NOT_EQUAL

    def test_statement_nodes_preserve_order_and_absent_optional_clauses(self) -> None:
        column = ColumnDefinition(
            span=self.span,
            name=Identifier(span=self.span, name="id"),
            type_name=TokenKind.INT,
            constraints=((TokenKind.PRIMARY, TokenKind.KEY),),
        )
        create = CreateTableStatement(
            span=self.span, table=self.identifier, columns=(column,)
        )
        insert = InsertStatement(
            span=self.span,
            table=self.identifier,
            columns=None,
            values=(self.literal,),
        )
        select = SelectStatement(
            span=self.span,
            projections=(AllColumns(span=self.span),),
            table=self.identifier,
            where=None,
        )
        update = UpdateStatement(
            span=self.span,
            table=self.identifier,
            assignments=(
                Assignment(
                    span=self.span,
                    column=Identifier(span=self.span, name="id"),
                    value=self.literal,
                ),
            ),
            where=None,
        )
        delete = DeleteStatement(span=self.span, table=self.identifier, where=None)

        self.assertEqual(create.columns, (column,))
        self.assertIsNone(insert.columns)
        self.assertIsNone(select.where)
        self.assertIsNone(update.where)
        self.assertIsNone(delete.where)
        with self.assertRaises(FrozenInstanceError):
            create.table = Identifier(span=self.span, name="other")
        with self.assertRaises(TypeError):
            create.columns[0] = column

    def test_transaction_and_drop_nodes_carry_only_syntax_data(self) -> None:
        self.assertEqual(
            DropTableStatement(span=self.span, table=self.identifier).table.name, "users"
        )
        self.assertEqual(BeginStatement(span=self.span).span, self.span)
        self.assertEqual(CommitStatement(span=self.span).span, self.span)
        self.assertEqual(RollbackStatement(span=self.span).span, self.span)

    def test_query_extension_ast_nodes_are_immutable_and_positioned(self) -> None:
        count_star = CountStar(span=self.span)
        aggregate = AggregateFunction(
            span=self.span,
            name="SUM",
            argument=Identifier(span=self.span, name="amount"),
            is_star=False,
        )
        order_item = OrderByItem(
            span=self.span,
            expression=Identifier(span=self.span, name="id"),
            direction="DESC",
        )

        self.assertEqual(count_star.span, self.span)
        self.assertEqual(aggregate.name, "SUM")
        self.assertEqual(aggregate.argument.name, "amount")
        self.assertFalse(aggregate.is_star)
        self.assertEqual(order_item.expression.name, "id")
        self.assertEqual(order_item.direction, "DESC")
        with self.assertRaises(FrozenInstanceError):
            order_item.direction = "ASC"
        with self.assertRaises(FrozenInstanceError):
            aggregate.name = "COUNT"

    def test_select_statement_has_optional_tail_clause_fields_with_defaults(self) -> None:
        select = SelectStatement(
            span=self.span,
            projections=(AllColumns(span=self.span),),
            table=self.identifier,
            where=None,
        )

        self.assertEqual(select.group_by, ())
        self.assertEqual(select.order_by, ())
        self.assertIsNone(select.limit)
        self.assertIsNone(select.offset)
        group_by_identifier = Identifier(span=self.span, name="dept")
        select_with_clauses = SelectStatement(
            span=self.span,
            projections=(AllColumns(span=self.span),),
            table=self.identifier,
            where=None,
            group_by=(group_by_identifier,),
            order_by=(
                OrderByItem(
                    span=self.span,
                    expression=Identifier(span=self.span, name="id"),
                    direction="ASC",
                ),
            ),
            limit=10,
            offset=5,
        )
        self.assertEqual(select_with_clauses.group_by, (group_by_identifier,))
        self.assertEqual(select_with_clauses.order_by[0].direction, "ASC")
        self.assertEqual(select_with_clauses.limit, 10)
        self.assertEqual(select_with_clauses.offset, 5)

    def test_parser_produced_ast_is_immutable_and_has_exact_nested_spans(self) -> None:
        create = parse(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        insert = parse("INSERT INTO users (id, name) VALUES (1, 'Ada')")
        update = parse(
            "UPDATE users SET name = 'Ada', active = TRUE WHERE id = 1"
        )

        self.assertEqual(create.span, self._single_line_span(0, 59))
        self.assertEqual(create.table.span, self._single_line_span(13, 18))
        self.assertEqual(create.columns[0].span, self._single_line_span(20, 38))
        self.assertEqual(create.columns[0].name.span, self._single_line_span(20, 22))
        self.assertEqual(create.columns[1].span, self._single_line_span(40, 58))
        self.assertEqual(insert.span, self._single_line_span(0, 46))
        self.assertEqual(insert.columns[0].span, self._single_line_span(19, 21))
        self.assertEqual(insert.columns[1].span, self._single_line_span(23, 27))
        self.assertEqual(insert.values[0].span, self._single_line_span(37, 38))
        self.assertEqual(insert.values[1].span, self._single_line_span(40, 45))
        self.assertEqual(update.assignments[0].span, self._single_line_span(17, 29))
        self.assertEqual(update.assignments[1].span, self._single_line_span(31, 44))
        self.assertEqual(update.where.span, self._single_line_span(51, 57))
        self.assertEqual(update.where.left.span, self._single_line_span(51, 53))
        self.assertEqual(update.where.right.span, self._single_line_span(56, 57))
        with self.assertRaises(FrozenInstanceError):
            create.columns[0].name = Identifier(span=self.span, name="other")
        with self.assertRaises(TypeError):
            update.assignments[0] = update.assignments[0]

    @staticmethod
    def _single_line_span(start: int, end: int) -> SourceSpan:
        return SourceSpan(
            SourcePosition(start, 1, start + 1),
            SourcePosition(end, 1, end + 1),
        )


class ParserCoreTests(unittest.TestCase):
    def test_real_frontend_failures_have_exact_structured_diagnostics(self) -> None:
        cases = (
            (
                lambda: tokenize("SELECT\n@"),
                DiagnosticCategory.LEXICAL,
                "@",
                SourceSpan.point(SourcePosition(7, 2, 1)),
                (),
            ),
            (
                lambda: parse("SELECT FROM users"),
                DiagnosticCategory.SYNTAX,
                "FROM",
                SourceSpan(
                    SourcePosition(7, 1, 8), SourcePosition(11, 1, 12)
                ),
                ("identifier", "integer", "decimal", "string", "TRUE", "FALSE", "("),
            ),
            (
                lambda: parse("SELECT * FROM"),
                DiagnosticCategory.SYNTAX,
                "EOF",
                SourceSpan.point(SourcePosition(13, 1, 14)),
                ("identifier",),
            ),
        )

        for operation, category, actual, span, expected in cases:
            with self.subTest(category=category, actual=actual):
                result = None
                with self.assertRaises(SQLDiagnostic) as raised:
                    result = operation()
                self.assertIsNone(result)
                self.assertEqual(raised.exception.category, category)
                self.assertTrue(raised.exception.message)
                self.assertEqual(raised.exception.actual, actual)
                self.assertEqual(raised.exception.span, span)
                self.assertEqual(raised.exception.expected, expected)

    def test_one_statement_optional_semicolon_and_boolean_precedence(self) -> None:
        statement = parse(
            "SELECT id FROM users WHERE a = 1 OR b = 2 AND c = 3;"
        )

        self.assertIsInstance(statement, SelectStatement)
        self.assertIsInstance(statement.where, BinaryExpression)
        self.assertEqual(statement.where.operator, TokenKind.OR)
        self.assertIsInstance(statement.where.left, BinaryExpression)
        self.assertEqual(statement.where.left.operator, TokenKind.EQUAL)
        self.assertIsInstance(statement.where.right, BinaryExpression)
        self.assertEqual(statement.where.right.operator, TokenKind.AND)

    def test_parentheses_override_expression_precedence(self) -> None:
        statement = parse("SELECT * FROM users WHERE (a = 1 OR b = 2) AND c = 3")

        self.assertIsInstance(statement, SelectStatement)
        self.assertIsInstance(statement.where, BinaryExpression)
        self.assertEqual(statement.where.operator, TokenKind.AND)
        self.assertIsInstance(statement.where.left, ParenthesizedExpression)
        self.assertIsInstance(statement.where.left.expression, BinaryExpression)
        self.assertEqual(statement.where.left.expression.operator, TokenKind.OR)

    def test_unknown_identifiers_need_no_catalog(self) -> None:
        statement = parse("SELECT missing FROM absent WHERE unknown = 1")

        self.assertEqual(statement.table.name, "absent")
        self.assertEqual(statement.projections[0].name, "missing")

    def test_repeated_terminator_and_multiple_statements_fail(self) -> None:
        for sql in (
            "SELECT * FROM users;;",
            "SELECT * FROM users; DELETE FROM users",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)
                self.assertTrue(raised.exception.expected)

    def test_incomplete_and_unsupported_top_level_statements_fail(self) -> None:
        for sql in ("SELECT", "ALTER TABLE users"):
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)
                self.assertTrue(raised.exception.message)


class DdlParserTests(unittest.TestCase):
    def test_create_table_preserves_all_supported_types_and_constraints(self) -> None:
        statement = parse(
            "CREATE TABLE users ("
            "id INT PRIMARY KEY, score FLOAT UNIQUE, name TEXT NOT NULL, active BOOL"
            ")"
        )

        self.assertIsInstance(statement, CreateTableStatement)
        self.assertEqual(statement.table.name, "users")
        self.assertEqual(
            [column.type_name for column in statement.columns],
            [TokenKind.INT, TokenKind.FLOAT, TokenKind.TEXT, TokenKind.BOOL],
        )
        self.assertEqual(
            statement.columns[0].constraints, ((TokenKind.PRIMARY, TokenKind.KEY),)
        )
        self.assertEqual(statement.columns[1].constraints, ((TokenKind.UNIQUE,),))
        self.assertEqual(
            statement.columns[2].constraints, ((TokenKind.NOT, TokenKind.NULL),)
        )

    def test_drop_table_is_syntax_only(self) -> None:
        statement = parse("dRoP tAbLe users;")

        self.assertIsInstance(statement, DropTableStatement)
        self.assertEqual(statement.table.name, "users")

    def test_create_table_rejects_missing_parts_and_unsupported_type_spelling(self) -> None:
        for sql in (
            "CREATE TABLE",
            "CREATE TABLE users ()",
            "CREATE TABLE users (id)",
            "CREATE TABLE users (id VARCHAR)",
            "CREATE TABLE users (id INT PRIMARY)",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)

    def test_duplicate_constraints_are_retained_without_catalog_validation(self) -> None:
        statement = parse("CREATE TABLE users (id INT UNIQUE UNIQUE)")

        self.assertEqual(
            statement.columns[0].constraints,
            ((TokenKind.UNIQUE,), (TokenKind.UNIQUE,)),
        )


class DmlParserTests(unittest.TestCase):
    def test_insert_with_and_without_columns_preserves_order(self) -> None:
        explicit = parse("INSERT INTO users (id, name) VALUES (1, 'Ada')")
        implicit = parse("INSERT INTO users VALUES (1, 'Ada')")

        self.assertIsInstance(explicit, InsertStatement)
        self.assertEqual([column.name for column in explicit.columns], ["id", "name"])
        self.assertEqual([value.value for value in explicit.values], [1, "Ada"])
        self.assertIsNone(implicit.columns)

    def test_insert_does_not_validate_column_value_arity(self) -> None:
        statement = parse("INSERT INTO users (id, name) VALUES (1)")

        self.assertEqual(len(statement.columns), 2)
        self.assertEqual(len(statement.values), 1)

    def test_select_projection_table_and_optional_filter_are_preserved(self) -> None:
        statement = parse("SELECT id, name FROM users WHERE active = TRUE")

        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual([projection.name for projection in statement.projections], ["id", "name"])
        self.assertEqual(statement.table.name, "users")
        self.assertIsInstance(statement.where, BinaryExpression)

    def test_select_all_columns_and_absent_filter_are_explicit(self) -> None:
        statement = parse("SELECT * FROM users")

        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual(len(statement.projections), 1)
        self.assertIsInstance(statement.projections[0], AllColumns)
        self.assertEqual(
            statement.projections[0].span,
            SourceSpan(SourcePosition(7, 1, 8), SourcePosition(8, 1, 9)),
        )
        self.assertEqual(statement.table.name, "users")
        self.assertIsNone(statement.where)

    def test_update_preserves_assignment_order_and_filter(self) -> None:
        statement = parse("UPDATE users SET name = 'Ada', active = TRUE WHERE id = 1")

        self.assertIsInstance(statement, UpdateStatement)
        self.assertEqual([item.column.name for item in statement.assignments], ["name", "active"])
        self.assertEqual([item.value.value for item in statement.assignments], ["Ada", True])
        self.assertIsInstance(statement.where, BinaryExpression)

    def test_delete_preserves_absent_and_present_filters(self) -> None:
        unfiltered = parse("DELETE FROM users")
        filtered = parse("DELETE FROM users WHERE id = 1")

        self.assertIsInstance(unfiltered, DeleteStatement)
        self.assertIsNone(unfiltered.where)
        self.assertIsInstance(filtered.where, BinaryExpression)

    def test_malformed_dml_statements_are_rejected(self) -> None:
        for sql in (
            "INSERT users VALUES (1)",
            "INSERT INTO users VALUES ()",
            "SELECT FROM users",
            "UPDATE users SET WHERE id = 1",
            "DELETE users",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)

    def test_out_of_scope_clauses_and_aliases_are_rejected(self) -> None:
        cases = {
            "SELECT users.id FROM users": DiagnosticCategory.LEXICAL,
            "SELECT id AS alias FROM users": DiagnosticCategory.SYNTAX,
            "SELECT id FROM users alias": DiagnosticCategory.SYNTAX,
            "ALTER TABLE users": DiagnosticCategory.SYNTAX,
        }
        for sql, category in cases.items():
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, category)


class TransactionParserTests(unittest.TestCase):
    def test_transaction_statements_are_distinct_syntax_only_nodes(self) -> None:
        statements = {
            "BEGIN": BeginStatement,
            "COMMIT;": CommitStatement,
            "ROLLBACK": RollbackStatement,
        }

        for sql, node_type in statements.items():
            with self.subTest(sql=sql):
                statement = parse(sql)
                self.assertIsInstance(statement, node_type)

    def test_transaction_statements_reject_extra_syntax(self) -> None:
        for sql in ("BEGIN NOW", "COMMIT WORK", "ROLLBACK; ;"):
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)

    def test_all_transaction_statements_are_side_effect_free_in_empty_environment(self) -> None:
        import sys

        previous_directory = os.getcwd()
        transaction_was_loaded = "tinydb.transaction" in sys.modules
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                before_modules = set(sys.modules)
                for sql, node_type in (
                    ("BEGIN", BeginStatement),
                    ("COMMIT", CommitStatement),
                    ("ROLLBACK", RollbackStatement),
                ):
                    with self.subTest(sql=sql):
                        before_files = set(os.listdir(directory))
                        statement = parse(sql)
                        self.assertIsInstance(statement, node_type)
                        self.assertEqual(set(os.listdir(directory)), before_files)
                self.assertEqual(set(sys.modules), before_modules)
                self.assertEqual(
                    "tinydb.transaction" in sys.modules, transaction_was_loaded
                )
            finally:
                os.chdir(previous_directory)


class QueryParserExtensionsTests(unittest.TestCase):
    def test_select_with_all_tail_clauses_records_every_clause(self) -> None:
        sql = (
            "SELECT id, COUNT(*) FROM t WHERE id > 0 "
            "GROUP BY id ORDER BY id DESC LIMIT 5 OFFSET 2"
        )
        statement = parse(sql)

        self.assertIsInstance(statement, SelectStatement)
        self.assertEqual(
            [type(projection).__name__ for projection in statement.projections],
            ["Identifier", "CountStar"],
        )
        self.assertEqual(statement.group_by[0].name, "id")
        self.assertEqual(statement.order_by[0].expression.name, "id")
        self.assertEqual(statement.order_by[0].direction, "DESC")
        self.assertEqual(statement.limit, 5)
        self.assertEqual(statement.offset, 2)
        self.assertIsInstance(statement.where, BinaryExpression)

    def test_select_without_any_tail_clause_has_default_fields(self) -> None:
        statement = parse("SELECT * FROM t")

        self.assertEqual(statement.group_by, ())
        self.assertEqual(statement.order_by, ())
        self.assertIsNone(statement.limit)
        self.assertIsNone(statement.offset)

    def test_select_group_by_accepts_multiple_columns(self) -> None:
        statement = parse(
            "SELECT dept, COUNT(*) FROM t GROUP BY dept, region"
        )
        self.assertEqual(
            [column.name for column in statement.group_by], ["dept", "region"]
        )

    def test_select_order_by_accepts_asc_and_desc(self) -> None:
        asc = parse("SELECT * FROM t ORDER BY id ASC")
        desc = parse("SELECT * FROM t ORDER BY id DESC")
        implicit = parse("SELECT * FROM t ORDER BY id")

        self.assertEqual(asc.order_by[0].direction, "ASC")
        self.assertEqual(desc.order_by[0].direction, "DESC")
        self.assertEqual(implicit.order_by[0].direction, "ASC")

    def test_select_order_by_accepts_multiple_keys(self) -> None:
        statement = parse("SELECT * FROM t ORDER BY id ASC, name DESC")
        self.assertEqual(
            [item.expression.name for item in statement.order_by], ["id", "name"]
        )
        self.assertEqual(
            [item.direction for item in statement.order_by], ["ASC", "DESC"]
        )

    def test_select_limit_accepts_zero(self) -> None:
        statement = parse("SELECT * FROM t LIMIT 0")
        self.assertEqual(statement.limit, 0)

    def test_aggregate_functions_produce_correct_ast_shapes(self) -> None:
        count_star = parse("SELECT COUNT(*) FROM t GROUP BY id")
        count_expr = parse("SELECT COUNT(amount) FROM t GROUP BY id")
        sum_expr = parse("SELECT SUM(amount) FROM t GROUP BY id")
        avg_expr = parse("SELECT AVG(score) FROM t GROUP BY id")

        self.assertIsInstance(count_star.projections[0], CountStar)
        self.assertIsInstance(count_expr.projections[0], AggregateFunction)
        self.assertEqual(count_expr.projections[0].name, "COUNT")
        self.assertEqual(count_expr.projections[0].argument.name, "amount")
        self.assertFalse(count_expr.projections[0].is_star)
        self.assertEqual(sum_expr.projections[0].name, "SUM")
        self.assertEqual(avg_expr.projections[0].name, "AVG")
        self.assertEqual(avg_expr.projections[0].argument.name, "score")

    def test_aggregate_without_group_by_is_rejected(self) -> None:
        cases = (
            "SELECT COUNT(*) FROM t",
            "SELECT COUNT(id) FROM t",
            "SELECT SUM(amount) FROM t",
            "SELECT AVG(score) FROM t",
        )
        for sql in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)
                self.assertTrue(raised.exception.expected)

    def test_aggregate_in_where_is_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic) as raised:
            parse("SELECT * FROM t WHERE COUNT(*) > 0")
        self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)

    def test_aggregate_in_order_by_is_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic) as raised:
            parse("SELECT id, COUNT(*) FROM t GROUP BY id ORDER BY COUNT(*)")
        self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)

    def test_limit_rejects_negative_decimal_and_non_numeric_literals(self) -> None:
        cases = (
            ("SELECT * FROM t LIMIT -1", "EOF", "-1"),
            ("SELECT * FROM t LIMIT 1.5", "1.5", "1.5"),
            ("SELECT * FROM t OFFSET 'x'", "'x'", "'x'"),
        )
        for sql, _actual_unused, target_text in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)
                self.assertIn("LIMIT", raised.exception.message) or self.assertIn(
                    "OFFSET", raised.exception.message
                )

    def test_offset_accepts_zero(self) -> None:
        statement = parse("SELECT * FROM t OFFSET 0")
        self.assertEqual(statement.offset, 0)

    def test_join_union_having_distinct_aliases_subquery_are_rejected(self) -> None:
        cases = (
            ("SELECT * FROM a JOIN b ON a.id = b.id", DiagnosticCategory.LEXICAL),
            ("SELECT * FROM a UNION SELECT * FROM b", DiagnosticCategory.SYNTAX),
            ("SELECT dept, COUNT(*) FROM t GROUP BY dept HAVING COUNT(*) > 0", DiagnosticCategory.SYNTAX),
            ("SELECT DISTINCT id FROM t", DiagnosticCategory.SYNTAX),
            ("SELECT id AS alias FROM t", DiagnosticCategory.SYNTAX),
            ("SELECT id FROM t alias", DiagnosticCategory.SYNTAX),
            ("SELECT * FROM (SELECT id FROM t)", DiagnosticCategory.SYNTAX),
        )
        for sql, expected_category in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(SQLDiagnostic) as raised:
                    parse(sql)
                self.assertEqual(raised.exception.category, expected_category)

    def test_update_with_and_without_where_still_parse(self) -> None:
        without_where = parse("UPDATE t SET name = 'x'")
        with_where = parse("UPDATE t SET name = 'x' WHERE id = 1")

        self.assertIsNone(without_where.where)
        self.assertIsInstance(with_where.where, BinaryExpression)

    def test_update_where_expression_precedence_is_preserved(self) -> None:
        """UPDATE WHERE 'id = 1 OR id = 2' must group the OR at the top
        level (BinaryExpression with operator OR) so the executor
        receives the AST as documented. Covers the
        "UPDATE WHERE expression precedence is preserved" scenario in
        query-parser-extensions spec.
        """
        statement = parse("UPDATE t SET name = 'x' WHERE id = 1 OR id = 2")

        where = statement.where
        self.assertIsInstance(where, BinaryExpression)
        self.assertEqual(where.operator, TokenKind.OR)
        # AND binds tighter than OR, so the operands must be the two
        # equality BinaryExpressions, not a top-level AND.
        self.assertIsInstance(where.left, BinaryExpression)
        self.assertEqual(where.left.operator, TokenKind.EQUAL)
        self.assertIsInstance(where.right, BinaryExpression)
        self.assertEqual(where.right.operator, TokenKind.EQUAL)

    def test_delete_with_and_without_where_still_parse(self) -> None:
        without_where = parse("DELETE FROM t")
        with_where = parse("DELETE FROM t WHERE id = 1")

        self.assertIsNone(without_where.where)
        self.assertIsInstance(with_where.where, BinaryExpression)

    def test_where_keyword_inside_select_tail_is_not_consumed(self) -> None:
        with self.assertRaises(SQLDiagnostic) as raised:
            parse("SELECT * FROM t WHERE")
        self.assertEqual(raised.exception.category, DiagnosticCategory.SYNTAX)


class ParserIsolationTests(unittest.TestCase):
    def test_parser_types_are_not_package_root_exports(self) -> None:
        import tinydb

        for name in ("Token", "TokenKind", "SourceSpan", "SQLDiagnostic", "parse"):
            with self.subTest(name=name):
                self.assertNotIn(name, tinydb.__all__)
                self.assertFalse(hasattr(tinydb, name))

    def test_query_extension_ast_nodes_are_not_package_root_exports(self) -> None:
        import tinydb

        for name in ("CountStar", "AggregateFunction", "OrderByItem"):
            with self.subTest(name=name):
                self.assertNotIn(name, tinydb.__all__)
                self.assertFalse(hasattr(tinydb, name))

    def test_parsing_in_empty_directory_has_no_filesystem_side_effect(self) -> None:
        previous_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                statement = parse("SELECT * FROM users")
                self.assertIsInstance(statement, SelectStatement)
                self.assertEqual(os.listdir(directory), [])
            finally:
                os.chdir(previous_directory)

    def test_database_execute_on_unopened_instance_rejects_with_storage_error(
        self,
    ) -> None:
        from tinydb import Database, StorageError

        with self.assertRaises(StorageError) as raised:
            Database().execute("SELECT * FROM users WHERE id = 1")
        self.assertIn("not opened", str(raised.exception).lower())


if __name__ == "__main__":
    unittest.main()
