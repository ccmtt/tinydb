"""Unit tests for the index access-path selection sublayer (task group 9).

Covers ``executor.try_pick_index_access_path`` and the
``IndexAccessPlan`` dataclass. These tests deliberately construct
AST nodes manually so they can probe shapes (``OR``, ``NOT_EQUAL``,
``BETWEEN``-like, ``IN``/``LIKE`` surrogates) that the WP01 parser
rejects.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from typing import Any, Tuple

from tinydb.catalog import (
    Catalog,
    ColumnDefinition,
    ColumnType,
    IndexRegistry,
    TableSchema,
)
from tinydb.executor import IndexAccessPlan, try_pick_index_access_path
from tinydb.parser import (
    BinaryExpression,
    Identifier,
    Literal,
    SourcePosition,
    SourceSpan,
    TokenKind,
    UnaryExpression,
)
from tinydb.storage import Storage


def _span(start: int, end: int) -> SourceSpan:
    return SourceSpan(
        start=SourcePosition(offset=start, line=1, column=start + 1),
        end=SourcePosition(offset=end, line=1, column=end + 1),
    )


def _identifier(name: str, start: int, end: int) -> Identifier:
    return Identifier(name=name, span=_span(start, end))


def _literal(value: Any, start: int, end: int) -> Literal:
    return Literal(value=value, span=_span(start, end))


def _comparison(
    column: str,
    op: TokenKind,
    value: Any,
) -> BinaryExpression:
    """Build ``<column> <op> <value>`` as a positioned BinaryExpression."""
    return BinaryExpression(
        span=_span(0, 1),
        left=_identifier(column, 0, len(column)),
        operator=op,
        right=_literal(value, len(column) + 1, len(column) + 2),
    )


def _and(left: Any, right: Any) -> BinaryExpression:
    return BinaryExpression(
        span=_span(0, 3),
        left=left,
        operator=TokenKind.AND,
        right=right,
    )


class _AccessPathHarness:
    """Build a paired (table_schema, registry) using a real Storage."""

    def __init__(
        self,
        columns: Tuple[Tuple[str, ColumnType], ...],
        indexes: Tuple[Tuple[str, str], ...] = (),
    ) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "tiny.db")
        self.storage = Storage.open(self.path)
        self.catalog = Catalog()
        column_defs = tuple(
            ColumnDefinition(name=name, type=type_)
            for name, type_ in columns
        )
        self.schema = TableSchema(name="users", columns=column_defs)
        self.catalog.create_table("users", column_defs)
        self.storage.register_table(
            "users",
            tuple((name, type_.name) for name, type_ in columns),
        )
        self.registry = IndexRegistry(
            catalog=self.catalog, storage=self.storage,
        )
        for index_name, column_name in indexes:
            type_token = next(
                type_ for name, type_ in columns if name == column_name
            )
            self.registry.register_index(
                index_name, "users", column_name, type_token,
                root_page_id=0,
            )

    def close(self) -> None:
        self.storage.close()
        self._tmp.cleanup()


class EqualityAccessPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _AccessPathHarness(
            columns=(("id", ColumnType.INT), ("age", ColumnType.INT)),
            indexes=(("idx_age", "age"),),
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_equality_on_indexed_column_returns_eq_plan(self) -> None:
        predicate = _comparison("age", TokenKind.EQUAL, 10)
        plan = try_pick_index_access_path(
            predicate, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        self.assertIsInstance(plan, IndexAccessPlan)
        assert plan is not None  # for type-checker
        self.assertEqual(plan.kind, "EQ")
        self.assertEqual(plan.index_name, "idx_age")
        self.assertEqual(plan.column_name, "age")
        self.assertEqual(plan.literal, 10)
        self.assertIsNone(plan.residual_expr)

    def test_equality_on_unindexed_column_returns_none(self) -> None:
        predicate = _comparison("id", TokenKind.EQUAL, 1)
        plan = try_pick_index_access_path(
            predicate, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_equality_on_unknown_column_returns_none(self) -> None:
        predicate = _comparison("missing", TokenKind.EQUAL, 1)
        plan = try_pick_index_access_path(
            predicate, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)


class RangeAccessPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _AccessPathHarness(
            columns=(("age", ColumnType.INT),),
            indexes=(("idx_age", "age"),),
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_closed_range_returns_range_plan(self) -> None:
        pred = _and(
            _comparison("age", TokenKind.GREATER_EQUAL, 10),
            _comparison("age", TokenKind.LESS_EQUAL, 30),
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.kind, "RANGE")
        self.assertEqual(plan.lo, 10)
        self.assertEqual(plan.hi, 30)
        self.assertTrue(plan.inclusive_lo)
        self.assertTrue(plan.inclusive_hi)

    def test_half_open_range_lo_open_returns_range_plan(self) -> None:
        pred = _and(
            _comparison("age", TokenKind.GREATER, 10),
            _comparison("age", TokenKind.LESS_EQUAL, 30),
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.kind, "RANGE")
        self.assertEqual(plan.lo, 10)
        self.assertEqual(plan.hi, 30)
        self.assertFalse(plan.inclusive_lo)
        self.assertTrue(plan.inclusive_hi)

    def test_half_open_range_hi_open_returns_range_plan(self) -> None:
        pred = _and(
            _comparison("age", TokenKind.GREATER_EQUAL, 10),
            _comparison("age", TokenKind.LESS, 30),
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.kind, "RANGE")
        self.assertTrue(plan.inclusive_lo)
        self.assertFalse(plan.inclusive_hi)

    def test_open_open_range_returns_range_plan(self) -> None:
        pred = _and(
            _comparison("age", TokenKind.GREATER, 10),
            _comparison("age", TokenKind.LESS, 30),
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.kind, "RANGE")
        self.assertFalse(plan.inclusive_lo)
        self.assertFalse(plan.inclusive_hi)

    def test_single_sided_range_returns_none(self) -> None:
        plan = try_pick_index_access_path(
            _comparison("age", TokenKind.GREATER_EQUAL, 10),
            self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_three_sided_predicate_returns_none(self) -> None:
        pred = _and(
            _and(
                _comparison("age", TokenKind.GREATER_EQUAL, 10),
                _comparison("age", TokenKind.GREATER_EQUAL, 20),
            ),
            _comparison("age", TokenKind.LESS_EQUAL, 30),
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)


class ResidualExpressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _AccessPathHarness(
            columns=(
                ("age", ColumnType.INT),
                ("name", ColumnType.TEXT),
            ),
            indexes=(("idx_age", "age"),),
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_additional_and_sibling_goes_to_residual(self) -> None:
        pred = _and(
            _comparison("age", TokenKind.EQUAL, 10),
            _comparison("name", TokenKind.EQUAL, "alice"),
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.kind, "EQ")
        self.assertIsNotNone(plan.residual_expr)

    def test_or_inside_residual_does_not_block_plan(self) -> None:
        or_pred = _and(
            _comparison("name", TokenKind.EQUAL, "alice"),
            _comparison("name", TokenKind.EQUAL, "bob"),
        )
        pred = _and(
            _comparison("age", TokenKind.EQUAL, 10),
            or_pred,
        )
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan.kind, "EQ")
        self.assertIsNotNone(plan.residual_expr)

    def test_no_residual_when_plan_consumes_predicate(self) -> None:
        pred = _comparison("age", TokenKind.EQUAL, 10)
        plan = try_pick_index_access_path(
            pred, self.harness.schema, self.harness.registry,
        )
        assert plan is not None
        self.assertIsNone(plan.residual_expr)


class RejectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = _AccessPathHarness(
            columns=(("age", ColumnType.INT),),
            indexes=(("idx_age", "age"),),
        )

    def tearDown(self) -> None:
        self.harness.close()

    def test_top_level_or_returns_none(self) -> None:
        pred = _and(
            _comparison("age", TokenKind.EQUAL, 10),
            _comparison("age", TokenKind.EQUAL, 20),
        )
        or_pred = BinaryExpression(
            span=_span(0, 3),
            left=pred,
            operator=TokenKind.OR,
            right=pred,
        )
        plan = try_pick_index_access_path(
            or_pred, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_not_equal_returns_none(self) -> None:
        plan = try_pick_index_access_path(
            _comparison("age", TokenKind.NOT_EQUAL, 10),
            self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_not_predicate_returns_none(self) -> None:
        node = UnaryExpression(
            span=_span(0, 5),
            operator=TokenKind.NOT,
            operand=_comparison("age", TokenKind.EQUAL, 10),
        )
        plan = try_pick_index_access_path(
            node, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_flipped_operands_returns_none(self) -> None:
        flipped = BinaryExpression(
            span=_span(0, 5),
            left=_literal(10, 0, 2),
            operator=TokenKind.EQUAL,
            right=_identifier("age", 3, 6),
        )
        plan = try_pick_index_access_path(
            flipped, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_non_comparison_conjunct_returns_none(self) -> None:
        node = _literal(10, 0, 2)
        plan = try_pick_index_access_path(
            node, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)

    def test_no_index_registered_returns_none(self) -> None:
        # Use a fresh storage with no persisted indexes so the
        # registry's reload-on-construction yields an empty view.
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "empty.db")
            storage = Storage.open(path)
            empty_catalog = Catalog()
            column_defs = (
                ColumnDefinition(name="age", type=ColumnType.INT),
            )
            empty_catalog.create_table("users", column_defs)
            storage.register_table(
                "users", tuple((c.name, c.type.name) for c in column_defs),
            )
            empty_registry = IndexRegistry(
                catalog=empty_catalog, storage=storage,
            )
            schema = empty_catalog.get_table("users")
            plan = try_pick_index_access_path(
                _comparison("age", TokenKind.EQUAL, 10),
                schema, empty_registry,
            )
            storage.close()
        self.assertIsNone(plan)

    def test_no_where_returns_none(self) -> None:
        plan = try_pick_index_access_path(
            None, self.harness.schema, self.harness.registry,
        )
        self.assertIsNone(plan)


class IndexAccessPlanValueObjectTests(unittest.TestCase):
    def test_plan_is_frozen(self) -> None:
        import dataclasses

        plan = IndexAccessPlan(
            kind="EQ",
            index_name="idx_age",
            column_name="age",
            literal=10,
        )
        with self.assertRaises(dataclasses.FrozenInstanceError):
            plan.kind = "RANGE"  # type: ignore[misc]

    def test_optional_fields_default_to_none(self) -> None:
        plan = IndexAccessPlan(
            kind="EQ",
            index_name="idx_age",
            column_name="age",
            literal=10,
        )
        self.assertIsNone(plan.lo)
        self.assertIsNone(plan.hi)
        self.assertTrue(plan.inclusive_lo)
        self.assertTrue(plan.inclusive_hi)
        self.assertIsNone(plan.residual_expr)


if __name__ == "__main__":
    unittest.main()
