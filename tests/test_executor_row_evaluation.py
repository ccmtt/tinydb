"""Tests for the executor row-evaluation sublayer.

Covers Group 5 of the wp04 change.

Exercises ``evaluate_where``, ``evaluate_expression``,
``aggregate_group``, and ``compare_values_for_order`` with each
comparison operator on every supported column type, NULL semantics, AND
/ OR / NOT type-mismatch paths, aggregate semantics, and empty-group
failures.
"""

from __future__ import annotations

import unittest

from tinydb.catalog import ColumnType, TableSchema, ColumnDefinition as CatalogColumnDefinition
from tinydb.executor import (
    AggregateEmptyGroupError,
    AggregateTypeError,
    WhereEvaluationError,
    aggregate_group,
    compare_values_for_order,
    evaluate_expression,
    evaluate_where,
)
from tinydb.parser import (
    AggregateFunction,
    BinaryExpression,
    CountStar,
    Identifier,
    Literal,
    ParenthesizedExpression,
    SourcePosition,
    SourceSpan,
    TokenKind,
    UnaryExpression,
)


def _span() -> SourceSpan:
    return SourceSpan.point(SourcePosition(offset=0, line=1, column=1))


def _identifier(name: str) -> Identifier:
    return Identifier(span=_span(), name=name)


def _literal(value):
    return Literal(span=_span(), value=value)


def _binary(left, op: TokenKind, right) -> BinaryExpression:
    return BinaryExpression(span=_span(), left=left, operator=op, right=right)


def _unary(op: TokenKind, operand) -> UnaryExpression:
    return UnaryExpression(span=_span(), operator=op, operand=operand)


def _paren(expression) -> ParenthesizedExpression:
    return ParenthesizedExpression(span=_span(), expression=expression)


def _schema(*columns: CatalogColumnDefinition) -> TableSchema:
    return TableSchema(name="t", columns=tuple(columns))


def _col(name: str, type_: ColumnType) -> CatalogColumnDefinition:
    return CatalogColumnDefinition(name=name, type=type_)


class EvaluateWhereTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = _schema(
            _col("id", ColumnType.INT),
            _col("score", ColumnType.FLOAT),
            _col("name", ColumnType.TEXT),
            _col("active", ColumnType.BOOL),
        )

    def test_none_where_returns_true(self) -> None:
        self.assertTrue(evaluate_where(None, (1, 1.0, "a", True), self.schema))

    def test_literal_where_raises(self) -> None:
        with self.assertRaises(WhereEvaluationError):
            evaluate_where(_literal(1), (1, 1.0, "a", True), self.schema)

    def test_where_evaluates_int_comparisons(self) -> None:
        cases = (
            (TokenKind.EQUAL, 1, True),
            (TokenKind.EQUAL, 2, False),
            (TokenKind.NOT_EQUAL, 2, True),
            (TokenKind.LESS, 2, True),
            (TokenKind.LESS_EQUAL, 1, True),
            (TokenKind.GREATER, 0, True),
            (TokenKind.GREATER_EQUAL, 1, True),
        )
        for op, right_value, expected in cases:
            with self.subTest(op=op, right_value=right_value):
                where = _binary(_identifier("id"), op, _literal(right_value))
                self.assertEqual(
                    evaluate_where(where, (1, 1.0, "a", True), self.schema), expected
                )

    def test_where_evaluates_float_comparisons(self) -> None:
        where = _binary(_identifier("score"), TokenKind.GREATER, _literal(0.5))
        self.assertTrue(evaluate_where(where, (1, 1.0, "a", True), self.schema))
        self.assertFalse(evaluate_where(where, (1, 0.4, "a", True), self.schema))

    def test_where_evaluates_text_comparisons(self) -> None:
        where = _binary(_identifier("name"), TokenKind.EQUAL, _literal("alice"))
        self.assertTrue(evaluate_where(where, (1, 1.0, "alice", True), self.schema))
        self.assertFalse(evaluate_where(where, (1, 1.0, "bob", True), self.schema))

    def test_where_evaluates_bool_comparisons(self) -> None:
        where = _binary(_identifier("active"), TokenKind.EQUAL, _literal(True))
        self.assertTrue(evaluate_where(where, (1, 1.0, "a", True), self.schema))
        self.assertFalse(evaluate_where(where, (1, 1.0, "a", False), self.schema))

    def test_where_null_comparison_returns_false(self) -> None:
        where = _binary(_identifier("id"), TokenKind.EQUAL, _literal(1))
        self.assertFalse(evaluate_where(where, (None, 1.0, "a", True), self.schema))

    def test_where_type_mismatch_raises(self) -> None:
        where = _binary(_identifier("id"), TokenKind.EQUAL, _literal("a"))
        with self.assertRaises(WhereEvaluationError):
            evaluate_where(where, (1, 1.0, "a", True), self.schema)

    def test_where_unknown_identifier_raises(self) -> None:
        where = _binary(_identifier("ghost"), TokenKind.EQUAL, _literal(1))
        with self.assertRaises(WhereEvaluationError):
            evaluate_where(where, (1, 1.0, "a", True), self.schema)

    def test_where_and_operands_must_be_bool(self) -> None:
        where = _binary(_identifier("id"), TokenKind.AND, _literal(1))
        with self.assertRaises(WhereEvaluationError):
            evaluate_where(where, (1, 1.0, "a", True), self.schema)

    def test_where_or_operands_must_be_bool(self) -> None:
        where = _binary(_identifier("id"), TokenKind.OR, _literal(True))
        with self.assertRaises(WhereEvaluationError):
            evaluate_where(where, (1, 1.0, "a", True), self.schema)

    def test_where_not_operands_must_be_bool(self) -> None:
        where = _unary(TokenKind.NOT, _identifier("id"))
        with self.assertRaises(WhereEvaluationError):
            evaluate_where(where, (1, 1.0, "a", True), self.schema)

    def test_where_and_or_not_logical_evaluation(self) -> None:
        true_lit = _literal(True)
        false_lit = _literal(False)
        and_expr = _binary(true_lit, TokenKind.AND, false_lit)
        or_expr = _binary(true_lit, TokenKind.OR, false_lit)
        not_expr = _unary(TokenKind.NOT, false_lit)
        for expr, expected in ((and_expr, False), (or_expr, True), (not_expr, True)):
            with self.subTest(expr=type(expr).__name__):
                self.assertEqual(
                    evaluate_where(expr, (1, 1.0, "a", True), self.schema), expected
                )

    def test_where_parenthesized_expression(self) -> None:
        true_lit = _literal(True)
        false_lit = _literal(False)
        inner = _binary(true_lit, TokenKind.OR, false_lit)
        parenthesized = _paren(inner)
        outer_and = _binary(parenthesized, TokenKind.AND, _literal(True))
        self.assertTrue(
            evaluate_where(outer_and, (1, 1.0, "a", True), self.schema)
        )

    def test_evaluate_expression_with_aggregates_disallowed(self) -> None:
        count_star = CountStar(span=_span())
        with self.assertRaises(WhereEvaluationError):
            evaluate_expression(count_star, (1,), self.schema, allow_aggregates=False)

    def test_evaluate_expression_returns_python_value(self) -> None:
        result = evaluate_expression(_literal(42), (), self.schema, allow_aggregates=True)
        self.assertEqual(result, 42)


class AggregateGroupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = _schema(
            _col("id", ColumnType.INT),
            _col("amount", ColumnType.FLOAT),
            _col("name", ColumnType.TEXT),
            _col("dept", ColumnType.TEXT),
        )

    def test_count_star_returns_group_size(self) -> None:
        rows = [
            (1, 1.0, "a", "x"),
            (2, 2.0, "b", "x"),
            (3, 3.0, "c", "y"),
        ]
        keys = (_identifier("dept"),)
        aggregates = (CountStar(span=_span()),)
        result = aggregate_group(rows, keys, self.schema, aggregates, ("COUNT(*)",))
        self.assertEqual(len(result), 2)
        key_to_count = {group_keys[0]: group_aggs[0] for group_keys, group_aggs in result}
        self.assertEqual(key_to_count["x"], 2)
        self.assertEqual(key_to_count["y"], 1)

    def test_count_expr_excludes_none(self) -> None:
        rows = [
            (1, 1.0, "a", "x"),
            (None, 2.0, "b", "x"),
            (3, None, "c", "x"),
        ]
        keys = (_identifier("dept"),)
        arg = _identifier("amount")
        aggregates = (
            AggregateFunction(
                span=_span(), name="COUNT", argument=arg, is_star=False
            ),
        )
        result = aggregate_group(rows, keys, self.schema, aggregates, ("COUNT(amount)",))
        # Single group with keys ("x",) — one None excluded.
        self.assertEqual(result[0][1][0], 2)

    def test_sum_int_column(self) -> None:
        rows = [
            (1, 1.0, "a", "x"),
            (2, 2.0, "b", "x"),
            (3, 3.0, "c", "x"),
        ]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="SUM",
                argument=_identifier("id"),
                is_star=False,
            ),
        )
        result = aggregate_group(rows, (), self.schema, aggregates, ("SUM(id)",))
        self.assertEqual(result[0][1][0], 6)

    def test_avg_int_column(self) -> None:
        rows = [
            (2, 1.0, "a", "x"),
            (4, 2.0, "b", "x"),
        ]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="AVG",
                argument=_identifier("id"),
                is_star=False,
            ),
        )
        result = aggregate_group(rows, (), self.schema, aggregates, ("AVG(id)",))
        self.assertEqual(result[0][1][0], 3)

    def test_sum_float_column(self) -> None:
        rows = [
            (1, 1.5, "a", "x"),
            (2, 2.5, "b", "x"),
        ]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="SUM",
                argument=_identifier("amount"),
                is_star=False,
            ),
        )
        result = aggregate_group(rows, (), self.schema, aggregates, ("SUM(amount)",))
        self.assertEqual(result[0][1][0], 4.0)

    def test_avg_float_column(self) -> None:
        rows = [
            (1, 1.0, "a", "x"),
            (2, 3.0, "b", "x"),
        ]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="AVG",
                argument=_identifier("amount"),
                is_star=False,
            ),
        )
        result = aggregate_group(rows, (), self.schema, aggregates, ("AVG(amount)",))
        self.assertEqual(result[0][1][0], 2.0)

    def test_sum_empty_group_raises(self) -> None:
        rows = [(None, None, "a", "x")]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="SUM",
                argument=_identifier("id"),
                is_star=False,
            ),
        )
        with self.assertRaises(AggregateEmptyGroupError):
            aggregate_group(rows, (), self.schema, aggregates, ("SUM(id)",))

    def test_avg_empty_group_raises(self) -> None:
        rows = [(None, 1.0, "a", "x")]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="AVG",
                argument=_identifier("id"),
                is_star=False,
            ),
        )
        with self.assertRaises(AggregateEmptyGroupError):
            aggregate_group(rows, (), self.schema, aggregates, ("AVG(id)",))

    def test_sum_type_error_on_text_value(self) -> None:
        rows = [
            (1, 1.0, "a", "x"),
            (2, 2.0, "b", "x"),
        ]
        aggregates = (
            AggregateFunction(
                span=_span(),
                name="SUM",
                argument=_identifier("name"),
                is_star=False,
            ),
        )
        with self.assertRaises(AggregateTypeError):
            aggregate_group(rows, (), self.schema, aggregates, ("SUM(name)",))

    def test_aggregate_group_partitioning(self) -> None:
        rows = [
            (1, 1.0, "a", "x"),
            (2, 2.0, "b", "y"),
            (3, 3.0, "c", "x"),
        ]
        aggregates = (CountStar(span=_span()),)
        result = aggregate_group(rows, (_identifier("dept"),), self.schema, aggregates, ("COUNT(*)",))
        key_to_count = {key: aggs[0] for key, aggs in result}
        self.assertEqual(key_to_count[("x",)], 2)
        self.assertEqual(key_to_count[("y",)], 1)


class CompareValuesForOrderTests(unittest.TestCase):
    def test_int_numeric_ordering(self) -> None:
        self.assertEqual(
            compare_values_for_order(1, 2, ColumnType.INT), -1
        )
        self.assertEqual(
            compare_values_for_order(2, 1, ColumnType.INT), 1
        )
        self.assertEqual(
            compare_values_for_order(2, 2, ColumnType.INT), 0
        )

    def test_float_numeric_ordering(self) -> None:
        self.assertEqual(
            compare_values_for_order(1.5, 2.0, ColumnType.FLOAT), -1
        )
        self.assertEqual(
            compare_values_for_order(2.0, 1.5, ColumnType.FLOAT), 1
        )

    def test_text_lexicographic_ordering(self) -> None:
        self.assertEqual(
            compare_values_for_order("a", "b", ColumnType.TEXT), -1
        )
        self.assertEqual(
            compare_values_for_order("b", "a", ColumnType.TEXT), 1
        )
        self.assertEqual(
            compare_values_for_order("a", "a", ColumnType.TEXT), 0
        )

    def test_bool_ordering(self) -> None:
        self.assertEqual(
            compare_values_for_order(False, True, ColumnType.BOOL), -1
        )
        self.assertEqual(
            compare_values_for_order(True, False, ColumnType.BOOL), 1
        )
        self.assertEqual(
            compare_values_for_order(True, True, ColumnType.BOOL), 0
        )

    def test_null_orders_last(self) -> None:
        self.assertEqual(
            compare_values_for_order(None, 1, ColumnType.INT), 1
        )
        self.assertEqual(
            compare_values_for_order(1, None, ColumnType.INT), -1
        )
        self.assertEqual(
            compare_values_for_order(None, None, ColumnType.INT), 0
        )

    def test_type_mismatch_raises(self) -> None:
        with self.assertRaises(WhereEvaluationError):
            compare_values_for_order("a", 1, ColumnType.INT)


if __name__ == "__main__":
    unittest.main()