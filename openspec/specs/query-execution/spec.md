# Query Execution Specification

## Purpose

Define the row-evaluation sublayer inside `tinydb.executor`, the SELECT execution pipeline that turns a parser AST into a `QueryResult`, the `WHERE`-driven UPDATE / DELETE execution path, and the internal-to-public error translation for the new query failures, while keeping the package's public API and zero-runtime-dependency boundaries intact.

## Requirements

### Requirement: Executor row-evaluation sublayer
The executor SHALL expose a row-evaluation sublayer that turns parser `Expression` nodes into Python-native values and booleans for a given `(row image, target schema)` pair. The sublayer MUST be reachable only through `tinydb.executor` and MUST NOT be added to the `tinydb` package-root public exports. The sublayer MAY import `tinydb.catalog` value types and the Python standard library only; it MUST NOT import `tinydb.parser` AST node modules, `tinydb.storage`, `tinydb.index`, `tinydb.transaction`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root.

#### Scenario: Module imports are restricted
- **WHEN** a boundary test enumerates the modules imported by `tinydb.executor`
- **THEN** every imported internal module is in the `catalog` boundary or is the standard library
- **THEN** the sublayer's helper functions do not pull in any `parser` AST module beyond type references that are already imported by the executor module as a whole
- **THEN** no imported module is in `cli`, `index`, `transaction`, `database`, or the package root

#### Scenario: Public surface excludes row-evaluation symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no row-evaluation helper function or internal query exception is declared as a public export

### Requirement: WHERE evaluation semantics
The row-evaluation sublayer SHALL evaluate a `WHERE` expression by recursively projecting each `Expression` child to a Python-native value drawn from the row image, applying the operator's truth table, and returning a `bool`. The sublayer MUST treat `None` as the only representable `NULL` value, MUST treat `x = NULL` / `x != NULL` / `x < NULL` / `NULL = NULL` / `NULL AND NULL` / `NULL OR NULL` as `False` rather than `True`, and MUST accept comparisons only between values that satisfy `catalog.is_type_compatible` for the target column type. When the sublayer encounters a comparison whose operands violate the column's type rule, a comparison whose left or right operand is `NULL`, an `AND` / `OR` operand that is not a `bool`, or a `NOT` operand that is not a `bool`, it SHALL raise the executor-internal `WhereEvaluationError` and SHALL NOT return a `bool`.

#### Scenario: WHERE returns True for matching INT comparison
- **WHEN** a `WHERE` clause `id = 1` is evaluated against a row whose `id` column of type `INT` holds the integer `1`
- **THEN** the sublayer returns `True`

#### Scenario: WHERE returns False for non-matching TEXT comparison
- **WHEN** a `WHERE` clause `name = 'a'` is evaluated against a row whose `name` column of type `TEXT` holds the string `'b'`
- **THEN** the sublayer returns `False`

#### Scenario: WHERE returns False for NULL comparison
- **WHEN** a `WHERE` clause `name = NULL` is evaluated against a row whose `name` column holds `None`
- **THEN** the sublayer returns `False` rather than `True`

#### Scenario: WHERE with type mismatch raises internal error
- **WHEN** a `WHERE` clause `id = 'a'` is evaluated against a row whose `id` column of type `INT` holds an integer
- **THEN** the sublayer raises `WhereEvaluationError`

#### Scenario: WHERE with non-bool AND operand raises internal error
- **WHEN** a `WHERE` clause `id = 1 AND name` is evaluated against a row whose `name` column holds a string
- **THEN** the sublayer raises `WhereEvaluationError`

### Requirement: Order-comparison helper
The row-evaluation sublayer SHALL expose a comparison helper that returns `-1`, `0`, or `+1` for two Python-native values and a target column type. The helper MUST compare `INT` values numerically, `FLOAT` values numerically, `TEXT` values in lexicographic order, and `BOOL` values as `False < True`. The helper MUST treat `None` as greater than every non-`None` value so that `NULL` rows sort last under `ASC` and first under `DESC`, matching the `NULLS LAST` default of mainstream SQL engines. When the helper encounters two values of incompatible Python types for the target column, it SHALL raise `WhereEvaluationError`.

#### Scenario: Order comparison is numeric for INT
- **WHEN** the helper compares two integer values against an `INT` column
- **THEN** it returns `-1`, `0`, or `+1` based on numeric ordering

#### Scenario: Order comparison is lexicographic for TEXT
- **WHEN** the helper compares two string values against a `TEXT` column
- **THEN** it returns `-1`, `0`, or `+1` based on lexicographic ordering

#### Scenario: NULL sorts after any non-NULL value
- **WHEN** the helper compares `None` against any non-`None` value of a compatible type
- **THEN** it returns `+1`

#### Scenario: Order comparison raises internal error on type mismatch
- **WHEN** the helper compares an integer against a string for an `INT` column
- **THEN** it raises `WhereEvaluationError`

### Requirement: Aggregate evaluation semantics
The row-evaluation sublayer SHALL compute `COUNT(*)`, `COUNT(expr)`, `SUM(expr)`, and `AVG(expr)` over a row group and SHALL raise executor-internal errors on type-incompatible or empty inputs. `COUNT(*)` SHALL return the number of rows in the group as `int`. `COUNT(expr)` SHALL return the number of rows for which `expr` evaluates to a non-`None` value as `int`. `SUM(expr)` SHALL accept only inputs whose evaluated Python type is `int` or `float` and consistent across the group; it SHALL sum the non-`None` values and SHALL raise `AggregateTypeError` when any evaluated value has an incompatible Python type. `AVG(expr)` SHALL follow the same type rules as `SUM` and SHALL additionally raise `AggregateEmptyGroupError` when the group contains zero non-`None` values for `SUM` and `AVG`. `SUM` SHALL raise `AggregateEmptyGroupError` when the group contains zero non-`None` values.

#### Scenario: COUNT star returns group size
- **WHEN** a group contains three rows and the projection is `COUNT(*)`
- **THEN** the aggregate value is the integer `3`

#### Scenario: COUNT expr excludes NULL rows
- **WHEN** a group of three rows has two rows where the projection expression evaluates to `None` and one row where it evaluates to a non-`None` value
- **THEN** `COUNT(expr)` returns the integer `1`

#### Scenario: SUM produces a numeric total
- **WHEN** a group contains three rows whose projected `INT` values are `1`, `2`, `3`
- **THEN** `SUM(expr)` returns the integer `6`

#### Scenario: SUM raises type error on incompatible values
- **WHEN** a group's projected values for a column of type `INT` include a `str`
- **THEN** the aggregate evaluation raises `AggregateTypeError`

#### Scenario: SUM raises empty-group error on all-NULL values
- **WHEN** every row in a group evaluates the projection expression to `None`
- **THEN** `SUM(expr)` raises `AggregateEmptyGroupError`

#### Scenario: AVG raises empty-group error on all-NULL values
- **WHEN** every row in a group evaluates the projection expression to `None`
- **THEN** `AVG(expr)` raises `AggregateEmptyGroupError`

### Requirement: SELECT execution pipeline
The executor SHALL implement `SELECT` through a fixed pipeline applied in this order: parse the projection list; resolve the table through the catalog (raising `UnknownTableError` on miss); materialize every row of the table through the existing storage row iterator; apply `WHERE` filtering using the row-evaluation sublayer; apply `GROUP BY` (when present, or required because the projection contains aggregates) and compute per-group aggregates; project the remaining columns for each row or group; apply `ORDER BY` (when present) using the order-comparison helper with `ASC` as default and `DESC` reversing the comparison sign; apply `OFFSET` (default `0`) and `LIMIT` (default unbounded) by slicing the resulting row sequence; and return `QueryResult(columns=<projection column names>, rows=<row value tuples>, affected_rows=0)`. The pipeline SHALL consume `storage.iter_rows` only, SHALL NOT introduce new storage APIs, and SHALL leave the database file unmodified on the success path. An empty result set MUST still return a legal `QueryResult` whose `columns` is the projection column name tuple and whose `rows` is an empty tuple.

#### Scenario: SELECT star returns all columns
- **WHEN** the executor runs a `SELECT * FROM t` against a table with columns `(id INT, name TEXT)` and three rows
- **THEN** it returns a `QueryResult` whose `columns` equals `('id', 'name')` and whose `rows` contains one tuple per row in source order

#### Scenario: SELECT projection returns named columns
- **WHEN** the executor runs a `SELECT name FROM t` against a table with columns `(id INT, name TEXT)` and three rows
- **THEN** it returns a `QueryResult` whose `columns` equals `('name',)` and whose `rows` contains the `name` value of each row in source order

#### Scenario: SELECT with WHERE filters rows
- **WHEN** the executor runs a `SELECT * FROM t WHERE id > 1` against a table with three rows whose `id` values are `1`, `2`, `3`
- **THEN** it returns a `QueryResult` whose `rows` contains exactly the rows whose `id` value is `2` and `3`

#### Scenario: SELECT with GROUP BY and aggregates
- **WHEN** the executor runs a `SELECT dept, COUNT(*) FROM t GROUP BY dept` against a table whose `dept` column has two distinct values with two rows each
- **THEN** it returns a `QueryResult` whose `columns` equals `('dept', 'COUNT(*)')` and whose `rows` contains one tuple per distinct `dept` value

#### Scenario: SELECT with ORDER BY sorts rows
- **WHEN** the executor runs a `SELECT id FROM t ORDER BY id DESC` against rows whose `id` values are `1`, `2`, `3`
- **THEN** the returned `rows` are ordered `3, 2, 1`

#### Scenario: SELECT with LIMIT and OFFSET truncates
- **WHEN** the executor runs a `SELECT id FROM t ORDER BY id ASC LIMIT 2 OFFSET 1` against rows whose `id` values are `1, 2, 3, 4`
- **THEN** the returned `rows` contain the values `2, 3`

#### Scenario: SELECT does not modify the database file
- **WHEN** the executor runs any successful `SELECT` against a `Database` whose `.db` file already contains rows
- **THEN** the `.db` file is byte-for-byte unchanged after the call returns

#### Scenario: SELECT on unknown table is rejected
- **WHEN** the executor runs a `SELECT * FROM missing` and the catalog does not register `missing`
- **THEN** the catalog raises `UnknownTableError`

### Requirement: UPDATE execution with optional WHERE
The executor SHALL implement `UPDATE` by projecting the parser assignments into Python-native values, calling `catalog.validate_update` once on the assignment list, then for each row of the target table evaluating the optional `WHERE` expression against the row image and applying the assignments to rows for which the `WHERE` evaluates to `True`. `storage.update_row` MUST be invoked only for rows that satisfied `WHERE`. The returned `QueryResult` MUST have empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows actually rewritten. When no `WHERE` clause is present, the executor MUST preserve the WP03 behavior of rewriting every row of the target table.

#### Scenario: UPDATE without WHERE rewrites every row
- **WHEN** the executor handles an `UPDATE` AST whose `where` field is `None`
- **THEN** it rewrites every row of the target table and returns `affected_rows` equal to the table row count

#### Scenario: UPDATE with WHERE rewrites only matching rows
- **WHEN** the executor handles an `UPDATE t SET name = 'x' WHERE id = 1` against a table with rows whose `id` values are `1`, `2`, `3`
- **THEN** only the row with `id = 1` is rewritten and the returned `affected_rows` equals `1`

#### Scenario: UPDATE with WHERE matching no rows returns affected_rows = 0
- **WHEN** the executor handles an `UPDATE t SET name = 'x' WHERE id = 99` and no row matches
- **THEN** the returned `affected_rows` equals `0` and no row is rewritten

#### Scenario: UPDATE type mismatch is rejected before any row change
- **WHEN** the executor handles an `UPDATE` AST whose assignment value is incompatible with the assigned column type
- **THEN** the catalog raises `TypeMismatchError` and no row is modified

### Requirement: DELETE execution with optional WHERE
The executor SHALL implement `DELETE` by iterating the target table rows, evaluating the optional `WHERE` expression against each row image, and calling `storage.delete_row` only for rows whose `WHERE` evaluates to `True`. The returned `QueryResult` MUST have empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows actually deleted. When no `WHERE` clause is present, the executor MUST preserve the WP03 behavior of deleting every row of the target table.

#### Scenario: DELETE without WHERE removes every row
- **WHEN** the executor handles a `DELETE` AST whose `where` field is `None`
- **THEN** it deletes every row of the target table and returns `affected_rows` equal to the original row count

#### Scenario: DELETE with WHERE removes only matching rows
- **WHEN** the executor handles a `DELETE FROM t WHERE id = 1` against a table with rows whose `id` values are `1`, `2`, `3`
- **THEN** only the row with `id = 1` is deleted and the returned `affected_rows` equals `1`

#### Scenario: DELETE with WHERE matching no rows returns affected_rows = 0
- **WHEN** the executor handles a `DELETE FROM t WHERE id = 99` and no row matches
- **THEN** the returned `affected_rows` equals `0` and no row is deleted

### Requirement: Query execution internal exceptions
The executor SHALL define three internal exceptions: `WhereEvaluationError`, `AggregateTypeError`, and `AggregateEmptyGroupError`. Each MUST inherit from `Exception` (NOT from the public `TinyDBError` tree), MUST be reachable only through `tinydb.executor`, and MUST NOT be added to the `tinydb` package-root public exports.

#### Scenario: Internal exceptions are not public exports
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** `WhereEvaluationError`, `AggregateTypeError`, and `AggregateEmptyGroupError` are not declared as public exports

#### Scenario: Internal exceptions are reachable via the executor module
- **WHEN** a test imports the three exceptions from `tinydb.executor`
- **THEN** the imports succeed
- **THEN** the same names are not reachable from `tinydb` directly

#### Scenario: Internal exceptions do not inherit TinyDBError
- **WHEN** any of the three internal exceptions is instantiated
- **THEN** the resulting object is not an instance of any public `TinyDBError` subclass

### Requirement: Query execution error translation
`Database.execute(sql)` SHALL translate the new executor-internal query exceptions into public `TinyDBError` subclasses through the existing `_map_internal_errors` channel and SHALL preserve the originating internal exception as `__cause__`. The translation entries SHALL be:

- `WhereEvaluationError` → `ConstraintError`
- `AggregateTypeError` → `ConstraintError`
- `AggregateEmptyGroupError` → `ConstraintError`

#### Scenario: WHERE evaluation failure surfaces as ConstraintError
- **WHEN** a `SELECT`, `UPDATE`, or `DELETE` statement's `WHERE` expression cannot be evaluated against a row
- **THEN** `Database.execute(sql)` raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `WhereEvaluationError`

#### Scenario: Aggregate type failure surfaces as ConstraintError
- **WHEN** a `SELECT` aggregate projection encounters a row whose evaluated value is incompatible with the aggregate's expected type
- **THEN** `Database.execute(sql)` raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `AggregateTypeError`

#### Scenario: Aggregate empty group surfaces as ConstraintError
- **WHEN** a `SELECT` aggregate projection computes `SUM` or `AVG` over a group with zero non-`None` rows
- **THEN** `Database.execute(sql)` raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `AggregateEmptyGroupError`

### Requirement: ORDER BY column resolution
The executor SHALL resolve every `ORDER BY` column against the SELECT projection columns and the target table's schema. If the column does not appear in either the projection list or the table schema, the executor SHALL raise the catalog-internal `UnknownColumnError`, which surfaces through the existing translation channel as `InputError` with the originating `__cause__` preserved.

#### Scenario: ORDER BY uses projection column
- **WHEN** the executor runs a `SELECT name FROM t ORDER BY name DESC` against a table that includes the `name` column
- **THEN** it orders rows by the `name` projection value

#### Scenario: ORDER BY on unknown column surfaces as InputError
- **WHEN** the executor runs a `SELECT * FROM t ORDER BY missing` and the `missing` column does not exist
- **THEN** `Database.execute(sql)` raises `InputError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `UnknownColumnError`

### Requirement: Query execution dependency direction
The row-evaluation sublayer and the new SELECT, UPDATE, and DELETE handlers SHALL stay inside `tinydb.executor`. The sublayer MUST NOT import parser AST modules beyond the type references already imported by the executor module, MUST NOT import `tinydb.storage` (it consumes rows through the existing row iterator only), MUST NOT import `tinydb.index`, `tinydb.transaction`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root. The executor MUST NOT bypass the parser to tokenize SQL on its own.

#### Scenario: New handler imports stay inside allowed boundaries
- **WHEN** a boundary test enumerates the modules imported by `tinydb.executor`
- **THEN** every imported internal module is in `parser`, `catalog`, `storage`, `errors`, or `result`
- **THEN** no imported module is in `cli`, `index`, `transaction`, `database`, or the package root

#### Scenario: Row evaluation never touches parser AST modules
- **WHEN** a boundary test inspects the imports reachable from the row-evaluation helpers
- **THEN** no `tinydb.parser` AST module is imported

### Requirement: Query execution test coverage
The change SHALL provide automated executor tests that directly exercise the SELECT pipeline (projection, WHERE, GROUP BY with aggregates, ORDER BY ASC and DESC, LIMIT and OFFSET, empty result), the WHERE-driven UPDATE and DELETE paths, every aggregate function (`COUNT(*)`, `COUNT(expr)`, `SUM`, `AVG`) with both `GROUP BY` and implicit single-group forms, and every documented query execution failure mode (`WhereEvaluationError`, `AggregateTypeError`, `AggregateEmptyGroupError`, `UnknownColumnError` from ORDER BY, unknown table). Each test SHALL provide direct evidence for at least one scenario's `THEN` clause in this specification.

#### Scenario: Query test suite is enumerated
- **WHEN** the automated executor tests for this change are collected
- **THEN** the suite includes success and failure tests for `SELECT` projection, `WHERE` filtering, `GROUP BY` with aggregates, `ORDER BY` (ASC and DESC), `LIMIT` / `OFFSET` truncation, `WHERE`-driven `UPDATE`, `WHERE`-driven `DELETE`, and every query execution failure mode listed above

#### Scenario: Query tests assert QueryResult shape
- **WHEN** a successful `SELECT` test asserts the returned `QueryResult`
- **THEN** `columns` is the ordered projection column name tuple
- **THEN** `rows` is the ordered tuple of row value tuples
- **THEN** `affected_rows` is `0`

#### Scenario: Query tests assert __cause__ preservation
- **WHEN** a query failure test triggers a `WhereEvaluationError`, `AggregateTypeError`, or `AggregateEmptyGroupError`
- **THEN** the test asserts the public `ConstraintError` carries the originating internal exception as `__cause__`

### Requirement: In-transaction SELECT reads see uncommitted writes
`executor.execute_select` SHALL acquire a transaction via `database._txn_manager.current_or_begin()` at entry. When an active transaction is in progress, `storage.iter_rows` / `read_row` / `index.search` / `index.range` SHALL consult `storage.read_through_pending(page_id)` first and return the latest in-memory bytes when present; otherwise the on-disk page cache is consulted. When no active transaction is in progress, the WP05 / WP04 read path is used unchanged. `SELECT` itself MUST NOT append any WAL record and MUST NOT modify the `.db` file.

#### Scenario: SELECT after an in-transaction INSERT returns the inserted row
- **WHEN** an active transaction is in progress, the executor has appended a new row, and a `SELECT` runs before `COMMIT`
- **THEN** the returned `QueryResult` includes the inserted row

#### Scenario: SELECT after an in-transaction UPDATE returns the updated row image
- **WHEN** an active transaction is in progress, the executor has updated a row's bytes via `update_row`, and a `SELECT` runs before `COMMIT`
- **THEN** the returned `QueryResult` reflects the updated row image

#### Scenario: SELECT after an in-transaction DELETE does not return the deleted row
- **WHEN** an active transaction is in progress, the executor has deleted a row, and a `SELECT` runs before `COMMIT`
- **THEN** the returned `QueryResult` does not include the deleted row

#### Scenario: SELECT after ROLLBACK returns the pre-BEGIN state
- **WHEN** `BEGIN ... INSERT ... ROLLBACK` runs and a subsequent `SELECT` runs without an active transaction
- **THEN** the returned `QueryResult` does not include the rolled-back row

#### Scenario: SELECT outside a transaction reads on-disk committed state
- **WHEN** no active transaction is in progress and a `SELECT` runs
- **THEN** the returned `QueryResult` reflects only the on-disk committed state and `_pending_writes` is not consulted

#### Scenario: SELECT does not modify the .db file
- **WHEN** a `SELECT` runs in or out of an active transaction
- **THEN** the `.db` file byte length and content are unchanged after the call returns

### Requirement: SELECT in autocommit does not commit or rollback
When `execute_select` invokes `TransactionManager.current_or_begin(is_explicit=False)` from a non-`Active` state, the resulting autocommit transaction MUST NOT be committed or rolled back by the executor on the success path (since SELECT does not modify state). The autocommit transaction is implicitly aborted by the next `current_or_begin(is_explicit=False)` call from the same `Database.execute` invocation (which writes a different statement that reuses the autocommit transaction) or explicitly rolled back at the end of the executor's autocommit dispatch path if no further write occurs.

#### Scenario: SELECT in autocommit does not call commit on success
- **WHEN** `Database.execute("SELECT ...")` runs without an active transaction
- **THEN** the executor returns the `QueryResult` without calling `TransactionManager.commit` on the autocommit transaction

#### Scenario: SELECT does not append any WAL record
- **WHEN** `Database.execute("SELECT ...")` runs in or out of an active transaction
- **THEN** `wal_iter_from(0)` after the call yields no records whose body decodes to any of `InsertRecord` / `UpdateRecord` / `DeleteRecord` / `CreateIndexRecord` / `DropIndexRecord` / `CommitRecord` / `AbortRecord` that originated from the SELECT