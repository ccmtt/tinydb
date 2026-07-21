# Basic DML Execution Specification

## Purpose

Define the executor that coordinates parser ASTs with the catalog and storage layers to execute the supported DDL/DML statements (`CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`) and the `Database.execute(sql)` translation pipeline that surfaces internal failures as public `TinyDBError` subclasses.

## ADDED Requirements

### Requirement: Internal query execution exceptions
The executor SHALL expose three new internal exceptions in addition to `UnsupportedStatementError`: `WhereEvaluationError`, `AggregateTypeError`, and `AggregateEmptyGroupError`. Each MUST inherit from `Exception`, MUST NOT inherit from the public `TinyDBError` tree, and MUST NOT be added to the `tinydb` package-root public exports. Detailed semantics for each exception are defined by the `query-execution` capability; this requirement fixes their location and inheritance.

#### Scenario: New internal exceptions are reachable only via the executor module
- **WHEN** a test imports the new internal exceptions from `tinydb.executor`
- **THEN** the imports succeed
- **THEN** the same names are not reachable from `tinydb` directly

#### Scenario: New internal exceptions do not inherit TinyDBError
- **WHEN** any of the three new internal exceptions is instantiated
- **THEN** the resulting object is not an instance of any public `TinyDBError` subclass

## MODIFIED Requirements

### Requirement: Supported DDL and DML statement set
The executor SHALL support the six top-level statements `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, and `SELECT`. It MUST NOT support `BEGIN`, `COMMIT`, `ROLLBACK`, or `ALTER TABLE` in this change. `SELECT` SHALL execute against existing table data via the SELECT execution pipeline defined by the `query-execution` capability and SHALL return a `QueryResult` with non-empty `columns` and an ordered `rows` tuple and `affected_rows = 0`. `UPDATE` and `DELETE` SHALL accept an optional `WHERE` clause; when `WHERE` is present, the executor MUST apply the write path only to rows for which `evaluate_where` returns `True`, and when `WHERE` is absent, the executor MUST preserve the WP03 behavior of rewriting or deleting every row of the target table. The parser SHALL accept `ORDER BY`, `LIMIT`, `OFFSET`, and `GROUP BY` clauses and aggregate projections (`COUNT(*)` / `COUNT(expr)` / `SUM(expr)` / `AVG(expr)`) on `SELECT` statements as defined by the `query-parser-extensions` capability; the executor MUST NOT reject those clauses.

#### Scenario: Supported statements are listed
- **WHEN** a caller asks the executor which top-level statements it currently handles
- **THEN** the executor reports exactly `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, and `SELECT`

#### Scenario: Unsupported statements are rejected with a sentinel
- **WHEN** the executor receives a `BEGIN`, `COMMIT`, `ROLLBACK`, or `ALTER TABLE` AST
- **THEN** the executor raises the executor-internal `UnsupportedStatementError`

#### Scenario: WHERE clause on UPDATE or DELETE is executed against filtered rows
- **WHEN** the executor receives an `UPDATE` or `DELETE` AST whose `where` field is non-`None`
- **THEN** the executor evaluates the WHERE expression against each row and applies the write path only to rows where it evaluates to `True`
- **THEN** the executor returns a `QueryResult` whose `affected_rows` equals the number of rows rewritten or deleted

#### Scenario: ORDER BY, LIMIT, OFFSET, GROUP BY, and aggregates appear on the SELECT AST
- **WHEN** a caller invokes `db.execute(sql)` whose SQL string is a `SELECT` with `ORDER BY`, `LIMIT`, `OFFSET`, `GROUP BY`, or aggregate projections
- **THEN** the parser accepts the SQL and produces a select AST with those fields populated
- **THEN** the executor processes them via the SELECT execution pipeline and returns a `QueryResult`
- **THEN** the database file on disk is not modified by the SELECT call

### Requirement: UPDATE execution
The executor SHALL implement `UPDATE` by projecting the parser assignments into an ordered Python-native assignment list, calling `catalog.validate_update(table, assignments)`, and then iterating the rows of the target table and applying each assignment to the in-memory row image. When the AST carries a non-`None` `WHERE` expression, the executor SHALL evaluate that expression against each row image and MUST call `storage.update_row` only for rows where `WHERE` returns `True`. When the AST's `WHERE` field is `None`, the executor MUST rewrite every row of the target table. The returned `QueryResult` SHALL have empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows actually rewritten.

#### Scenario: UPDATE without WHERE rewrites every row
- **WHEN** the executor handles a syntactically and semantically valid `UPDATE` AST whose `where` field is `None`
- **THEN** it rewrites every row of the target table and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows in the table

#### Scenario: UPDATE with WHERE rewrites only matching rows
- **WHEN** the executor handles `UPDATE t SET name = 'x' WHERE id = 1` against a table whose `id` column matches for exactly one row
- **THEN** it rewrites only that one row and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1`

#### Scenario: UPDATE with WHERE matching no rows returns affected_rows = 0
- **WHEN** the executor handles an `UPDATE` AST with a WHERE clause that does not match any row
- **THEN** it returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0` without modifying any row

#### Scenario: UPDATE type mismatch is rejected
- **WHEN** the executor handles an `UPDATE` AST whose assignment value is not type-compatible with the assigned column
- **THEN** the catalog raises `TypeMismatchError`
- **THEN** the executor propagates that internal error to the caller without modifying any row

#### Scenario: UPDATE NOT NULL violation is rejected
- **WHEN** the executor handles an `UPDATE` AST whose assignment sets a `NOT NULL` column to `None`
- **THEN** the catalog raises `MissingColumnValueError`
- **THEN** the executor propagates that internal error to the caller without modifying any row

#### Scenario: UPDATE on unknown column is rejected
- **WHEN** the executor handles an `UPDATE` AST whose assignment names a column that does not exist in the target table
- **THEN** the catalog raises `UnknownColumnError`
- **THEN** the executor propagates that internal error to the caller without modifying any row

#### Scenario: UPDATE on unknown table is rejected
- **WHEN** the executor handles an `UPDATE` AST whose target table is not registered in the catalog
- **THEN** the catalog raises `UnknownTableError`
- **THEN** the executor propagates that internal error to the caller without touching storage

### Requirement: DELETE execution
The executor SHALL implement `DELETE` by iterating the rows of the target table and calling `storage.delete_row` for each. When the AST carries a non-`None` `WHERE` expression, the executor SHALL evaluate that expression against each row image and MUST call `storage.delete_row` only for rows where `WHERE` returns `True`. When the AST's `WHERE` field is `None`, the executor MUST delete every row of the target table. The returned `QueryResult` SHALL have empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows actually deleted.

#### Scenario: DELETE without WHERE removes every row
- **WHEN** the executor handles a syntactically valid `DELETE` AST whose `where` field is `None`
- **THEN** it deletes every row of the target table and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows deleted

#### Scenario: DELETE with WHERE removes only matching rows
- **WHEN** the executor handles `DELETE FROM t WHERE id = 1` against a table whose `id` column matches for exactly one row
- **THEN** it deletes only that one row and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1`

#### Scenario: DELETE with WHERE matching no rows returns affected_rows = 0
- **WHEN** the executor handles a `DELETE` AST with a WHERE clause that does not match any row
- **THEN** it returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0` without deleting any row

#### Scenario: DELETE on unknown table is rejected
- **WHEN** the executor handles a `DELETE` AST whose target table is not registered in the catalog
- **THEN** the catalog raises `UnknownTableError`
- **THEN** the executor propagates that internal error to the caller without touching storage

### Requirement: Database.execute rejects unsupported statements
`Database.execute(sql)` SHALL raise `UnsupportedOperationError` (a public `TinyDBError`) for any top-level statement that is not among the six supported statements (`CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, `SELECT`). It MUST NOT raise `UnsupportedOperationError` for a syntactically and semantically valid `SELECT` statement or for an `UPDATE` or `DELETE` carrying a `WHERE` clause. When raising the error, the call MUST NOT return a fabricated empty `QueryResult` and MUST NOT mutate the database file.

#### Scenario: BEGIN / COMMIT / ROLLBACK raise UnsupportedOperationError
- **WHEN** a caller invokes `db.execute("BEGIN")`, `db.execute("COMMIT")`, or `db.execute("ROLLBACK")`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no transaction state is started or changed

#### Scenario: ALTER TABLE raises UnsupportedOperationError
- **WHEN** a caller invokes `db.execute("ALTER TABLE t ADD COLUMN x INT")`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** the table schema is unchanged

### Requirement: Database.execute translates internal catalog errors
`Database.execute(sql)` SHALL translate catalog-internal exceptions raised by the executor into the documented public `TinyDBError` subclasses and SHALL preserve the originating catalog exception as `__cause__`. The translation table is:

- `DuplicateTableError` → `ConstraintError`
- `UnknownTableError` → `StateError`
- `UnknownColumnError` → `InputError`
- `InvalidColumnDefinitionError` → `InputError`
- `ConstraintConflictError` → `ConstraintError`
- `TypeMismatchError` → `ConstraintError`
- `MissingColumnValueError` → `ConstraintError`
- `WhereEvaluationError` → `ConstraintError`
- `AggregateTypeError` → `ConstraintError`
- `AggregateEmptyGroupError` → `ConstraintError`

#### Scenario: Duplicate table raises ConstraintError
- **WHEN** a caller creates a table that already exists
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `DuplicateTableError`

#### Scenario: Unknown table raises StateError
- **WHEN** a caller drops, inserts into, updates, deletes from, or selects from a table that does not exist
- **THEN** the call raises `StateError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `UnknownTableError`

#### Scenario: Type mismatch raises ConstraintError
- **WHEN** a caller inserts or updates a value whose Python type is incompatible with the column type
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `TypeMismatchError`

#### Scenario: Unknown column raises InputError
- **WHEN** a caller inserts, updates, or `ORDER BY`s a column that does not exist in the target table
- **THEN** the call raises `InputError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `UnknownColumnError`

#### Scenario: WHERE evaluation failure raises ConstraintError
- **WHEN** a `SELECT`, `UPDATE`, or `DELETE` statement's WHERE expression cannot be evaluated against a row
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `WhereEvaluationError`

#### Scenario: Aggregate type failure raises ConstraintError
- **WHEN** a `SELECT` aggregate projection encounters a row whose evaluated value is incompatible with the aggregate's expected type
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `AggregateTypeError`

#### Scenario: Aggregate empty group raises ConstraintError
- **WHEN** a `SELECT` aggregate projection computes `SUM` or `AVG` over a group with zero non-`None` rows
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `AggregateEmptyGroupError`