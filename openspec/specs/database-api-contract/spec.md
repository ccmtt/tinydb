# Database API Contract Specification

## Purpose

Define the stable public database facade, immutable result value, and public error boundary that tinydb exposes before functional database capabilities are added.

## Requirements

### Requirement: Stable public import surface
The `tinydb` package root SHALL publicly expose `Database`, `QueryResult`, `TinyDBError`, `InputError`, `StateError`, `ConstraintError`, `StorageError`, `UnsupportedOperationError`, and `InternalError`. Internal parser, catalog, storage, executor, index, transaction, and CLI types MUST NOT be part of the package-root public surface.

#### Scenario: Caller imports public API symbols
- **WHEN** a caller imports each declared public symbol from `tinydb`
- **THEN** every import succeeds without importing an internal implementation type directly

#### Scenario: Caller inspects the package-root public surface
- **WHEN** a caller inspects the symbols declared public by the package root
- **THEN** internal module-specific types are not declared as public exports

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

### Requirement: Database execution entry point
`Database.execute(sql)` SHALL accept `BEGIN`, `COMMIT`, and `ROLLBACK` as supported top-level statements. The successful path for each of the three statements returns `QueryResult(columns=(), rows=(), affected_rows=0)`. `ALTER TABLE`, `INSERT INTO ... SELECT`, parameterized statements, multi-statement batches, views, triggers, foreign keys, `JOIN`, subqueries, and any other deferred statement remain rejected with `UnsupportedOperationError`. The dispatch table SHALL include `BeginStatement`, `CommitStatement`, and `RollbackStatement`.

#### Scenario: BEGIN is accepted and returns QueryResult((), (), 0)
- **WHEN** `Database.execute("BEGIN")` runs from `Idle`
- **THEN** the executor returns `QueryResult(columns=(), rows=(), affected_rows=0)` and the transaction manager transitions to `Active`

#### Scenario: COMMIT is accepted and returns QueryResult((), (), 0)
- **WHEN** `Database.execute("COMMIT")` runs from `Active`
- **THEN** the executor returns `QueryResult(columns=(), rows=(), affected_rows=0)` and the transaction manager transitions to `Committed`

#### Scenario: ROLLBACK is accepted and returns QueryResult((), (), 0)
- **WHEN** `Database.execute("ROLLBACK")` runs from `Active`
- **THEN** the executor returns `QueryResult(columns=(), rows=(), affected_rows=0)` and the transaction manager transitions to `Aborted`

#### Scenario: Unsupported top-level statement still raises UnsupportedOperationError
- **WHEN** `Database.execute("ALTER TABLE users ADD COLUMN x INT")` runs
- **THEN** `Database.execute` raises `UnsupportedOperationError`

#### Scenario: Execute on an unopened Database raises StorageError
- **WHEN** `Database.execute("SELECT 1")` runs before `Database.open(...)` was called
- **THEN** `Database.execute` raises the public `StorageError` category

#### Scenario: Unsupported execution error is caught through the public base
- **WHEN** `Database.execute("ALTER TABLE ...")` raises `UnsupportedOperationError`
- **THEN** a caller that catches `TinyDBError` catches the exception

### Requirement: Database.open and lifecycle
`Database.open(path)` SHALL, after constructing the `Storage` instance and before the catalog snapshot reload, construct a `TransactionManager` (with the storage and catalog references wired in) and call `TransactionManager.recover()`. If `<db_path>.wal` does not exist, `recover()` is a no-op (preserving the WP05 behavior on a fresh `.db`). If `recover()` raises `WALCorruptError`, `Database.open` MUST close the storage handle and re-raise the translated public `StorageError` with `__cause__` set. After `recover()` returns successfully, `<db_path>.wal` is empty.

#### Scenario: Database.open on a fresh .db skips recover
- **WHEN** `Database.open(path)` opens a `.db` file with no companion `<db_path>.wal`
- **THEN** `TransactionManager.recover()` is a no-op and `Database.open` returns a ready-to-use `Database`

#### Scenario: Database.open on a .db with an interrupted transaction recovers
- **WHEN** `Database.open(path)` opens a `.db` file whose companion `<db_path>.wal` contains a `BeginRecord` followed by an `InsertRecord` and no `CommitRecord` / `AbortRecord`
- **THEN** `TransactionManager.recover()` undoes the interrupted transaction, the `.db` file reflects the pre-`BeginRecord` state, and `<db_path>.wal` is truncated to `0`

#### Scenario: Database.open on a .db with a committed-but-unflushed transaction redos
- **WHEN** `Database.open(path)` opens a `.db` file whose companion `<db_path>.wal` contains a `BeginRecord` followed by an `InsertRecord` and a `CommitRecord`
- **THEN** `TransactionManager.recover()` replays the `InsertRecord`, calls `storage.flush()`, and truncates `<db_path>.wal` past the `CommitRecord`

#### Scenario: Database.open on a corrupt WAL raises StorageError
- **WHEN** `Database.open(path)` opens a `.db` file whose companion `<db_path>.wal` has a CRC mismatch
- **THEN** `Database.open` raises the public `StorageError` with `__cause__` set to the originating `WALCorruptError`

### Requirement: Query execution error translation
The error translation table maintained by `Database.execute` SHALL be extended with new entries `TransactionStateError → StateError` and `TransactionConflictError → StateError`. Each new entry preserves the originating internal exception as `__cause__`. `SQLDiagnostic` (parser syntax errors) remains translated to `InputError`. `UnsupportedOperationError` remains the translation for `UnsupportedStatementError` and any statement outside the documented supported set.

#### Scenario: TransactionStateError surfaces as StateError
- **WHEN** `TransactionManager.begin` raises `TransactionStateError` because the manager is already in `Active`
- **THEN** `Database.execute` raises `StateError` with `__cause__ == TransactionStateError`

#### Scenario: TransactionConflictError surfaces as StateError
- **WHEN** `TransactionManager.commit` raises `TransactionConflictError` because the underlying `.db` flush failed
- **THEN** `Database.execute` raises `StateError` with `__cause__ == TransactionConflictError`

#### Scenario: SQLDiagnostic surfaces as InputError
- **WHEN** a `SQLDiagnostic` raised inside the parser reaches `Database.execute`
- **THEN** `Database.execute` raises `InputError`

### Requirement: Unified immutable query result
`QueryResult` SHALL be a public immutable value object with `columns`, `rows`, and `affected_rows` fields. `columns` SHALL be an ordered read-only sequence of column names, `rows` SHALL be an ordered read-only sequence of rows whose values remain in column order, and `affected_rows` SHALL be a non-negative integer. A result MAY use empty `columns` or `rows` when that information does not apply, but MUST NOT expose executor or storage objects through these fields.

#### Scenario: Query-shaped result is represented
- **WHEN** a `QueryResult` is created with ordered columns and multiple rows
- **THEN** the result preserves column order, row order, and value-to-column position

#### Scenario: Data-modification-shaped result is represented
- **WHEN** a `QueryResult` is created for an operation with no returned rows and a non-zero affected-row count
- **THEN** `columns` and `rows` can be empty and `affected_rows` exposes that count

#### Scenario: Caller attempts to mutate a result
- **WHEN** a caller attempts to replace a `QueryResult` field or mutate its exposed column or row sequences
- **THEN** the mutation is rejected or cannot alter the result

#### Scenario: Invalid column name is rejected
- **WHEN** a caller constructs a `QueryResult` with any column name that is not a string
- **THEN** construction raises `InputError`

#### Scenario: Row width mismatch is rejected
- **WHEN** a caller constructs a `QueryResult` with a row whose value count differs from the column count
- **THEN** construction raises `InputError`

### Requirement: Public error hierarchy
The public `TinyDBError` hierarchy (`InputError`, `StateError`, `ConstraintError`, `StorageError`, `UnsupportedOperationError`, `InternalError`) SHALL remain the single set of error types exposed at the package root. New internal exceptions (`TransactionStateError`, `TransactionConflictError`, `WALCorruptError`) MUST remain internal to their owning modules and MUST be translated to the public categories at the `Database.execute` / `Database.open` boundary.

#### Scenario: Public package surface still contains only declared types
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** only `Database`, `QueryResult`, `TinyDBError`, and `TinyDBError`'s declared subclasses are exported

#### Scenario: TransactionStateError is translated to StateError
- **WHEN** a `TransactionStateError` reaches `Database.execute`
- **THEN** the caller-visible exception is `StateError` and `TransactionStateError` is reachable only via `tinydb.transaction`

#### Scenario: TransactionConflictError is translated to StateError
- **WHEN** a `TransactionConflictError` reaches `Database.execute`
- **THEN** the caller-visible exception is `StateError` and `TransactionConflictError` is reachable only via `tinydb.transaction`

#### Scenario: WALCorruptError is translated to StorageError
- **WHEN** a `WALCorruptError` reaches `Database.open`
- **THEN** the caller-visible exception is `StorageError` and `WALCorruptError` is reachable only via `tinydb.storage`

### Requirement: Internal failures preserve diagnostics at the public boundary
When a future internal module failure crosses the `Database` boundary, the database API SHALL expose an appropriate public `TinyDBError` category and SHALL preserve the originating exception as its exception cause. Raw internal exception types MUST NOT be the only observable error at that boundary.

#### Scenario: Internal failure is translated
- **WHEN** an internal failure crosses the public `Database` boundary
- **THEN** the caller observes an appropriate `TinyDBError` category with the originating exception retained as its cause

### Requirement: API contract does not imply database capability
The reachable capabilities of `tinydb` SHALL be extended to include `BEGIN` / `COMMIT` / `ROLLBACK`, transactional `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`, in-transaction `SELECT` read-your-own-writes, crash recovery on `Database.open`, and a CLI / REPL that adapts command-line input to the public `Database` API. The CLI is exposed as a `tinydb` console script (after `pip install .`) and as `python -m tinydb <db_path>`. The REPL runs an interactive SQL prompt (`tinydb> ` in single-line mode, `tinydb*> ` while a `BEGIN` ... `COMMIT` / `ROLLBACK` block is in progress) and routes every input line through `Database.execute`; the batch mode (`--sql <file>` / `--sql -`) splits the input on `;` and routes each statement through `Database.execute`. The unreachable capabilities MUST remain: concurrent writers / file locking / multi-process safety / MVCC / isolation levels / `SAVEPOINT` / nested transactions / DDL inside an explicit transaction (DDL still runs as autocommit, and `ROLLBACK` does not undo a `CREATE TABLE` or `DROP TABLE`), `ALTER TABLE`, views, triggers, foreign keys, `JOIN`, subqueries, `INSERT INTO ... SELECT`, parameterized statements, multi-statement batches, and network services. The CLI is a thin adapter over the public API; it does not introduce a new SQL dialect, a new connection protocol, a new remote endpoint, a new authentication layer, or a new command sub-language. `Database.execute` continues to reject every deferred statement with `UnsupportedOperationError`; the CLI does not modify that behavior.

#### Scenario: Reachable capabilities include BEGIN / COMMIT / ROLLBACK
- **WHEN** `Database.execute("BEGIN")` / `"COMMIT"` / `"ROLLBACK"` runs
- **THEN** each call returns `QueryResult(columns=(), rows=(), affected_rows=0)` and is not translated to `UnsupportedOperationError`

#### Scenario: Reachable capabilities include CLI / REPL entry points
- **WHEN** a user runs `tinydb <db_path>` (the installed console script) or `python -m tinydb <db_path>` (the `__main__` entry point)
- **THEN** the CLI starts the REPL or batch mode against the supplied database path

#### Scenario: REPL routes statements through Database.execute
- **WHEN** the REPL reads a SQL line from stdin
- **THEN** the line is sent to `Database.execute` and the `QueryResult` (or `TinyDBError`) is rendered to stdout (or stderr)

#### Scenario: Batch mode routes statements through Database.execute
- **WHEN** batch mode reads a statement from the `--sql` file or stdin
- **THEN** the statement is sent to `Database.execute` and the `QueryResult` (or `TinyDBError`) is rendered to stdout (or stderr)

#### Scenario: Unreachable capabilities remain rejected
- **WHEN** any of `ALTER TABLE`, `INSERT INTO ... SELECT`, subqueries, parameterized statements, multi-statement batches, network services, or any other deferred statement is invoked
- **THEN** the call is rejected with `UnsupportedOperationError` (or `StorageError` for `Database.execute` on an unopened instance) regardless of whether the call originates from the REPL, the batch mode, or a direct `Database.execute` call

#### Scenario: CLI does not introduce a new SQL dialect
- **WHEN** the REPL or batch mode receives an `ALTER TABLE` statement
- **THEN** the same `UnsupportedOperationError` is raised as it would be from a direct `Database.execute` call

#### Scenario: DDL inside BEGIN ... ROLLBACK behaves as autocommit
- **WHEN** `Database.execute("BEGIN")` is followed by `Database.execute("CREATE TABLE ...")` or `Database.execute("DROP TABLE ...")` and then `Database.execute("ROLLBACK")`
- **THEN** the `CREATE TABLE` / `DROP TABLE` has already taken effect when the `ROLLBACK` runs, the catalog registry reflects the DDL change, and `ROLLBACK` does not restore the pre-`BEGIN` state for the table

#### Scenario: CLI does not modify Database.execute behavior
- **WHEN** a test compares the behavior of `Database.execute("SELECT 1")`, `Database.execute("ALTER TABLE ...")` , `Database.execute("BEGIN")`, and `Database.execute("COMMIT")` before and after the CLI change
- **THEN** the outputs and exception types are identical