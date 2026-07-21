"""Executor boundary: coordination of statement execution.

The executor consumes the immutable parser AST and dispatches each
statement to a handler that projects parser nodes into catalog and
storage operations. It does not parse SQL itself, does not call into
the ``cli``, ``transaction``, ``database``, or package-root
boundaries, and exposes no public symbols at the ``tinydb`` package
root.

The supported top-level statements are ``CREATE TABLE``, ``DROP TABLE``,
``CREATE INDEX``, ``DROP INDEX``, ``INSERT``, ``UPDATE``, ``DELETE``,
and ``SELECT``. ``DROP TABLE`` cascades ``DROP INDEX`` for every
index registered against the dropped table. ``UPDATE`` and ``DELETE``
accept an optional ``WHERE`` clause; ``SELECT`` accepts ``WHERE``,
``GROUP BY`` (with ``COUNT(*)``, ``COUNT(expr)``, ``SUM(expr)``,
``AVG(expr)``), ``ORDER BY`` (ASC / DESC), ``LIMIT``, and ``OFFSET``.
``BEGIN``, ``COMMIT``, ``ROLLBACK``, and any unrecognized statement
type are rejected with the internal ``UnsupportedStatementError``
sentinel (inheriting from ``Exception``, not from any public
``TinyDBError``). The ``Database`` composition root translates that
sentinel to the public ``UnsupportedOperationError`` category.

The executor coordinates the catalog's ``IndexRegistry`` and the
``tinydb.index`` ``Index`` class for index DDL. The ``IndexRegistry``
is constructed lazily on each call from the live ``Catalog`` and
``Storage`` so that persisted index state is reloaded from the file
snapshot on every execute; ``Index.build`` and ``Index.drop`` operate
on opaque page bytes through the runtime-injected ``_IndexPageIO``
protocol that ``Storage`` satisfies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Literal, Optional, Tuple

from .catalog import (
    Catalog,
    ColumnConstraint,
    ColumnDefinition,
    ColumnType,
    IndexDefinition,
    IndexRegistry,
    TableSchema,
    UnknownColumnError,
    UnknownTableError,
)
from .errors import InputError
from .index import Index, IndexMaintenanceError, IndexNotFoundError
from .parser import (
    AggregateFunction,
    AllColumns,
    BinaryExpression,
    BeginStatement,
    CommitStatement,
    CountStar,
    CreateIndexStatement,
    CreateTableStatement,
    DeleteStatement,
    DropIndexStatement,
    DropTableStatement,
    Identifier,
    InsertStatement,
    Literal,
    OrderByItem,
    ParenthesizedExpression,
    RollbackStatement,
    SelectStatement,
    Statement,
    TokenKind,
    UnaryExpression,
    UpdateStatement,
)
from .result import QueryResult
from .storage import Storage, deserialize_row, serialize_row


# ---------------------------------------------------------------------------
# Internal transaction-boundary exceptions raised from executor call sites
# ---------------------------------------------------------------------------
#
# The executor imports the internal ``TransactionStateError`` and
# ``TransactionConflictError`` sentinels from ``tinydb.transaction`` so
# that ``Database.execute`` can translate them to the public
# ``StateError`` and ``StorageError`` categories. The import is local
# to the function bodies that need it to keep the module-level import
# set minimal (executor does not pull in the transaction boundary at
# import time; the boundary remains reachable via ``tinydb.transaction``).
def _txn_state_error_import():
    """Return the internal TransactionStateError class.

    The import is performed lazily so the executor module does not
    need a module-level dependency on ``tinydb.transaction``.
    """
    from .transaction import TransactionStateError

    return TransactionStateError


def _txn_conflict_error_import():
    """Return the internal TransactionConflictError class."""
    from .transaction import TransactionConflictError

    return TransactionConflictError


# ---------------------------------------------------------------------------
# Internal unsupported-statement sentinel
# ---------------------------------------------------------------------------


class UnsupportedStatementError(Exception):
    """Internal exception raised when the executor receives an unsupported statement.

    This sentinel inherits from ``Exception`` (not from any
    ``TinyDBError`` subclass) and is intentionally not exported from the
    ``tinydb`` package root. The ``Database`` composition root catches
    this exception and translates it to the public
    ``UnsupportedOperationError`` category.
    """


class WhereEvaluationError(Exception):
    """Internal exception raised when a WHERE expression cannot be evaluated.

    This sentinel inherits from ``Exception`` (not from any
    ``TinyDBError`` subclass) and is intentionally not exported from the
    ``tinydb`` package root. The ``Database`` composition root catches
    this exception and translates it to the public ``ConstraintError``
    category.
    """


class AggregateTypeError(Exception):
    """Internal exception raised when an aggregate encounters a type mismatch.

    This sentinel inherits from ``Exception`` (not from any
    ``TinyDBError`` subclass) and is intentionally not exported from the
    ``tinydb`` package root. The ``Database`` composition root catches
    this exception and translates it to the public ``ConstraintError``
    category.
    """


class AggregateEmptyGroupError(Exception):
    """Internal exception raised when SUM/AVG is computed over an empty group.

    This sentinel inherits from ``Exception`` (not from any
    ``TinyDBError`` subclass) and is intentionally not exported from the
    ``tinydb`` package root. The ``Database`` composition root catches
    this exception and translates it to the public ``ConstraintError``
    category.
    """


# ---------------------------------------------------------------------------
# AST field readers: parser AST → Python-native values
# ---------------------------------------------------------------------------


_TOKEN_KIND_TO_COLUMN_TYPE = {
    TokenKind.INT: ColumnType.INT,
    TokenKind.FLOAT: ColumnType.FLOAT,
    TokenKind.TEXT: ColumnType.TEXT,
    TokenKind.BOOL: ColumnType.BOOL,
}


_TOKEN_KIND_TO_COLUMN_CONSTRAINT = {
    TokenKind.PRIMARY: ColumnConstraint.PRIMARY_KEY,
    TokenKind.KEY: ColumnConstraint.PRIMARY_KEY,
    TokenKind.NOT: ColumnConstraint.NOT_NULL,
    TokenKind.NULL: ColumnConstraint.NOT_NULL,
    TokenKind.UNIQUE: ColumnConstraint.UNIQUE,
}


def _identifier_name(node: Identifier) -> str:
    return node.name


def _column_type_from_token(kind: Any) -> Any:
    """Project a parser column-type token into a ``ColumnType`` enum.

    Unknown token kinds are passed through unchanged so that the
    catalog's ``_validate_column_for_create`` helper is the single
    authority on what counts as a valid column type — the executor
    must not pre-empt that validation with an ``InputError``.
    """
    column_type = _TOKEN_KIND_TO_COLUMN_TYPE.get(kind)
    if column_type is not None:
        return column_type
    return kind


def _column_constraints_from_tokens(
    constraint_groups: Any,
) -> Tuple[Any, ...]:
    """Project parser constraint token groups into ``ColumnConstraint`` enums.

    The parser encodes each ``ColumnDefinition.constraints`` entry as a
    tuple of ``TokenKind`` values. For example ``PRIMARY KEY`` is the
    tuple ``(TokenKind.PRIMARY, TokenKind.KEY)`` and ``NOT NULL`` is
    ``(TokenKind.NOT, TokenKind.NULL)``. Unknown token kinds are
    passed through unchanged so the catalog's validation helper is the
    single authority on what counts as a valid constraint.
    """
    constraints: list = []
    for group in constraint_groups:
        seen: set = set()
        for token in group:
            constraint = _TOKEN_KIND_TO_COLUMN_CONSTRAINT.get(token)
            if constraint is not None:
                if constraint not in seen:
                    seen.add(constraint)
                    constraints.append(constraint)
            else:
                constraints.append(token)
    return tuple(constraints)


def _projection_columns(
    parser_columns: Any,
) -> Tuple[ColumnDefinition, ...]:
    """Project parser column definitions into catalog ``ColumnDefinition``."""
    projected: list = []
    for parser_column in parser_columns:
        name = _identifier_name(parser_column.name)
        column_type = _column_type_from_token(parser_column.type_name)
        constraints = _column_constraints_from_tokens(
            parser_column.constraints
        )
        projected.append(
            ColumnDefinition(
                name=name,
                type=column_type,
                constraints=constraints,
            )
        )
    return tuple(projected)


def _literal_value(node: Any) -> Any:
    """Evaluate a literal expression to a Python-native value.

    ``Identifier`` and ``BinaryExpression`` nodes are rejected because
    the supported DML subset only consumes literal values. NULL is
    represented by a literal ``None`` (the parser never emits a NULL
    literal directly; callers express it through other constructs that
    are not yet supported).
    """
    if isinstance(node, Literal):
        return node.value
    if isinstance(node, ParenthesizedExpression):
        return _literal_value(node.expression)
    if isinstance(node, UnaryExpression):
        operand = _literal_value(node.operand)
        if node.operator.value == "+":
            return +operand
        if node.operator.value == "-":
            return -operand
        raise InputError(
            f"unsupported unary operator in value position: {node.operator.value!r}"
        )
    if isinstance(node, BinaryExpression):
        left = _literal_value(node.left)
        right = _literal_value(node.right)
        op = node.operator.value
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        raise InputError(
            f"unsupported binary operator in value position: {op!r}"
        )
    if isinstance(node, Identifier):
        raise InputError(
            "identifier expressions are not supported as INSERT/UPDATE values"
        )
    raise InputError(f"unsupported expression in value position: {type(node).__name__}")


def _resolve_insert_target_columns(
    schema: TableSchema,
    parser_columns: Any,
) -> Tuple[str, ...]:
    """Project the parser column list into the catalog's column names."""
    if parser_columns is None:
        return tuple(column.name for column in schema.columns)
    return tuple(_identifier_name(column) for column in parser_columns)


def _project_assignments(
    parser_assignments: Any,
) -> Tuple[Tuple[str, Any], ...]:
    """Project parser ``Assignment`` nodes into ``(column_name, value)`` tuples."""
    projected: list = []
    for assignment in parser_assignments:
        column_name = _identifier_name(assignment.column)
        value = _literal_value(assignment.value)
        projected.append((column_name, value))
    return tuple(projected)


# ---------------------------------------------------------------------------
# Storage interaction helpers (read paths used by UPDATE/DELETE)
# ---------------------------------------------------------------------------


def _build_schema_specs(
    schema: TableSchema,
) -> Tuple[Tuple[str, str], ...]:
    """Render a catalog schema as storage ``(name, type_name)`` specs."""
    rendered: list = []
    for column in schema.columns:
        type_name = column.type.name
        if type_name not in {"INT", "FLOAT", "TEXT", "BOOL"}:
            raise InputError(
                f"unsupported storage column type for {column.name!r}: {type_name!r}"
            )
        rendered.append((column.name, type_name))
    return tuple(rendered)


def _deserialize_row_from_storage(
    schema: TableSchema,
    row_bytes: bytes,
) -> Tuple[Any, ...]:
    """Decode a storage row payload into an ordered Python value tuple."""
    specs = _build_schema_specs(schema)
    _rowid, values = deserialize_row(specs, row_bytes)
    return values


def _serialize_row_for_storage(
    schema: TableSchema,
    rowid_placeholder: int,
    values: Tuple[Any, ...],
) -> bytes:
    """Encode an ordered Python value tuple into a storage row payload.

    The rowid argument is a placeholder; the storage layer assigns the
    real rowid when the row is appended.
    """
    specs = _build_schema_specs(schema)
    return serialize_row(rowid_placeholder, specs, values)


# ---------------------------------------------------------------------------
# Row-evaluation sublayer (WHERE expressions, aggregates, ordering)
# ---------------------------------------------------------------------------


def _column_index(schema: TableSchema) -> dict:
    return {column.name: index for index, column in enumerate(schema.columns)}


def _column_type_by_name(schema: TableSchema, name: str) -> Any:
    index = _column_index(schema)
    if name not in index:
        raise WhereEvaluationError(f"unknown column {name!r}")
    return schema.columns[index[name]].type


def _coerce_compare(left: Any, right: Any, column_type: Any) -> Tuple[Any, Any]:
    """Coerce two values for a comparison, returning Python-native values.

    Booleans are not interchangeable with ints even though
    ``isinstance(True, int)`` is True in Python.
    """
    if left is None or right is None:
        return (left, right)
    if column_type is ColumnType.BOOL:
        if not isinstance(left, bool) or not isinstance(right, bool):
            raise WhereEvaluationError(
                "BOOL column comparison requires boolean operands"
            )
        return (left, right)
    if column_type is ColumnType.INT:
        if isinstance(left, bool) or isinstance(right, bool):
            raise WhereEvaluationError(
                "INT column comparison does not accept boolean operands"
            )
        if not isinstance(left, int) or not isinstance(right, int):
            raise WhereEvaluationError(
                "INT column comparison requires integer operands"
            )
        return (left, right)
    if column_type is ColumnType.FLOAT:
        if isinstance(left, bool) or isinstance(right, bool):
            raise WhereEvaluationError(
                "FLOAT column comparison does not accept boolean operands"
            )
        if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
            raise WhereEvaluationError(
                "FLOAT column comparison requires numeric operands"
            )
        return (float(left), float(right))
    if column_type is ColumnType.TEXT:
        if not isinstance(left, str) or not isinstance(right, str):
            raise WhereEvaluationError(
                "TEXT column comparison requires string operands"
            )
        return (left, right)
    raise WhereEvaluationError(
        f"unsupported column type for comparison: {column_type!r}"
    )


def _compare_python(
    left: Any, right: Any, column_type: Any
) -> bool:
    coerced_left, coerced_right = _coerce_compare(left, right, column_type)
    if coerced_left is None or coerced_right is None:
        return False
    if column_type is ColumnType.BOOL:
        if coerced_left is coerced_right:
            return True
        return False
    if column_type is ColumnType.TEXT:
        return coerced_left == coerced_right
    if column_type in (ColumnType.INT, ColumnType.FLOAT):
        return coerced_left == coerced_right
    raise WhereEvaluationError(
        f"unsupported column type for equality: {column_type!r}"
    )


def _ordering_compare(
    left: Any, right: Any, column_type: Any
) -> int:
    """Compare two values for ordering purposes (NULLs last)."""
    if left is None and right is None:
        return 0
    if left is None:
        return 1
    if right is None:
        return -1
    coerced_left, coerced_right = _coerce_compare(left, right, column_type)
    if column_type is ColumnType.TEXT:
        if coerced_left < coerced_right:
            return -1
        if coerced_left > coerced_right:
            return 1
        return 0
    if column_type in (ColumnType.INT, ColumnType.FLOAT):
        if coerced_left < coerced_right:
            return -1
        if coerced_left > coerced_right:
            return 1
        return 0
    if column_type is ColumnType.BOOL:
        if coerced_left == coerced_right:
            return 0
        return -1 if coerced_left is False else 1
    raise WhereEvaluationError(
        f"unsupported column type for ordering: {column_type!r}"
    )


def compare_values_for_order(
    left: Any, right: Any, column_type: Any
) -> int:
    """Compare two values for ``ORDER BY`` purposes with NULLs last."""
    try:
        return _ordering_compare(left, right, column_type)
    except WhereEvaluationError:
        raise
    except Exception as error:
        raise WhereEvaluationError(
            f"type mismatch in ORDER BY comparison: {error}"
        ) from error


def _reverse_value(value: Any, column_type: Any) -> Any:
    """Return a sort key that yields DESC ordering for ASC."""
    if column_type in (ColumnType.INT, ColumnType.FLOAT):
        return -value if not isinstance(value, bool) else value
    if column_type is ColumnType.BOOL:
        return not value
    if column_type is ColumnType.TEXT:
        # Use a string that is reversed-lexicographic-sortable.
        # A simple approach: prepend a high-codepoint prefix for DESC keys.
        return ("\uffff",) + (value,) if value is not None else value
    return value


def _eval_literal_or_identifier(
    expression: Any, row_values: Tuple[Any, ...], schema: TableSchema
) -> Any:
    if isinstance(expression, Literal):
        return expression.value
    if isinstance(expression, Identifier):
        index = _column_index(schema)
        if expression.name not in index:
            raise WhereEvaluationError(
                f"unknown column {expression.name!r}"
            )
        return row_values[index[expression.name]]
    raise WhereEvaluationError(
        f"unsupported expression in value position: {type(expression).__name__}"
    )


def _apply_comparison(
    left: Any, right: Any, op: TokenKind, column_type: Any
) -> bool:
    """Apply a comparison operator to two coerced values."""
    if left is None or right is None:
        return False
    if column_type is ColumnType.TEXT:
        if op is TokenKind.EQUAL:
            return left == right
        if op is TokenKind.NOT_EQUAL:
            return left != right
        if op is TokenKind.LESS:
            return left < right
        if op is TokenKind.LESS_EQUAL:
            return left <= right
        if op is TokenKind.GREATER:
            return left > right
        if op is TokenKind.GREATER_EQUAL:
            return left >= right
    if column_type in (ColumnType.INT, ColumnType.FLOAT):
        if op is TokenKind.EQUAL:
            return left == right
        if op is TokenKind.NOT_EQUAL:
            return left != right
        if op is TokenKind.LESS:
            return left < right
        if op is TokenKind.LESS_EQUAL:
            return left <= right
        if op is TokenKind.GREATER:
            return left > right
        if op is TokenKind.GREATER_EQUAL:
            return left >= right
    if column_type is ColumnType.BOOL:
        if op is TokenKind.EQUAL:
            return left is right
        if op is TokenKind.NOT_EQUAL:
            return left is not right
        return False
    raise WhereEvaluationError(
        f"unsupported column type for comparison: {column_type!r}"
    )


def _eval_comparison(
    left: Any,
    op: TokenKind,
    right: Any,
    row_values: Tuple[Any, ...],
    schema: TableSchema,
) -> bool:
    column_type: Any
    if isinstance(left, Identifier) and isinstance(right, Identifier):
        left_type = _column_type_by_name(schema, left.name)
        right_type = _column_type_by_name(schema, right.name)
        if left_type is not right_type:
            raise WhereEvaluationError(
                "comparison operands have incompatible column types"
            )
        column_type = left_type
        left_value = row_values[_column_index(schema)[left.name]]
        right_value = row_values[_column_index(schema)[right.name]]
        coerced_left, coerced_right = _coerce_compare(
            left_value, right_value, column_type
        )
        return _apply_comparison(coerced_left, coerced_right, op, column_type)
    if isinstance(left, Identifier):
        column_type = _column_type_by_name(schema, left.name)
        left_value = row_values[_column_index(schema)[left.name]]
        right_value = _eval_literal_or_identifier(right, row_values, schema)
        coerced_left, coerced_right = _coerce_compare(
            left_value, right_value, column_type
        )
        return _apply_comparison(coerced_left, coerced_right, op, column_type)
    if isinstance(right, Identifier):
        column_type = _column_type_by_name(schema, right.name)
        right_value = row_values[_column_index(schema)[right.name]]
        left_value = _eval_literal_or_identifier(left, row_values, schema)
        coerced_left, coerced_right = _coerce_compare(
            left_value, right_value, column_type
        )
        return _apply_comparison(coerced_left, coerced_right, op, column_type)
    left_value = _eval_literal_or_identifier(left, row_values, schema)
    right_value = _eval_literal_or_identifier(right, row_values, schema)
    if type(left_value) is bool or type(right_value) is bool:
        if not (type(left_value) is bool and type(right_value) is bool):
            raise WhereEvaluationError(
                "comparison mixes boolean and non-boolean operands"
            )
        column_type = ColumnType.BOOL
    elif type(left_value) is int and type(right_value) is int:
        column_type = ColumnType.INT
    elif type(left_value) is float or type(right_value) is float:
        column_type = ColumnType.FLOAT
    elif type(left_value) is str and type(right_value) is str:
        column_type = ColumnType.TEXT
    else:
        raise WhereEvaluationError(
            "comparison operands have incompatible types"
        )
    coerced_left, coerced_right = _coerce_compare(
        left_value, right_value, column_type
    )
    return _apply_comparison(coerced_left, coerced_right, op, column_type)


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def evaluate_expression(
    expression: Any,
    row_values: Tuple[Any, ...],
    schema: TableSchema,
    *,
    allow_aggregates: bool,
) -> Any:
    """Evaluate a WHERE-side expression to a Python-native value."""
    if isinstance(expression, (CountStar, AggregateFunction)):
        if not allow_aggregates:
            raise WhereEvaluationError(
                "aggregate functions are not allowed in WHERE expressions"
            )
        raise WhereEvaluationError(
            "aggregate functions cannot be evaluated outside of GROUP BY"
        )
    if isinstance(expression, Literal):
        return expression.value
    if isinstance(expression, Identifier):
        index = _column_index(schema)
        if expression.name not in index:
            raise WhereEvaluationError(
                f"unknown column {expression.name!r}"
            )
        return row_values[index[expression.name]]
    if isinstance(expression, ParenthesizedExpression):
        return evaluate_expression(
            expression.expression, row_values, schema, allow_aggregates=allow_aggregates
        )
    if isinstance(expression, UnaryExpression):
        if expression.operator is not TokenKind.NOT:
            raise WhereEvaluationError(
                f"unsupported unary operator: {expression.operator.value!r}"
            )
        operand = evaluate_expression(
            expression.operand, row_values, schema, allow_aggregates=allow_aggregates
        )
        if not _is_bool(operand):
            raise WhereEvaluationError(
                "NOT operand must be a boolean value"
            )
        return not operand
    if isinstance(expression, BinaryExpression):
        if expression.operator in (TokenKind.AND, TokenKind.OR):
            left = evaluate_expression(
                expression.left, row_values, schema, allow_aggregates=allow_aggregates
            )
            right = evaluate_expression(
                expression.right, row_values, schema, allow_aggregates=allow_aggregates
            )
            if not _is_bool(left) or not _is_bool(right):
                raise WhereEvaluationError(
                    "AND / OR operands must be boolean values"
                )
            if expression.operator is TokenKind.AND:
                return left and right
            return left or right
        if expression.operator in (
            TokenKind.EQUAL,
            TokenKind.NOT_EQUAL,
            TokenKind.LESS,
            TokenKind.LESS_EQUAL,
            TokenKind.GREATER,
            TokenKind.GREATER_EQUAL,
        ):
            return _eval_comparison(
                expression.left,
                expression.operator,
                expression.right,
                row_values,
                schema,
            )
        raise WhereEvaluationError(
            f"unsupported binary operator: {expression.operator.value!r}"
        )
    raise WhereEvaluationError(
        f"unsupported expression in value position: {type(expression).__name__}"
    )


def evaluate_where(
    where: Any,
    row_values: Tuple[Any, ...],
    schema: TableSchema,
) -> bool:
    """Evaluate a WHERE expression against a row image; ``None`` is ``True``."""
    if where is None:
        return True
    result = evaluate_expression(where, row_values, schema, allow_aggregates=False)
    if not _is_bool(result):
        raise WhereEvaluationError(
            "WHERE expression must evaluate to a boolean value"
        )
    return result


def _projected_row_keys(
    row_values: Tuple[Any, ...],
    schema: TableSchema,
    group_keys: Tuple[Identifier, ...],
) -> Tuple[Any, ...]:
    index = _column_index(schema)
    projected = []
    for key in group_keys:
        if key.name not in index:
            raise WhereEvaluationError(f"unknown column {key.name!r}")
        projected.append(row_values[index[key.name]])
    return tuple(projected)


def _project_row_value(
    row_values: Tuple[Any, ...],
    schema: TableSchema,
    expression: Any,
) -> Any:
    if isinstance(expression, Literal):
        return expression.value
    if isinstance(expression, Identifier):
        index = _column_index(schema)
        if expression.name not in index:
            raise WhereEvaluationError(
                f"unknown column {expression.name!r}"
            )
        return row_values[index[expression.name]]
    if isinstance(expression, (CountStar, AggregateFunction)):
        raise WhereEvaluationError(
            "aggregate functions can only appear in the projection list"
        )
    return evaluate_expression(expression, row_values, schema, allow_aggregates=False)


def _accumulate_aggregate(
    name: str,
    argument: Any,
    row_values: Tuple[Any, ...],
    schema: TableSchema,
) -> Any:
    value = _project_row_value(row_values, schema, argument)
    if value is None:
        return None
    if name == "COUNT":
        return 1
    if name in ("SUM", "AVG"):
        column_type = _column_type_by_name(schema, argument.name)
        if column_type not in (ColumnType.INT, ColumnType.FLOAT):
            raise AggregateTypeError(
                f"{name} requires a numeric column; got {column_type!r}"
            )
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AggregateTypeError(
                f"{name} requires a numeric value; got {type(value).__name__}"
            )
        return value
    raise AggregateTypeError(f"unsupported aggregate function: {name!r}")


def _finalize_aggregates(
    name: str,
    values: Tuple[Any, ...],
) -> Any:
    non_null = tuple(value for value in values if value is not None)
    if name == "COUNT":
        return len(non_null)
    if name in ("SUM", "AVG"):
        if not non_null:
            raise AggregateEmptyGroupError(
                f"{name} over a group with zero non-null values is undefined"
            )
        total = sum(non_null)
        if name == "AVG":
            return total / len(non_null)
        if any(isinstance(value, float) for value in non_null):
            return float(total)
        return total
    raise AggregateTypeError(f"unsupported aggregate function: {name!r}")


def aggregate_group(
    rows: Tuple[Tuple[Any, ...], ...],
    group_keys: Tuple[Identifier, ...],
    schema: TableSchema,
    aggregates: Tuple[Any, ...],
    projection_names: Tuple[str, ...],
) -> Tuple[Tuple[Tuple[Any, ...], Tuple[Any, ...]], ...]:
    """Group rows by ``group_keys`` and compute the requested aggregates.

    Returns a tuple of ``(group_key_tuple, aggregate_tuple)`` pairs in
    first-seen order. When ``group_keys`` is empty the result contains a
    single group with an empty key tuple.
    """
    _ = projection_names
    grouped: dict = {}
    order: list = []
    for row in rows:
        key = _projected_row_keys(row, schema, group_keys)
        if key not in grouped:
            grouped[key] = [[] for _ in aggregates]
            order.append(key)
        for index, aggregate in enumerate(aggregates):
            if isinstance(aggregate, CountStar):
                grouped[key][index].append(1)
            elif isinstance(aggregate, AggregateFunction):
                grouped[key][index].append(
                    _accumulate_aggregate(
                        aggregate.name, aggregate.argument, row, schema
                    )
                )
            else:
                raise AggregateTypeError(
                    f"unsupported aggregate projection: {type(aggregate).__name__}"
                )
    result = []
    for key in order:
        finalized = tuple(
            _finalize_aggregates(
                aggregate.name,
                tuple(grouped[key][index]),
            )
            if isinstance(aggregate, AggregateFunction)
            else len(grouped[key][index])
            for index, aggregate in enumerate(aggregates)
        )
        result.append((key, finalized))
    return tuple(result)


def _project_row_columns(
    row_values: Tuple[Any, ...],
    schema: TableSchema,
    projection: Any,
) -> Any:
    if isinstance(projection, AllColumns):
        return tuple(row_values)
    if isinstance(projection, Identifier):
        index = _column_index(schema)
        if projection.name not in index:
            raise WhereEvaluationError(
                f"unknown column {projection.name!r}"
            )
        return row_values[index[projection.name]]
    raise WhereEvaluationError(
        f"unsupported projection expression: {type(projection).__name__}"
    )


# ---------------------------------------------------------------------------
# Statement handlers
# ---------------------------------------------------------------------------


def execute_create_table(
    database: Any,
    statement: CreateTableStatement,
) -> QueryResult:
    """Create a table in the catalog and storage; return empty ``QueryResult``."""
    table_name = _identifier_name(statement.table)
    columns = _projection_columns(statement.columns)
    catalog: Catalog = database._catalog  # noqa: SLF001 (boundary duck-typing)
    storage: Storage = database._storage  # noqa: SLF001 (boundary duck-typing)
    schema = catalog.create_table(table_name, columns)
    specs = _build_schema_specs(schema)
    storage.register_table(table_name, specs)
    return QueryResult(affected_rows=0)


def execute_drop_table(
    database: Any,
    statement: DropTableStatement,
) -> QueryResult:
    """Drop a table from catalog and storage; return empty ``QueryResult``.

    Cascades ``DROP INDEX`` for every index registered against the
    dropped table. Per design Decision 13 the cascade order is
    "release B-tree pages first, then delete the registry entry" so
    that no orphan ``IndexDefinition`` references the dropped table
    after this call returns. Each cascade step propagates any
    ``IndexMaintenanceError`` for translation by the ``Database``
    composition root.
    """
    table_name = _identifier_name(statement.table)
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    registry = _build_index_registry(database)
    # Cascade order: drop index tree pages, then remove the registry
    # entry. Snapshot the list so we can drop in stable order and
    # ignore mutations to the registry during iteration.
    for index_definition in tuple(registry.list_indexes(table_name)):
        _drop_index_persisted(database, index_definition)
    catalog.drop_table(table_name)
    storage.unregister_table(table_name)
    return QueryResult(affected_rows=0)


# ---------------------------------------------------------------------------
# Transaction boundary handlers (BEGIN, COMMIT, ROLLBACK)
# ---------------------------------------------------------------------------


def execute_begin(
    database: Any,
    statement: BeginStatement,
) -> QueryResult:
    """Open a new explicit transaction on the manager.

    Translates any ``TransactionStateError`` raised by the manager to
    the public ``StateError`` category via ``__cause__``.
    """
    TransactionStateError = _txn_state_error_import()
    manager = database._txn_manager  # noqa: SLF001 (boundary duck-typing)
    try:
        manager.begin()
    except TransactionStateError as error:
        raise TransactionStateError(str(error)) from error
    return QueryResult(affected_rows=0)


def execute_commit(
    database: Any,
    statement: CommitStatement,
) -> QueryResult:
    """Commit the manager's current transaction."""
    TransactionStateError = _txn_state_error_import()
    manager = database._txn_manager  # noqa: SLF001
    if manager.state.name != "Active":
        raise TransactionStateError(
            "COMMIT: no active transaction"
        )
    try:
        manager.commit(manager.current_tx)
    except TransactionStateError as error:
        raise TransactionStateError(str(error)) from error
    return QueryResult(affected_rows=0)


def execute_rollback(
    database: Any,
    statement: RollbackStatement,
) -> QueryResult:
    """Roll back the manager's current transaction."""
    TransactionStateError = _txn_state_error_import()
    manager = database._txn_manager  # noqa: SLF001
    if manager.state.name != "Active":
        raise TransactionStateError(
            "ROLLBACK: no active transaction"
        )
    try:
        manager.rollback(manager.current_tx)
    except TransactionStateError as error:
        raise TransactionStateError(str(error)) from error
    return QueryResult(affected_rows=0)


# ---------------------------------------------------------------------------
# DML transaction integration (autocommit + explicit) — Section 11
# ---------------------------------------------------------------------------


def _open_dml_transaction(database: Any):
    """Begin a DML transaction (autocommit or explicit).

    Returns ``(manager, tx, started_here)`` where ``started_here`` is
    ``True`` when this call opened a fresh transaction (autocommit
    path) and ``False`` when an explicit transaction was already
    ``Active``. The caller MUST call ``_commit_dml_transaction`` on
    success and ``_rollback_dml_transaction`` on failure when
    ``started_here`` is ``True``.
    """
    manager = database._txn_manager  # noqa: SLF001
    started_here = manager.state.name != "Active"
    tx = manager.current_or_begin(is_explicit=False)
    return manager, tx, started_here


def _commit_dml_transaction(
    database: Any,
    manager: Any,
    tx: Any,
    started_here: bool,
) -> None:
    """Commit a DML transaction started by ``_open_dml_transaction``.

    When ``started_here`` is ``True`` (autocommit) the call commits
    the manager's current transaction; on any error during the
    commit the call rolls back so the in-memory state is reverted.
    When ``started_here`` is ``False`` (explicit transaction) the
    call leaves the manager in ``Active`` and the caller is
    responsible for the eventual ``COMMIT`` / ``ROLLBACK``.
    """
    if not started_here:
        return
    TransactionConflictError = _txn_conflict_error_import()
    try:
        manager.commit(tx)
    except TransactionConflictError:
        try:
            manager.rollback(tx)
        except Exception:
            pass
        raise


def _rollback_dml_transaction(
    database: Any,
    manager: Any,
    tx: Any,
    started_here: bool,
) -> None:
    """Roll back a DML transaction started by ``_open_dml_transaction``.

    Used only on the autocommit path; explicit transactions are
    rolled back by the user's ``ROLLBACK`` statement.
    """
    if not started_here:
        return
    TransactionConflictError = _txn_conflict_error_import()
    try:
        manager.rollback(tx)
    except TransactionConflictError:
        pass


# ---------------------------------------------------------------------------
# Index DDL helpers and handlers (CREATE INDEX, DROP INDEX)
# ---------------------------------------------------------------------------


def _build_index_registry(database: Any) -> IndexRegistry:
    """Construct an :class:`IndexRegistry` from the live catalog and storage.

    The registry is stateless w.r.t. the database object; persisting
    state lives in ``storage``. Reconstructing on each execute keeps
    the executor independent of ``Database`` lifecycle without
    invalidating any state.
    """
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    return IndexRegistry(catalog=catalog, storage=storage)


def _iter_rows_for_column(
    storage: Storage,
    table_name: str,
    column_position: int,
    specs: Tuple[Tuple[str, str], ...],
) -> Callable[[], Iterable[Tuple[int, Any]]]:
    """Return a callable that yields ``(rowid, value)`` for the indexed column.

    The callable is consumed once by ``Index.build``; the snapshot of
    storage row bytes is materialized eagerly inside the closure.
    """

    def _iter() -> Iterable[Tuple[int, Any]]:
        for rowid, row_bytes in storage.iter_rows(table_name):
            _, values = deserialize_row(specs, row_bytes)
            yield rowid, values[column_position]

    return _iter


def _drop_index_persisted(
    database: Any, index_definition: IndexDefinition,
) -> None:
    """Release the B-tree pages then remove the ``IndexRegistry`` entry.

    Per design Decision 13 the order is "release B-tree pages first,
    then delete the registry entry". Any ``IndexMaintenanceError``
    raised during page release propagates so the ``Database``
    composition root can translate it to ``ConstraintError``.
    """
    catalog = database._catalog  # noqa: SLF001 (boundary duck-typing)
    storage: Storage = database._storage  # noqa: SLF001
    registry = IndexRegistry(catalog=catalog, storage=storage)
    if index_definition.root_page_id == 0:
        # The index was registered but never built (registry record
        # with no allocated metadata page). Nothing to free.
        registry.drop_index(index_definition.name)
        return
    index = Index(
        index_definition=index_definition,
        metadata_page_id=index_definition.root_page_id,
        page_io=storage,
    )
    index.drop()
    registry.drop_index(index_definition.name)


def execute_create_index(
    database: Any,
    statement: CreateIndexStatement,
) -> QueryResult:
    """Build a B-tree for ``(table, column)`` and register it with the catalog.

    The handler:

    1. Resolves the column's catalog type (or raises ``InputError``).
    2. Builds the B-tree by iterating every existing row, silently
       skipping ``None`` values and over-length TEXT keys.
    3. Registers the new index with the catalog's ``IndexRegistry``
       using the metadata page id allocated by ``Index.build``.

    If the registry rejects the registration (duplicate name, race
    with concurrent registration) the freshly built B-tree is
    released via ``Index.drop`` so no orphan pages remain.
    """
    index_name = _identifier_name(statement.name)
    table_name = _identifier_name(statement.table_name)
    column_name = _identifier_name(statement.column_name)
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    manager, tx, started_here = _open_dml_transaction(database)
    try:
        # Step 1: validate up front so §7.4 is enforced at the executor
        # boundary. ``catalog.get_table`` / ``catalog.get_column`` raise
        # ``UnknownTableError`` / ``UnknownColumnError`` respectively,
        # translated to ``InputError`` by the catalog error map in
        # ``Database.execute``. ``UnknownTableError`` is deliberately
        # re-raised as ``InputError`` so the parser-bound §7.4 contract
        # (unknown column / unknown table → ``InputError``) holds for the
        # CREATE INDEX path.
        if not catalog.has_table(table_name):
            raise InputError(
                f"CREATE INDEX: table {table_name!r} is not registered"
            )
        schema = catalog.get_table(table_name)
        column = catalog.get_column(table_name, column_name)
        column_type = column.type
        if column_type not in (
            ColumnType.INT,
            ColumnType.FLOAT,
            ColumnType.TEXT,
            ColumnType.BOOL,
        ):
            raise InputError(
                f"CREATE INDEX: column {column_name!r} has type "
                f"{column_type.name!r}, which is not indexable"
            )
        specs = _build_schema_specs(schema)
        column_position = _column_index(schema)[column_name]
        definition = IndexDefinition(
            name=index_name,
            table_name=table_name,
            column_name=column_name,
            column_type=column_type,
        )
        # Step 2: build the B-tree. ``Index.build`` allocates two pages
        # (metadata + initial root leaf) and writes the metadata header.
        rows = _iter_rows_for_column(
            storage, table_name, column_position, specs,
        )
        index = Index.build(
            index_definition=definition,
            page_io=storage,
            iter_rows=rows,
        )
        metadata_page_id = index.metadata_page_id()
        # Step 3: register the new index with the catalog registry.
        registry = _build_index_registry(database)
        try:
            registry.register_index(
                name=index_name,
                table_name=table_name,
                column_name=column_name,
                column_type=column_type,
                root_page_id=metadata_page_id,
            )
        except Exception:
            # Best-effort cleanup so the half-built index does not leave
            # orphan pages behind. Errors during cleanup are swallowed
            # so the original failure is still surfaced.
            try:
                index.drop()
            except IndexMaintenanceError:
                pass
            raise
        # Record the CreateIndexRecord so rollback can undo it.
        from .transaction import RecordEncoder

        type_token_map = {
            ColumnType.INT: 0,
            ColumnType.FLOAT: 1,
            ColumnType.BOOL: 2,
            ColumnType.TEXT: 3,
        }
        create_record = RecordEncoder.encode_create_index_record(
            tx.tx_id,
            index_name,
            table_name,
            column_name,
            type_token_map[column_type],
            metadata_page_id,
        )
        tx = manager.record_write(create_record)
    except Exception:
        _rollback_dml_transaction(database, manager, tx, started_here)
        raise
    _commit_dml_transaction(database, manager, tx, started_here)
    return QueryResult(affected_rows=0)


def execute_drop_index(
    database: Any,
    statement: DropIndexStatement,
) -> QueryResult:
    """Release the index's pages and remove it from the registry."""
    index_name = _identifier_name(statement.name)
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    manager, tx, started_here = _open_dml_transaction(database)
    try:
        registry = IndexRegistry(catalog=catalog, storage=storage)
        definition = registry.get_index(index_name)
        # Capture the metadata BEFORE dropping so rollback can
        # re-register the index.
        manager._capture_drop_metadata(  # type: ignore[attr-defined]
            tx.tx_id, definition,
        )
        if definition.root_page_id != 0:
            index = Index(
                index_definition=definition,
                metadata_page_id=definition.root_page_id,
                page_io=storage,
            )
            index.drop()
        registry.drop_index(index_name)
        from .transaction import RecordEncoder

        drop_record = RecordEncoder.encode_drop_index_record(
            tx.tx_id, index_name, definition.root_page_id,
        )
        tx = manager.record_write(drop_record)
    except Exception:
        _rollback_dml_transaction(database, manager, tx, started_here)
        raise
    _commit_dml_transaction(database, manager, tx, started_here)
    return QueryResult(affected_rows=0)


# ---------------------------------------------------------------------------
# Access-path selection sublayer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexAccessPlan:
    """A single-column B-tree access plan for a WHERE clause.

    Carries the index name and column name plus the constants bound
    by the predicate. ``kind`` is ``"EQ"`` for an equality lookup or
    ``"RANGE"`` for a two-sided range scan; ``residual_expr`` holds
    every conjunct of the WHERE expression that the index plan does
    not consume (including OR-trees) so the executor can still apply
    ``evaluate_where`` against the materialized row image.
    """

    kind: Literal["EQ", "RANGE"]
    index_name: str
    column_name: str
    literal: Any = None
    lo: Any = None
    hi: Any = None
    inclusive_lo: bool = True
    inclusive_hi: bool = True
    residual_expr: Optional[Any] = None


def try_pick_index_access_path(
    where_expr: Any,
    table_schema: TableSchema,
    index_registry: IndexRegistry,
) -> Optional[IndexAccessPlan]:
    """Pick a single-column B-tree plan for ``where_expr``, or ``None``.

    Recognized shapes:

    - ``WHERE <indexed_column> = <literal>``  → kind ``"EQ"``.
    - ``WHERE <indexed_column> [<=|>] <literal> AND
      <indexed_column> [<|<=] <literal>`` on the same indexed column
      → kind ``"RANGE"`` with inclusive flags derived from the
      operators.

    Every other shape (``OR`` at the top level, ``<>``/``!=``,
    ``IN``, ``LIKE``, ``BETWEEN``, one-sided ranges, subqueries,
    expression predicates, predicates on columns without registered
    indexes) returns ``None`` so the executor falls back to the WP04
    full-table scan path.

    Concretely:

    - The top-level shape MUST be a single comparison predicate, an
      ``AND`` of comparison predicates, or ``None`` (no plan
      needed).
    - Inside an ``AND`` chain, exactly ONE column may receive at
      most one EQ predicate and at most one LO and at most one HI
      bound; extras disqualify the plan.
    - Predicates that cannot be folded into the plan are gathered
      into ``residual_expr`` in their original order. If no single
      column yields a complete plan, the function returns ``None``.
    """
    if where_expr is None:
        return None
    # Reject OR at the top level: no single index can satisfy it.
    if isinstance(where_expr, BinaryExpression):
        if where_expr.operator is TokenKind.OR:
            return None
    if isinstance(where_expr, UnaryExpression):
        # ``NOT`` flips indexable logic; out of scope for WP05.
        return None
    conjuncts = _flatten_top_level_and(where_expr)
    if conjuncts is None:
        return None

    # Build a column-to-index lookup once.
    index_for_column = {
        definition.column_name: definition
        for definition in index_registry.list_indexes(table_schema.name)
    }
    if not index_for_column:
        return None

    eq_per_column: dict = {}
    lo_per_column: dict = {}
    hi_per_column: dict = {}
    residual: List[Any] = []

    for conjunct in conjuncts:
        classified = _try_classify_simple_comparison(
            conjunct, table_schema, index_for_column,
        )
        if classified is None:
            residual.append(conjunct)
            continue
        kind, column_name, index_name, op, literal_value = classified
        if kind == "eq":
            if column_name in eq_per_column:
                return None
            eq_per_column[column_name] = (
                literal_value, index_name,
            )
        elif kind == "lo":
            if column_name in lo_per_column:
                return None
            inclusive = op is TokenKind.GREATER_EQUAL
            lo_per_column[column_name] = (
                literal_value, inclusive, index_name,
            )
        else:  # "hi"
            if column_name in hi_per_column:
                return None
            inclusive = op is TokenKind.LESS_EQUAL
            hi_per_column[column_name] = (
                literal_value, inclusive, index_name,
            )

    # Decide on a plan. We prefer the first column that yields a
    # complete EQ or RANGE; predicates touching other indexed
    # columns are folded into residual so the executor still
    # evaluates them row-by-row.
    for column_name, definition in index_for_column.items():
        eq = eq_per_column.get(column_name)
        if eq is not None:
            literal, _index_name = eq
            return IndexAccessPlan(
                kind="EQ",
                index_name=definition.name,
                column_name=column_name,
                literal=literal,
                residual_expr=_rebuild_residual(where_expr, conjuncts, residual),
            )
    # No column has a usable EQ. Try two-sided range on a column.
    for column_name, definition in index_for_column.items():
        lo = lo_per_column.get(column_name)
        hi = hi_per_column.get(column_name)
        if lo is None or hi is None:
            continue
        lo_literal, lo_inclusive, _lo_index_name = lo
        hi_literal, hi_inclusive, _hi_index_name = hi
        return IndexAccessPlan(
            kind="RANGE",
            index_name=definition.name,
            column_name=column_name,
            lo=lo_literal,
            hi=hi_literal,
            inclusive_lo=lo_inclusive,
            inclusive_hi=hi_inclusive,
            residual_expr=_rebuild_residual(where_expr, conjuncts, residual),
        )
    # No column yields a complete plan.
    return None


def _flatten_top_level_and(expr: Any) -> Optional[Tuple[Any, ...]]:
    """Return the AND-conjuncts of ``expr``, or ``None`` if not AND-flattenable.

    A single non-AND expression is returned as a 1-tuple. An OR or
    NOT expression returns ``None`` (no top-level AND to flatten).
    """
    if not isinstance(expr, BinaryExpression):
        return (expr,)
    if expr.operator is TokenKind.AND:
        left = _flatten_top_level_and(expr.left)
        right = _flatten_top_level_and(expr.right)
        if left is None or right is None:
            return None
        return left + right
    if expr.operator is TokenKind.OR:
        return None
    return (expr,)


def _try_classify_simple_comparison(
    conjunct: Any,
    table_schema: TableSchema,
    index_for_column: dict,
) -> Optional[Tuple[str, str, str, Any, Any]]:
    """Classify a single ``column OP literal`` predicate.

    Returns ``("eq" | "lo" | "hi", column_name, index_name, op,
    literal_value)`` when ``conjunct`` matches the canonical
    ``<Identifier> <op> <Literal>`` shape on a column with a
    registered single-column index; otherwise ``None``.

    Rejects:

    - expressions other than ``BinaryExpression``
    - the ``<>``/``!=``, ``OR``, ``AND`` operators
    - flipped operand order (``<literal> OP <column>``)
    - columns not in the table schema
    - columns without a registered index (collected as residual by
      the caller)
    """
    if not isinstance(conjunct, BinaryExpression):
        return None
    op = conjunct.operator
    if op not in (
        TokenKind.EQUAL,
        TokenKind.LESS,
        TokenKind.LESS_EQUAL,
        TokenKind.GREATER,
        TokenKind.GREATER_EQUAL,
    ):
        return None
    if not (
        isinstance(conjunct.left, Identifier)
        and isinstance(conjunct.right, Literal)
    ):
        return None
    column_name = conjunct.left.name
    if column_name not in {col.name for col in table_schema.columns}:
        return None
    definition = index_for_column.get(column_name)
    if definition is None:
        return None
    if op is TokenKind.EQUAL:
        return ("eq", column_name, definition.name, op, conjunct.right.value)
    if op in (TokenKind.GREATER, TokenKind.GREATER_EQUAL):
        return ("lo", column_name, definition.name, op, conjunct.right.value)
    return ("hi", column_name, definition.name, op, conjunct.right.value)


def _rebuild_residual(
    original: Any,
    conjuncts: Iterable[Any],
    residual_list: Iterable[Any],
) -> Optional[Any]:
    """Reconstruct a single residual expression from the AND-decomposed list.

    Returns ``None`` when there are no residual predicates (so the
    executor skips ``evaluate_where``). Reconnects multiple
    residuals with ``AND`` so the executor's ``evaluate_where`` keeps
    its expected precedence semantics.
    """
    residuals = list(residual_list)
    if not residuals:
        return None
    if len(residuals) == 1:
        return residuals[0]
    accumulator = residuals[0]
    for conjunct in residuals[1:]:
        accumulator = BinaryExpression(
            span=conjunct.span,  # type: ignore[union-attr]
            left=accumulator,
            operator=TokenKind.AND,
            right=conjunct,
        )
    _ = original
    _ = conjuncts
    return accumulator


# ---------------------------------------------------------------------------
# Index-aware row materialization (access-path execution)
# ---------------------------------------------------------------------------


def _open_indexes(
    database: Any,
    definitions: Iterable[IndexDefinition],
) -> dict:
    """Construct one live ``Index`` per definition, keyed by index name.

    The ``Index`` objects live only for the duration of a single
    statement handler (per design Decision 6/Risk note): the executor
    never caches ``Index`` objects across ``execute()`` calls.
    """
    storage: Storage = database._storage  # noqa: SLF001
    opened: dict = {}
    for definition in definitions:
        if definition.root_page_id == 0:
            # Registered but never built — no B-tree pages to touch.
            continue
        opened[definition.name] = Index(
            index_definition=definition,
            metadata_page_id=definition.root_page_id,
            page_io=storage,
        )
    return opened


def _rows_via_index(
    database: Any,
    table_name: str,
    schema: TableSchema,
    plan: IndexAccessPlan,
) -> Optional[List[Tuple[int, Tuple[Any, ...]]]]:
    """Materialize ``(rowid, values)`` matches for an index access plan.

    Returns ``None`` to signal the caller must fall back to the WP04
    full-table scan (index unusable / corrupt). Duplicate rowids are
    de-duplicated; rows are returned in ascending rowid order so the
    result matches the full-scan (insertion) order. Any residual
    ``AND`` predicate is applied via ``evaluate_where`` exactly as the
    full-scan path would.
    """
    storage: Storage = database._storage  # noqa: SLF001
    registry = _build_index_registry(database)
    try:
        definition = registry.get_index(plan.index_name)
    except Exception:
        return None
    if definition.root_page_id == 0:
        return None
    index = Index(
        index_definition=definition,
        metadata_page_id=definition.root_page_id,
        page_io=storage,
    )
    try:
        if plan.kind == "EQ":
            rowids = index.search(plan.literal)
        else:
            rowids = index.range(
                plan.lo, plan.hi, plan.inclusive_lo, plan.inclusive_hi,
            )
    except IndexMaintenanceError:
        # Corrupt / partially-written index: fall back to full scan so
        # the result set stays identical to WP04 behavior.
        return None
    seen: set = set()
    matches: List[Tuple[int, Tuple[Any, ...]]] = []
    for rowid in rowids:
        if rowid in seen:
            continue
        seen.add(rowid)
        try:
            row_bytes = storage.read_row(table_name, rowid)
        except Exception:
            # Index referenced a rowid no longer present; skip it.
            continue
        values = _deserialize_row_from_storage(schema, row_bytes)
        if not evaluate_where(plan.residual_expr, values, schema):
            continue
        matches.append((rowid, values))
    matches.sort(key=lambda pair: pair[0])
    return matches


def _collect_matches(
    database: Any,
    table_name: str,
    schema: TableSchema,
    where: Any,
) -> List[Tuple[int, Tuple[Any, ...]]]:
    """Return ``(rowid, values)`` for rows matching ``where``.

    Uses an index access path when ``try_pick_index_access_path``
    returns a plan and the index is usable; otherwise falls back to the
    WP04 full-table scan + ``evaluate_where`` path. Both paths yield the
    same match set with the same ordering (ascending rowid).
    """
    storage: Storage = database._storage  # noqa: SLF001
    registry = _build_index_registry(database)
    plan = try_pick_index_access_path(where, schema, registry)
    if plan is not None:
        indexed = _rows_via_index(database, table_name, schema, plan)
        if indexed is not None:
            return indexed
    matches: List[Tuple[int, Tuple[Any, ...]]] = []
    for rowid, row_bytes in list(storage.iter_rows(table_name)):
        values = _deserialize_row_from_storage(schema, row_bytes)
        if not evaluate_where(where, values, schema):
            continue
        matches.append((rowid, values))
    return matches


def execute_insert(
    database: Any,
    statement: InsertStatement,
) -> QueryResult:
    """Validate the insert, append the row, maintain indexes, return 1 row."""
    table_name = _identifier_name(statement.table)
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    manager, tx, started_here = _open_dml_transaction(database)
    try:
        schema = catalog.get_table(table_name)
        target_columns = _resolve_insert_target_columns(schema, statement.columns)
        values = tuple(_literal_value(value) for value in statement.values)
        catalog.validate_insert(schema, target_columns, values)
        row_bytes = _serialize_row_for_storage(
            schema, rowid_placeholder=0, values=values,
        )
        rowid = storage.append_row(table_name, row_bytes)
        # Record the InsertRecord in the transaction's write_set so
        # rollback can undo the append. The encode / decode path uses
        # the txn module's record encoders.
        from .transaction import RecordEncoder

        insert_record = RecordEncoder.encode_insert_record(
            tx.tx_id, table_name, rowid, row_bytes,
        )
        tx = manager.record_write(insert_record)
        # Maintain every registered index for this table (design Decision 8).
        registry = _build_index_registry(database)
        definitions = registry.list_indexes(table_name)
        if definitions:
            column_index = _column_index(schema)
            # The bytes just handed to ``append_row`` are exactly what
            # ``read_row`` would return, so deserialize them directly
            # instead of reading the row back (which triggers a full
            # table scan via ``_find_row_page`` and makes bulk inserts
            # quadratic).
            stored_values = _deserialize_row_from_storage(schema, row_bytes)
            indexes = _open_indexes(database, definitions)
            try:
                for definition in definitions:
                    index = indexes.get(definition.name)
                    if index is None:
                        continue
                    value = stored_values[column_index[definition.column_name]]
                    if value is None:
                        continue
                    index.insert(value, rowid)
            except IndexMaintenanceError:
                storage.delete_row(table_name, rowid)
                raise
    except Exception:
        _rollback_dml_transaction(database, manager, tx, started_here)
        raise
    _commit_dml_transaction(database, manager, tx, started_here)
    return QueryResult(affected_rows=1)


def execute_update(
    database: Any,
    statement: UpdateStatement,
) -> QueryResult:
    """Apply assignments to matching rows, keeping indexes in sync."""
    table_name = _identifier_name(statement.table)
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    manager, tx, started_here = _open_dml_transaction(database)
    try:
        schema = catalog.get_table(table_name)
        assignments = _project_assignments(statement.assignments)
        catalog.validate_update(schema, assignments)
        column_index = _column_index(schema)
        registry = _build_index_registry(database)
        assigned_columns = {column_name for column_name, _ in assignments}
        affected_definitions = tuple(
            definition
            for definition in registry.list_indexes(table_name)
            if definition.column_name in assigned_columns
        )
        indexes = _open_indexes(database, affected_definitions)
        matches = _collect_matches(database, table_name, schema, statement.where)
        affected = 0
        from .transaction import RecordEncoder

        for rowid, original_values in matches:
            new_values: list = list(original_values)
            for column_name, value in assignments:
                new_values[column_index[column_name]] = value
            new_tuple = tuple(new_values)
            old_bytes = _serialize_row_for_storage(schema, 0, original_values)
            new_bytes = _serialize_row_for_storage(schema, 0, new_tuple)
            _maintain_update(
                database=database,
                table_name=table_name,
                schema=schema,
                rowid=rowid,
                old_values=original_values,
                new_values=new_tuple,
                definitions=affected_definitions,
                indexes=indexes,
                column_index=column_index,
            )
            update_record = RecordEncoder.encode_update_record(
                tx.tx_id, table_name, rowid, old_bytes, new_bytes,
            )
            tx = manager.record_write(update_record)
            affected += 1
    except Exception:
        _rollback_dml_transaction(database, manager, tx, started_here)
        raise
    _commit_dml_transaction(database, manager, tx, started_here)
    return QueryResult(affected_rows=affected)


def _maintain_update(
    *,
    database: Any,
    table_name: str,
    schema: TableSchema,
    rowid: int,
    old_values: Tuple[Any, ...],
    new_values: Tuple[Any, ...],
    definitions: Tuple[IndexDefinition, ...],
    indexes: dict,
    column_index: dict,
) -> None:
    """Delete old index entries, rewrite storage, insert new entries.

    Follows design Decision 8: on any failure, reverse the completed
    steps (best effort) and rethrow so the ``Database`` composition
    root can translate the error.
    """
    storage: Storage = database._storage  # noqa: SLF001
    old_bytes = _serialize_row_for_storage(schema, 0, old_values)
    new_bytes = _serialize_row_for_storage(schema, 0, new_values)
    deleted: List[Tuple[str, Any]] = []
    try:
        for definition in definitions:
            index = indexes.get(definition.name)
            if index is None:
                continue
            old_value = old_values[column_index[definition.column_name]]
            if old_value is None:
                continue
            index.delete(old_value, rowid)
            deleted.append((definition.name, old_value))
        storage.update_row(table_name, rowid, new_bytes)
    except Exception:
        _reinsert(indexes, deleted, rowid)
        raise
    inserted: List[Tuple[str, Any]] = []
    try:
        for definition in definitions:
            index = indexes.get(definition.name)
            if index is None:
                continue
            new_value = new_values[column_index[definition.column_name]]
            if new_value is None:
                continue
            index.insert(new_value, rowid)
            inserted.append((definition.name, new_value))
    except Exception:
        _redelete(indexes, inserted, rowid)
        storage.update_row(table_name, rowid, old_bytes)
        _reinsert(indexes, deleted, rowid)
        raise


def _reinsert(indexes: dict, entries: List[Tuple[str, Any]], rowid: int) -> None:
    """Best-effort re-insert of previously deleted index entries."""
    for index_name, value in reversed(entries):
        index = indexes.get(index_name)
        if index is None:
            continue
        try:
            index.insert(value, rowid)
        except IndexMaintenanceError:
            pass


def _redelete(indexes: dict, entries: List[Tuple[str, Any]], rowid: int) -> None:
    """Best-effort delete of previously inserted index entries."""
    for index_name, value in reversed(entries):
        index = indexes.get(index_name)
        if index is None:
            continue
        try:
            index.delete(value, rowid)
        except IndexMaintenanceError:
            pass


def execute_delete(
    database: Any,
    statement: DeleteStatement,
) -> QueryResult:
    """Delete matching rows, removing their index entries first."""
    table_name = _identifier_name(statement.table)
    catalog: Catalog = database._catalog  # noqa: SLF001
    storage: Storage = database._storage  # noqa: SLF001
    manager, tx, started_here = _open_dml_transaction(database)
    try:
        schema = catalog.get_table(table_name)
        column_index = _column_index(schema)
        registry = _build_index_registry(database)
        definitions = tuple(registry.list_indexes(table_name))
        indexes = _open_indexes(database, definitions)
        matches = _collect_matches(database, table_name, schema, statement.where)
        affected = 0
        from .transaction import RecordEncoder

        for rowid, values in matches:
            deleted: List[Tuple[str, Any]] = []
            try:
                for definition in definitions:
                    index = indexes.get(definition.name)
                    if index is None:
                        continue
                    value = values[column_index[definition.column_name]]
                    if value is None:
                        continue
                    index.delete(value, rowid)
                    deleted.append((definition.name, value))
                old_bytes = storage.read_row(table_name, rowid)
                storage.delete_row(table_name, rowid)
            except Exception:
                _reinsert(indexes, deleted, rowid)
                raise
            delete_record = RecordEncoder.encode_delete_record(
                tx.tx_id, table_name, rowid, old_bytes,
            )
            tx = manager.record_write(delete_record)
            affected += 1
    except Exception:
        _rollback_dml_transaction(database, manager, tx, started_here)
        raise
    _commit_dml_transaction(database, manager, tx, started_here)
    return QueryResult(affected_rows=affected)


# ---------------------------------------------------------------------------
# SELECT execution pipeline
# ---------------------------------------------------------------------------


def _select_projection_columns(
    schema: TableSchema,
    projection: Any,
) -> str:
    if isinstance(projection, AllColumns):
        return "*"
    if isinstance(projection, Identifier):
        return projection.name
    if isinstance(projection, CountStar):
        return "COUNT(*)"
    if isinstance(projection, AggregateFunction):
        return f"{projection.name}({_identifier_name(projection.argument)})"
    raise WhereEvaluationError(
        f"unsupported projection expression: {type(projection).__name__}"
    )


def _order_by_column_lookup(
    schema: TableSchema,
    projection_columns: Tuple[str, ...],
    column_name: str,
) -> int:
    for index, name in enumerate(projection_columns):
        if name == column_name:
            return index
    index_by_name = _column_index(schema)
    if column_name in index_by_name:
        return index_by_name[column_name]
    raise WhereEvaluationError(
        f"unknown column {column_name!r} in ORDER BY"
    )


def _project_row(
    row_values: Tuple[Any, ...],
    schema: TableSchema,
    projections: Tuple[Any, ...],
    is_aggregate_row: bool,
) -> Tuple[Any, ...]:
    projected: list = []
    if is_aggregate_row:
        for projection in projections:
            if isinstance(projection, (CountStar, AggregateFunction)):
                # Aggregate result lives in a parallel tuple; not in row_values.
                continue
            projected.append(_project_row_columns(row_values, schema, projection))
        return tuple(projected)
    for projection in projections:
        projected.append(_project_row_columns(row_values, schema, projection))
    return tuple(projected)


def execute_select(
    database: Any,
    statement: SelectStatement,
) -> QueryResult:
    """Run the SELECT execution pipeline."""
    table_name = _identifier_name(statement.table)
    catalog: Catalog = database._catalog  # noqa: SLF001
    schema = catalog.get_table(table_name)
    # Open a read-only autocommit transaction so the storage layer's
    # ``read_through_pending`` path observes in-transaction writes.
    # The autocommit flag prevents the manager from appending a
    # ``BeginRecord`` for SELECT (the manager's
    # ``current_or_begin`` is a no-op when an explicit transaction is
    # already active; the SELECT-only autocommit flag is enforced
    # below by skipping ``commit`` after the read).
    manager = database._txn_manager  # noqa: SLF001
    manager.current_or_begin(is_explicit=False)
    matches = _collect_matches(database, table_name, schema, statement.where)
    rows: list = [values for _rowid, values in matches]

    has_aggregates = any(
        isinstance(p, (CountStar, AggregateFunction)) for p in statement.projections
    )

    if statement.group_by or has_aggregates:
        if has_aggregates and not statement.group_by:
            raise WhereEvaluationError(
                "aggregate projection requires GROUP BY clause"
            )
        aggregate_names = tuple(
            _select_projection_columns(schema, p)
            for p in statement.projections
            if isinstance(p, (CountStar, AggregateFunction))
        )
        aggregate_nodes = tuple(
            p for p in statement.projections
            if isinstance(p, (CountStar, AggregateFunction))
        )
        groups = aggregate_group(
            tuple(rows),
            statement.group_by,
            schema,
            aggregate_nodes,
            aggregate_names,
        )
        output_columns: list = []
        for projection in statement.projections:
            if isinstance(projection, (CountStar, AggregateFunction)):
                output_columns.append(_select_projection_columns(schema, projection))
            elif isinstance(projection, Identifier):
                output_columns.append(projection.name)
            elif isinstance(projection, AllColumns):
                raise WhereEvaluationError(
                    "SELECT * is not allowed with GROUP BY"
                )
            else:
                raise WhereEvaluationError(
                    f"unsupported projection expression: {type(projection).__name__}"
                )
        group_key_index = {
            key.name: idx for idx, key in enumerate(statement.group_by)
        }
        # Build projection tuples per group by walking the projection list.
        projected_rows: list = []
        for group_keys, aggregate_values in groups:
            row: list = []
            aggregate_position = 0
            for projection in statement.projections:
                if isinstance(projection, Identifier):
                    position = group_key_index.get(projection.name)
                    if position is None:
                        raise WhereEvaluationError(
                            f"column {projection.name!r} must appear in "
                            "GROUP BY clause or be inside an aggregate"
                        )
                    row.append(group_keys[position])
                else:
                    row.append(aggregate_values[aggregate_position])
                    aggregate_position += 1
            projected_rows.append(tuple(row))
        output_tuple: Tuple[str, ...] = tuple(output_columns)
        rows = projected_rows
    else:
        output_columns = []
        for projection in statement.projections:
            if isinstance(projection, AllColumns):
                output_columns.extend(column.name for column in schema.columns)
            elif isinstance(projection, Identifier):
                output_columns.append(projection.name)
            elif isinstance(projection, (CountStar, AggregateFunction)):
                output_columns.append(_select_projection_columns(schema, projection))
            else:
                raise WhereEvaluationError(
                    f"unsupported projection expression: {type(projection).__name__}"
                )
        output_tuple = tuple(output_columns)
        # Project columns for each row.
        projected: list = []
        for row_values in rows:
            row = []
            for projection in statement.projections:
                if isinstance(projection, AllColumns):
                    row.extend(row_values)
                elif isinstance(projection, Identifier):
                    index = _column_index(schema)
                    row.append(row_values[index[projection.name]])
                else:
                    raise WhereEvaluationError(
                        f"unsupported projection expression: {type(projection).__name__}"
                    )
            projected.append(tuple(row))
        rows = projected

    if statement.order_by:
        index_for_order = []
        for item in statement.order_by:
            identifier_name = item.expression.name
            if identifier_name in _column_index(schema):
                column_type = schema.columns[
                    _column_index(schema)[identifier_name]
                ].type
                position = _column_index(schema)[identifier_name]
            elif identifier_name in output_tuple:
                position = output_tuple.index(identifier_name)
                column_type = ColumnType.TEXT
            else:
                raise UnknownColumnError(
                    f"unknown column {identifier_name!r}"
                )
            index_for_order.append((position, column_type, item.direction))

        def sort_key(row: Tuple[Any, ...]) -> Tuple[Any, ...]:
            keys = []
            for position, column_type, direction in index_for_order:
                value = row[position] if position < len(row) else None
                if value is None:
                    keys.append((1, 0))
                else:
                    if direction == "DESC":
                        keys.append((0, _reverse_value(value, column_type)))
                    else:
                        keys.append((0, value))
                _ = column_type
            return tuple(keys)

        rows.sort(key=sort_key)

    if statement.offset:
        rows = rows[statement.offset:]
    if statement.limit is not None:
        rows = rows[: statement.limit]

    return QueryResult(
        columns=output_tuple,
        rows=tuple(tuple(row) for row in rows),
        affected_rows=0,
    )


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def execute(database: Any, statement: Statement) -> QueryResult:
    """Dispatch a parser AST to its handler.

    ``database`` is the ``tinydb.Database`` composition root, accessed
    via duck-typed ``_catalog`` and ``_storage`` attributes. The
    executor never imports ``tinydb.database`` directly.
    """
    if isinstance(statement, CreateTableStatement):
        return execute_create_table(database, statement)
    if isinstance(statement, DropTableStatement):
        return execute_drop_table(database, statement)
    if isinstance(statement, CreateIndexStatement):
        return execute_create_index(database, statement)
    if isinstance(statement, DropIndexStatement):
        return execute_drop_index(database, statement)
    if isinstance(statement, InsertStatement):
        return execute_insert(database, statement)
    if isinstance(statement, UpdateStatement):
        return execute_update(database, statement)
    if isinstance(statement, DeleteStatement):
        return execute_delete(database, statement)
    if isinstance(statement, SelectStatement):
        return execute_select(database, statement)
    if isinstance(statement, BeginStatement):
        return execute_begin(database, statement)
    if isinstance(statement, CommitStatement):
        return execute_commit(database, statement)
    if isinstance(statement, RollbackStatement):
        return execute_rollback(database, statement)
    raise UnsupportedStatementError(
        f"unsupported statement type: {type(statement).__name__}"
    )


__all__ = (
    "UnsupportedStatementError",
    "execute",
    "execute_begin",
    "execute_commit",
    "execute_rollback",
    "execute_create_table",
    "execute_drop_table",
    "execute_create_index",
    "execute_drop_index",
    "execute_insert",
    "execute_update",
    "execute_delete",
)