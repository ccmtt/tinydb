# Database API Contract Specification

## Purpose

Define the stable public database facade, immutable result value, and public error boundary that tinydb exposes before functional database capabilities are added.

## ADDED Requirements

### Requirement: Query-capable SELECT execution contract
`Database.execute(sql)` SHALL accept a syntactically and semantically valid `SELECT` statement and SHALL return a `QueryResult` whose `columns` is an ordered tuple of the projection column names, whose `rows` is an ordered tuple of row value tuples in projection order, and whose `affected_rows` equals `0`. The call MUST NOT raise `UnsupportedOperationError` for SELECT and MUST NOT modify the database file on the SELECT success path. Detailed SELECT pipeline semantics, aggregate semantics, ORDER BY / LIMIT / OFFSET semantics, and the row-evaluation contract are defined by the `query-execution` capability.

#### Scenario: SELECT returns a QueryResult with columns and rows
- **WHEN** a caller invokes `db.execute("SELECT id, name FROM t WHERE id > 0")` against a populated table
- **THEN** the call returns a `QueryResult` whose `columns` equals `('id', 'name')` and whose `rows` contains one tuple per matching row in projection order
- **THEN** `affected_rows` equals `0`
- **THEN** no `UnsupportedOperationError` is raised

#### Scenario: SELECT with aggregates returns a QueryResult
- **WHEN** a caller invokes `db.execute("SELECT dept, COUNT(*) FROM t GROUP BY dept")` against a populated table
- **THEN** the call returns a `QueryResult` whose `columns` equals `('dept', 'COUNT(*)')` and whose `rows` contains one tuple per distinct `dept` value
- **THEN** `affected_rows` equals `0`

#### Scenario: SELECT on unknown table surfaces as StateError
- **WHEN** a caller invokes `db.execute("SELECT * FROM missing")` and the `missing` table is not registered
- **THEN** the call raises `StateError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `UnknownTableError`

### Requirement: WHERE-driven UPDATE and DELETE execution contract
`Database.execute(sql)` SHALL accept syntactically and semantically valid `UPDATE` and `DELETE` statements carrying an optional `WHERE` clause and SHALL execute the write path only against rows whose `WHERE` evaluates to `True`. The call MUST NOT raise `UnsupportedOperationError` for `UPDATE` or `DELETE` statements that include `WHERE`, MUST NOT raise `UnsupportedOperationError` for `UPDATE` or `DELETE` statements that omit `WHERE`, and MUST NOT modify the database file when raising a translated internal error. Detailed executor semantics are defined by the `basic-dml-execution` and `query-execution` capabilities.

#### Scenario: UPDATE with WHERE returns a QueryResult
- **WHEN** a caller invokes `db.execute("UPDATE t SET name = 'x' WHERE id = 1")` against a table with a matching row
- **THEN** the call returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1`
- **THEN** no `UnsupportedOperationError` is raised

#### Scenario: DELETE with WHERE returns a QueryResult
- **WHEN** a caller invokes `db.execute("DELETE FROM t WHERE id = 1")` against a table with a matching row
- **THEN** the call returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1`
- **THEN** no `UnsupportedOperationError` is raised

#### Scenario: UPDATE / DELETE WHERE evaluation failure surfaces as ConstraintError
- **WHEN** a caller invokes `db.execute("UPDATE t SET name = 'x' WHERE id = 'a'")` and the WHERE expression cannot be evaluated
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the executor-internal `WhereEvaluationError`

## MODIFIED Requirements

### Requirement: Database execution entry point
The original requirement is narrowed again: `Database` SHALL expose an `execute(sql)` method that accepts one SQL string. For the six supported statements `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, and `SELECT` the call MUST return a `QueryResult` per the documented `basic-dml-execution` and `query-execution` contracts. `UPDATE` and `DELETE` MAY carry a `WHERE` clause; `SELECT` MAY carry `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, and `OFFSET` clauses and aggregate projections. For any other top-level statement (`BEGIN`, `COMMIT`, `ROLLBACK`, `ALTER TABLE`) the call MUST raise `UnsupportedOperationError` (a public `TinyDBError` subclass); it MUST NOT return a fabricated `QueryResult` and MUST NOT mutate the database file or any internal state when raising this error. Calling `execute(sql)` on a `Database` instance that was not opened via `Database.open(path)` MUST raise the public `StorageError`.

#### Scenario: Supported statement returns a QueryResult
- **WHEN** a caller passes a syntactically and semantically valid `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, or `SELECT` SQL string to `Database.execute(sql)`
- **THEN** the call returns a `QueryResult` whose shape and `affected_rows` match the executor contract
- **THEN** the database file on disk reflects the executed change (for write statements) or is unmodified (for `SELECT`)

#### Scenario: SELECT with WHERE / ORDER BY / LIMIT / OFFSET / GROUP BY / aggregates returns a QueryResult
- **WHEN** a caller passes a syntactically and semantically valid `SELECT` that uses `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, `OFFSET`, or aggregate projections to `Database.execute(sql)`
- **THEN** the call returns a `QueryResult` with the documented `columns`, `rows`, and `affected_rows`
- **THEN** the call does not raise `UnsupportedOperationError`

#### Scenario: UPDATE / DELETE with WHERE returns a QueryResult
- **WHEN** a caller passes a syntactically and semantically valid `UPDATE` or `DELETE` that carries a `WHERE` clause to `Database.execute(sql)`
- **THEN** the call returns a `QueryResult` whose `affected_rows` matches the number of rows actually rewritten or deleted
- **THEN** the call does not raise `UnsupportedOperationError`

#### Scenario: Unsupported top-level statement raises UnsupportedOperationError
- **WHEN** a caller passes any top-level statement other than the six supported statements to `Database.execute(sql)`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no `QueryResult` is returned and no database state or file is modified

#### Scenario: Execute on an unopened Database raises StorageError
- **WHEN** a caller constructs `Database()` without arguments and invokes `db.execute(sql)` without first calling `Database.open(path)`
- **THEN** the call raises `StorageError` whose message indicates that the database has not been opened
- **THEN** no file is created

#### Scenario: Unsupported execution error is caught through the public base
- **WHEN** `Database.execute(sql)` raises `UnsupportedOperationError`
- **THEN** a caller catching `TinyDBError` also catches that error

### Requirement: API contract does not imply database capability
The original requirement is narrowed again: the presence of `Database`, `execute(sql)`, `QueryResult`, and the public error hierarchy SHALL establish interface contracts only. This change MUST NOT operate an index, begin or complete a transaction, provide CLI behavior, or perform query-plan-based optimization. This change MAY successfully parse and execute `SELECT` statements (with `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, `OFFSET`, and aggregate projections) against existing table data via the SELECT execution pipeline, MAY evaluate `WHERE` expressions on `UPDATE` and `DELETE`, and MAY read and write database storage on behalf of the supported DDL/DML statements, but MUST NOT parse, execute, or persist any other top-level statement (`BEGIN`, `COMMIT`, `ROLLBACK`, `ALTER TABLE`).

#### Scenario: Foundation invariants excluding unsupported features are preserved
- **WHEN** a caller inspects the public surface and runtime behavior delivered by this change
- **THEN** no index, transaction, or CLI capability is reported or observed as operational
- **THEN** the file-based persistence and the six supported DDL/DML statements (`CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, `SELECT`) are operational as documented elsewhere in this change
- **THEN** SELECT executes via the row-evaluation sublayer and the SELECT execution pipeline rather than via an index or query planner

#### Scenario: Public API is available before remaining database features
- **WHEN** a caller imports and inspects the public API delivered by this change
- **THEN** the declared interface, result, and error contracts are available
- **THEN** the six supported DDL/DML statements operate against a `.db` file opened via `Database.open(path)`
- **THEN** B-tree indexes, transaction control (`BEGIN` / `COMMIT` / `ROLLBACK`), and CLI behavior are not yet operational