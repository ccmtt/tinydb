## 1. Parser query-extension AST nodes

- [x] 1.1 Add `CountStar`, `AggregateFunction` (`name: Literal["COUNT", "SUM", "AVG"]`, `argument: Expression`, `is_star: bool`), and `OrderByItem` (`expression: Identifier`, `direction: Literal["ASC", "DESC"]`) as frozen, positioned `AstNode` subclasses inside `tinydb.parser`. They MUST NOT be added to the `tinydb` package-root public exports.
- [x] 1.2 Extend `SelectStatement` with optional fields `group_by: Tuple[Identifier, ...] = ()`, `order_by: Tuple[OrderByItem, ...] = ()`, `limit: Optional[int] = None`, `offset: Optional[int] = None`. Existing call sites that construct `SelectStatement` MUST keep compiling with their previous positional / keyword shape.
- [x] 1.3 Add parser tests asserting the new AST node shapes, that existing WP01 SELECT AST constructions still produce equivalent fields, and that the new AST nodes are not exposed as package-root public symbols.

## 2. Parser SELECT tail-clause and aggregate grammar

- [x] 2.1 Extend the SELECT grammar in `_Parser` to accept `WHERE`, `GROUP BY <identifier>(, <identifier>)*`, `ORDER BY <identifier> [ASC|DESC] (, <identifier> [ASC|DESC])*`, `LIMIT <unsigned_int_literal>`, and `OFFSET <unsigned_int_literal>` in that fixed order after `FROM` and `WHERE`.
- [x] 2.2 Implement the `COUNT(*)`, `COUNT(expr)`, `SUM(expr)`, `AVG(expr)` projection tokens as `CountStar` / `AggregateFunction` AST nodes.
- [x] 2.3 Enforce the "aggregate projection implies `GROUP BY`" rule at parse time: a SELECT that contains any aggregate projection but no `GROUP BY` clause MUST fail with a `SQLDiagnostic(category="syntax")`.
- [x] 2.4 Enforce that `ORDER BY` keys are column identifiers (not aggregate expressions, not arbitrary expressions) and that `JOIN`, `UNION`, subqueries, `HAVING`, `DISTINCT`, and aliases fail with a `SQLDiagnostic`.
- [x] 2.5 Enforce non-negative integer literals for `LIMIT` and `OFFSET`; decimal, negative, and non-numeric literals MUST fail with a `SQLDiagnostic`.
- [x] 2.6 Confirm UPDATE and DELETE continue to accept their optional `WHERE` clause unchanged and that their AST still preserves the `None`-vs-present distinction.
- [x] 2.7 Add parser tests covering: SELECT with each individual tail clause, SELECT with all tail clauses combined, aggregate with and without `GROUP BY`, aggregate in `WHERE` (rejected), aggregate in `ORDER BY` (rejected), `LIMIT 0` accepted, `LIMIT -1` / `LIMIT 1.5` / `OFFSET 'x'` rejected, and `JOIN` / `UNION` / subquery / `HAVING` / `DISTINCT` / alias rejection.

## 3. Parser isolation and zero-runtime-dependency

- [x] 3.1 Confirm `tinydb.parser` still imports only from the Python standard library and does not import from `tinydb.executor`, `tinydb.catalog`, `tinydb.storage`, `tinydb.index`, `tinydb.transaction`, `tinydb.cli`, or `tinydb.database`.
- [x] 3.2 Confirm parsing a supported SQL statement in an empty writable directory produces no file side effect.
- [x] 3.3 Confirm `CountStar`, `AggregateFunction`, and `OrderByItem` are not reachable from the `tinydb` package root.

## 4. Executor internal query exceptions

- [x] 4.1 Define `WhereEvaluationError(Exception)`, `AggregateTypeError(Exception)`, and `AggregateEmptyGroupError(Exception)` inside `tinydb.executor`. None MUST inherit from the public `TinyDBError` tree and none MUST be exposed as package-root public symbols.
- [x] 4.2 Add tests asserting the exception hierarchy shape, the `not is TinyDBError` invariant, and the non-export invariant.

## 5. Executor row-evaluation sublayer

- [x] 5.1 Implement `evaluate_where(where_expr, row_values, schema) -> bool` inside `tinydb.executor`. Accept `None` (always `True`); support `Literal`, `Identifier`, `ParenthesizedExpression`, `UnaryExpression`, `BinaryExpression` (comparison and `AND` / `OR` / `NOT`); raise `WhereEvaluationError` on type mismatch, on `AND` / `OR` non-`bool` operands, on `NOT` non-`bool` operands, and on any `NULL` comparison (return `False` rather than `True`).
- [x] 5.2 Implement `evaluate_expression(expr, row_values, schema, *, allow_aggregates: bool) -> Any` returning Python-native values; when `allow_aggregates=False` and the expression is `CountStar` / `AggregateFunction`, raise `WhereEvaluationError`.
- [x] 5.3 Implement `aggregate_group(rows, group_keys, schema, aggregates) -> Tuple[Tuple[Any, ...], Tuple[Any, ...]]` enforcing `COUNT(*)` / `COUNT(expr)` / `SUM` / `AVG` semantics, raising `AggregateTypeError` on incompatible Python types and `AggregateEmptyGroupError` when `SUM` / `AVG` over a group has zero non-`None` values.
- [x] 5.4 Implement `compare_values_for_order(left, right, type_) -> int` with `INT` numeric, `FLOAT` numeric, `TEXT` lexicographic, `BOOL` `False < True`, and `None > any non-None` (`NULLs last`); raise `WhereEvaluationError` on type mismatch.
- [x] 5.5 Add unit tests for the helpers covering: each comparison operator on `INT` / `FLOAT` / `TEXT` / `BOOL`, NULL comparisons returning `False`, NULL ordering, AND / OR / NOT type-mismatch paths, `COUNT(*)` group size, `COUNT(expr)` excluding `None`, `SUM` / `AVG` on INT and FLOAT columns, `SUM` / `AVG` empty-group failure, `SUM` type-error on non-numeric value.

## 6. Executor SELECT execution pipeline

- [x] 6.1 Implement the SELECT handler that runs: catalog lookup (raise `UnknownTableError` on miss) → `storage.iter_rows` materialization → row-image deserialization → `WHERE` filtering via `evaluate_where` (skip when `statement.where is None`) → `GROUP BY` grouping (with aggregates when present; explicit error if `aggregate` appears without `group_by` is impossible because the parser already rejects it) → projection construction → optional `ORDER BY` stable sort via `compare_values_for_order` → optional `OFFSET` / `LIMIT` slicing → return `QueryResult(columns=<projection names>, rows=<row tuples>, affected_rows=0)`.
- [x] 6.2 Honor `SELECT *` by expanding the projection to the schema's full column list in declaration order.
- [x] 6.3 Honor `SELECT <col> (, <col>)*` by projecting only the named columns in source order.
- [x] 6.4 Make the SELECT path read-only: it MUST consume `storage.iter_rows` only and MUST NOT introduce new storage APIs; the `.db` file MUST remain byte-for-byte unchanged after a successful SELECT.
- [x] 6.5 Honor aggregate projections: compute per-group aggregates; for a SELECT without `GROUP BY` that still contains aggregates, the parser has already rejected it (see tasks §2.3), so this branch never runs.
- [x] 6.6 Resolve `ORDER BY` column names against the projection columns and the table schema; raise the catalog-internal `UnknownColumnError` when the column is in neither place.
- [x] 6.7 Add tests for: `SELECT *` shape, `SELECT <col>` shape, `SELECT WHERE` filtering, `SELECT GROUP BY` + aggregates, `SELECT ORDER BY ASC` / `DESC`, `SELECT LIMIT` / `OFFSET` truncation, `SELECT LIMIT 0` empty result, `SELECT` on unknown table, `SELECT` on unknown column in `ORDER BY`, and `SELECT` leaving the `.db` file unchanged.

## 7. Executor UPDATE handler with optional WHERE

- [x] 7.1 Modify `executor.execute_update` so that, when `statement.where is not None`, it iterates the target table rows, evaluates `evaluate_where(statement.where, row_values, schema)` per row, and calls `storage.update_row` only for rows that evaluate to `True`. The existing full-table rewrite behavior when `statement.where is None` MUST be preserved.
- [x] 7.2 Make `catalog.validate_update` run once on the assignment list (not per row) and ensure type-mismatch and NOT-NULL violations surface before any row is rewritten.
- [x] 7.3 Return `QueryResult(columns=(), rows=(), affected_rows=<rewritten count>)`.
- [x] 7.4 Add tests for: UPDATE without WHERE rewriting every row, UPDATE with WHERE rewriting only matching rows, UPDATE with WHERE matching no rows returning `affected_rows = 0`, UPDATE WHERE evaluation failure surfacing as `ConstraintError` with `__cause__` chain, and UPDATE type / NOT-NULL / unknown-column / unknown-table failure modes.

## 8. Executor DELETE handler with optional WHERE

- [x] 8.1 Modify `executor.execute_delete` so that, when `statement.where is not None`, it iterates the target table rows, evaluates `evaluate_where(statement.where, row_values, schema)` per row, and calls `storage.delete_row` only for rows that evaluate to `True`. The existing full-table delete behavior when `statement.where is None` MUST be preserved.
- [x] 8.2 Return `QueryResult(columns=(), rows=(), affected_rows=<deleted count>)`.
- [x] 8.3 Add tests for: DELETE without WHERE deleting every row, DELETE with WHERE deleting only matching rows, DELETE with WHERE matching no rows returning `affected_rows = 0`, DELETE WHERE evaluation failure surfacing as `ConstraintError` with `__cause__` chain, and DELETE on unknown table.

## 9. Database.execute error translation and SELECT handoff

- [x] 9.1 Extend `_EXECUTOR_ERROR_MAP` (or the equivalent dispatcher) with `WhereEvaluationError → ConstraintError`, `AggregateTypeError → ConstraintError`, `AggregateEmptyGroupError → ConstraintError`, all preserving `__cause__`.
- [x] 9.2 Update the unsupported-statement branch so that `SELECT` is no longer rejected (it MUST return a `QueryResult` for valid SELECT and surface documented errors for invalid SELECT); `BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` MUST still be rejected as `UnsupportedOperationError`.
- [x] 9.3 Confirm `_map_internal_errors` continues to cover catalog-internal exceptions (`DuplicateTableError`, `UnknownTableError`, `UnknownColumnError`, `InvalidColumnDefinitionError`, `ConstraintConflictError`, `TypeMismatchError`, `MissingColumnValueError`) and that parser-internal failures continue to map to `InputError` via the parser error channel.
- [x] 9.4 Add tests for each new translation entry verifying the public `TinyDBError` category and `__cause__` chain; add tests confirming `BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` still raise `UnsupportedOperationError`.

## 10. Executor isolation tests

- [x] 10.1 Extend `tests/test_module_boundaries.py` to assert `tinydb.executor` still does not import `cli`, `index`, `transaction`, `database`, or the package root; assert the row-evaluation helpers in particular do not import any `tinydb.parser` AST module beyond what the executor module already imports.
- [x] 10.2 Assert the new internal exceptions (`WhereEvaluationError`, `AggregateTypeError`, `AggregateEmptyGroupError`) are reachable only via `tinydb.executor` and not via the `tinydb` package root.
- [x] 10.3 Assert `tinydb.parser` still does not import `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`.

## 11. Database integration tests

- [x] 11.1 Add a `Database.execute("SELECT ...")` integration test asserting `QueryResult.columns`, `QueryResult.rows`, and `affected_rows = 0`; assert the `.db` file content is unchanged after the call.
- [x] 11.2 Add integration tests for `UPDATE ... WHERE ...` and `DELETE ... WHERE ...` exercising `affected_rows` correctness, the row-image update in storage, and the `__cause__` chain on WHERE evaluation failure.
- [x] 11.3 Add integration tests for `SELECT ... GROUP BY ... <aggregate>` returning the documented `QueryResult` shape and for `SUM` / `AVG` empty-group raising `ConstraintError` with `__cause__`.
- [x] 11.4 Add integration tests for `ORDER BY` (ASC and DESC), `LIMIT` / `OFFSET` boundary cases (`LIMIT 0`, `OFFSET >= len(rows)`), and `ORDER BY` on an unknown column raising `InputError` with `__cause__`.
- [x] 11.5 Add integration tests for `SELECT` on an unknown table raising `StateError` with `__cause__`.
- [x] 11.6 Add a reopen-and-rerun integration test: open a `.db` file, issue `CREATE TABLE` + multiple `INSERT`s + an UPDATE-with-WHERE + a SELECT-with-WHERE + a DELETE-with-WHERE, close, reopen, and confirm the surviving rows match expectations; confirm SELECT calls along the way never modified the file.

## 12. API contract and documentation tests

- [x] 12.1 Extend `tests/test_api_contract.py` to assert `Database.execute("SELECT ...")` returns a `QueryResult` with non-empty `columns` and ordered `rows`; assert that `Database.execute("UPDATE ... WHERE ...")` and `Database.execute("DELETE ... WHERE ...")` return `QueryResult` with empty `columns` / `rows` and the correct `affected_rows`; assert that `BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` still raise `UnsupportedOperationError`.
- [x] 12.2 Extend `tests/test_documentation.py` to assert `README.md` and `docs/architecture.md` describe the executor row-evaluation sublayer, the new SELECT / WHERE / ORDER BY / LIMIT / OFFSET / GROUP BY / aggregate capabilities, the row-evaluation boundary constraints, and the explicit "still not implemented" list (B-tree indexes, `BEGIN` / `COMMIT` / `ROLLBACK` execution, CLI / REPL, concurrency control, `JOIN` / `ALTER TABLE` / views / triggers / foreign keys).

## 13. Documentation updates

- [x] 13.1 Update `docs/architecture.md` to describe the executor row-evaluation sublayer (`evaluate_where`, `evaluate_expression`, `aggregate_group`, `compare_values_for_order`), the SELECT execution pipeline order, the new parser tail clauses and aggregate syntax, and the boundary that parser / executor / catalog / storage / index / transaction / cli / package root continue to enforce. Make the "currently supported" versus "still deferred" lists explicit, including `BEGIN` / `COMMIT` / `ROLLBACK` execution, B-tree indexes, CLI / REPL, concurrency control, `JOIN` / `ALTER TABLE` / views / triggers / foreign keys.
- [x] 13.2 Update `README.md` to add a "Reading data" section that demonstrates `SELECT`, `WHERE`, `ORDER BY`, `LIMIT` / `OFFSET`, `GROUP BY`, `COUNT` / `SUM` / `AVG`; add a "Writing data with WHERE" subsection that demonstrates `UPDATE ... WHERE` and `DELETE ... WHERE`; refresh "Current limitations" so it lists only what remains deferred and no longer lists `SELECT` / `WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY`.
- [x] 13.3 Add documentation tests asserting the new wording in both files.

## 14. Coverage and final verification

- [x] 14.1 Maintain an explicit mapping from every `query-parser-extensions` Requirement and Scenario to at least one direct automated parser test (positive parse + diagnostic + AST shape).
- [x] 14.2 Maintain an explicit mapping from every `query-execution` Requirement and Scenario to at least one direct automated executor / integration test (success path + every documented failure mode + `__cause__` chain).
- [x] 14.3 Maintain an explicit mapping from every modified `basic-dml-execution`, `sql-parser-ast`, and `database-api-contract` Requirement and Scenario to at least one direct automated test.
- [x] 14.4 Run `python3 -m unittest discover -s tests -v` and resolve every failure within this change's scope.
- [x] 14.5 Run `openspec validate wp04-add-query-sort-pagination-aggregate --strict --json` and confirm it reports `valid: true` with zero issues.
- [x] 14.6 Inspect `tinydb.parser` and `tinydb.executor` imports plus runtime dependency metadata to verify: parser does not import `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`; executor does not import `cli` / `index` / `transaction` / `database` / package root; executor's row-evaluation helpers do not import parser AST modules; no third-party runtime dependency is introduced; and the public package-root export set is unchanged (still exactly the foundation-declared set, with the new AST nodes and internal query exceptions staying out of that set).