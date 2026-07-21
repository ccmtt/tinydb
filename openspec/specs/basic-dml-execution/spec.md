# Basic DML Execution Specification

## Purpose

Define the executor that coordinates parser ASTs with the catalog and storage layers to execute the six supported DDL/DML statements (`CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, `SELECT`) and the `Database.execute(sql)` translation pipeline that surfaces internal failures as public `TinyDBError` subclasses.

## Requirements

### Requirement: Internal executor boundary
`tinydb.executor` SHALL be an internal module boundary. Its dispatcher, statement handlers, and internal exception types MUST NOT be part of the `tinydb` package-root public exports and MUST NOT be re-exported by `Database`, `tinydb.__init__`, or any other public surface introduced by this change.

#### Scenario: Public package surface excludes executor symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no executor dispatcher, statement handler, or executor-internal exception is declared as a public export

#### Scenario: Executor types are reachable only via the internal module
- **WHEN** a test imports executor symbols from `tinydb.executor`
- **THEN** the import succeeds
- **THEN** the same names are not reachable from `tinydb` directly

### Requirement: Executor dependency direction
`tinydb.executor` MAY import from `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.errors`, and `tinydb.result` (the public value-object module that owns `QueryResult`). `tinydb.executor` MUST NOT import from or call into `tinydb.cli`, `tinydb.index`, `tinydb.transaction`, `tinydb.database`, or the package root. The executor MUST NOT bypass the parser to tokenize SQL on its own and MUST NOT bypass the catalog or storage layers to mutate state.

#### Scenario: Executor imports are inspected
- **WHEN** a test enumerates the modules imported by `tinydb.executor`
- **THEN** every imported internal module is in the `parser`, `catalog`, `storage`, `errors`, or `result` boundaries
- **THEN** no imported module is in the `cli`, `index`, `transaction`, `database`, or package-root boundary

### Requirement: Supported DDL and DML statement set
The set of top-level statements accepted by `Database.execute` SHALL be extended to include `BEGIN`, `COMMIT`, and `ROLLBACK`. The successful path for each of the three statements returns `QueryResult(columns=(), rows=(), affected_rows=0)`. `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX` SHALL each acquire a transaction via `TransactionManager.current_or_begin()` (autocommit by default; an active explicit transaction is reused unchanged). On the success path of an autocommit write statement, the executor SHALL call `commit()` on the autocommit transaction; on the failure path of an autocommit write statement, the executor SHALL call `rollback()` before re-raising. `ALTER TABLE`, `INSERT INTO ... SELECT`, views, triggers, foreign keys, `JOIN`, and any other deferred statement remain rejected with `UnsupportedOperationError`. `_EXECUTOR_ERROR_MAP` SHALL include new entries `TransactionStateError → StateError` and `TransactionConflictError → StateError`, each preserving the originating internal exception as `__cause__`. `Database.execute` SHALL continue to translate parser-internal `SQLDiagnostic` errors into `InputError`.

#### Scenario: BEGIN is accepted and returns an empty QueryResult
- **WHEN** `Database.execute("BEGIN")` runs from `Idle`
- **THEN** the result is `QueryResult(columns=(), rows=(), affected_rows=0)` and the transaction manager state becomes `Active`

#### Scenario: COMMIT is accepted and returns an empty QueryResult
- **WHEN** `Database.execute("COMMIT")` runs from `Active`
- **THEN** the result is `QueryResult(columns=(), rows=(), affected_rows=0)` and the transaction manager state becomes `Committed`

#### Scenario: ROLLBACK is accepted and returns an empty QueryResult
- **WHEN** `Database.execute("ROLLBACK")` runs from `Active`
- **THEN** the result is `QueryResult(columns=(), rows=(), affected_rows=0)` and the transaction manager state becomes `Aborted`

#### Scenario: BEGIN from Active raises StateError
- **WHEN** the transaction manager is in `Active` and `Database.execute("BEGIN")` runs
- **THEN** `Database.execute` raises `StateError` with `__cause__` set to `TransactionStateError`

#### Scenario: COMMIT from Idle raises StateError
- **WHEN** the transaction manager is in `Idle` and `Database.execute("COMMIT")` runs
- **THEN** `Database.execute` raises `StateError` with `__cause__` set to `TransactionStateError`

#### Scenario: ROLLBACK from Idle raises StateError
- **WHEN** the transaction manager is in `Idle` and `Database.execute("ROLLBACK")` runs
- **THEN** `Database.execute` raises `StateError` with `__cause__` set to `TransactionStateError`

#### Scenario: ALTER TABLE continues to raise UnsupportedOperationError
- **WHEN** `Database.execute("ALTER TABLE ...")` runs
- **THEN** `Database.execute` raises `UnsupportedOperationError`

#### Scenario: INSERT inside an explicit transaction is committed only on COMMIT
- **WHEN** `Database.execute("BEGIN")`, then `Database.execute("INSERT ...")` run before `Database.execute("COMMIT")`
- **THEN** the inserted row is NOT visible on disk until `COMMIT` runs

#### Scenario: INSERT inside an explicit transaction is rolled back on ROLLBACK
- **WHEN** `Database.execute("BEGIN")`, then `Database.execute("INSERT ...")` run before `Database.execute("ROLLBACK")`
- **THEN** the inserted row is NOT visible on disk after `ROLLBACK`

#### Scenario: Autocommit INSERT persists on return
- **WHEN** `Database.execute("INSERT ...")` runs without an active transaction
- **THEN** the inserted row is visible on disk immediately after the call returns

#### Scenario: Autocommit UPDATE persists on return
- **WHEN** `Database.execute("UPDATE ...")` runs without an active transaction
- **THEN** the updated rows are visible on disk immediately after the call returns

#### Scenario: Autocommit DELETE persists on return
- **WHEN** `Database.execute("DELETE ...")` runs without an active transaction
- **THEN** the deleted rows are not visible on disk immediately after the call returns

#### Scenario: TransactionStateError is translated to StateError
- **WHEN** a `TransactionStateError` raised inside the executor reaches `Database.execute`
- **THEN** `Database.execute` raises the public `StateError` with `__cause__` set to the originating `TransactionStateError`

#### Scenario: TransactionConflictError is translated to StateError
- **WHEN** a `TransactionConflictError` raised inside the executor reaches `Database.execute`
- **THEN** `Database.execute` raises the public `StateError` with `__cause__` set to the originating `TransactionConflictError`

### Requirement: Parser AST projection to catalog and storage
The executor SHALL consume the immutable parser AST and project its components into Python-native values, catalog enum values, and storage row bytes. The executor MUST NOT mutate parser AST nodes, MUST NOT pass parser AST nodes to the catalog layer, and MUST NOT pass parser AST nodes to the storage layer.

#### Scenario: AST fields are projected to native values
- **WHEN** the executor handles a `CREATE TABLE` AST
- **THEN** it reads `ast.table_name`, `ast.columns` (each with `name`, `type_token`, and `constraint_tokens`), and constructs `[(name, ColumnType, [ColumnConstraint])]` arguments for `catalog.create_table`
- **THEN** it never passes the AST or its child nodes into the catalog layer

#### Scenario: Storage row bytes are produced from native values
- **WHEN** the executor handles an `INSERT` or `UPDATE` AST
- **THEN** it first resolves each value or assignment to a `bool | int | float | str | None` Python value, calls `catalog.validate_insert` or `catalog.validate_update`, and only then constructs the storage row bytes
- **THEN** it never passes parser AST nodes into the storage layer

### Requirement: CREATE TABLE execution
The executor SHALL implement `CREATE TABLE` by calling `catalog.create_table(name, columns)` with Python-native `(name, ColumnType, [ColumnConstraint])` tuples derived from the parser AST. On success it SHALL register the table with the storage layer (persisting its schema bytes and row-count-zero entry) and SHALL return a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0`. It MUST NOT write any user row.

#### Scenario: Valid CREATE TABLE returns an empty QueryResult
- **WHEN** the executor handles a syntactically and semantically valid `CREATE TABLE` AST
- **THEN** it registers the table in the catalog, persists the schema entry in storage, and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0`

#### Scenario: Duplicate table name is rejected
- **WHEN** the executor handles a `CREATE TABLE` AST whose table name is already registered in the catalog
- **THEN** the catalog raises `DuplicateTableError`
- **THEN** the executor propagates that internal error to the caller without mutating storage

#### Scenario: Invalid column definition is rejected
- **WHEN** the executor handles a `CREATE TABLE` AST whose column list is empty, contains a duplicate column name, contains an unsupported type, or contains an unsupported constraint
- **THEN** the catalog raises the corresponding catalog-internal error
- **THEN** the executor propagates that internal error to the caller without registering the table

### Requirement: DROP TABLE execution
The executor SHALL implement `DROP TABLE` by calling `catalog.drop_table(name)`. On success it SHALL unregister the table from the storage layer (releasing all data pages and removing the entry from the catalog snapshot) and SHALL return a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0`.

#### Scenario: Existing table is dropped
- **WHEN** the executor handles a `DROP TABLE` AST for a currently registered table
- **THEN** it removes the table from the catalog, releases its data pages in storage, and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0`

#### Scenario: DROP TABLE on unknown name is rejected
- **WHEN** the executor handles a `DROP TABLE` AST for a name not registered in the catalog
- **THEN** the catalog raises `UnknownTableError`
- **THEN** the executor propagates that internal error to the caller without mutating storage

### Requirement: INSERT execution
The executor SHALL implement `INSERT` by projecting the parser value expressions into an ordered Python-native value list, calling `catalog.validate_insert(table, column_names, values)`, and then calling `storage.append_row(table_name, row_bytes)`. It SHALL return a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1` for a single-row insert.

#### Scenario: Single-row INSERT returns affected_rows = 1
- **WHEN** the executor handles a syntactically and semantically valid `INSERT` AST with one row of values
- **THEN** it appends the serialized row to storage and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1`

#### Scenario: INSERT with explicit column list is honored
- **WHEN** the executor handles an `INSERT` AST whose target-column list is a non-empty subset of the table columns
- **THEN** it validates the values against the target columns and persists the row with non-target columns left absent

#### Scenario: INSERT type mismatch is rejected
- **WHEN** the executor handles an `INSERT` AST whose value is not type-compatible with the target column
- **THEN** the catalog raises `TypeMismatchError`
- **THEN** the executor propagates that internal error to the caller without writing a row

#### Scenario: INSERT NOT NULL violation is rejected
- **WHEN** the executor handles an `INSERT` AST whose value is `None` for a column that declares `NOT NULL`
- **THEN** the catalog raises `MissingColumnValueError`
- **THEN** the executor propagates that internal error to the caller without writing a row

#### Scenario: INSERT column count mismatch is rejected
- **WHEN** the executor handles an `INSERT` AST whose target-column count differs from the value count (and a target-column list was supplied)
- **THEN** the catalog raises `MissingColumnValueError`
- **THEN** the executor propagates that internal error to the caller without writing a row

#### Scenario: INSERT into unknown table is rejected
- **WHEN** the executor handles an `INSERT` AST whose target table is not registered in the catalog
- **THEN** the catalog raises `UnknownTableError`
- **THEN** the executor propagates that internal error to the caller without writing a row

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

### Requirement: Internal query execution exceptions
The executor SHALL expose three new internal exceptions in addition to `UnsupportedStatementError`: `WhereEvaluationError`, `AggregateTypeError`, and `AggregateEmptyGroupError`. Each MUST inherit from `Exception`, MUST NOT inherit from the public `TinyDBError` tree, and MUST NOT be added to the `tinydb` package-root public exports. Detailed semantics for each exception are defined by the `query-execution` capability; this requirement fixes their location and inheritance.

#### Scenario: New internal exceptions are reachable only via the executor module
- **WHEN** a test imports the new internal exceptions from `tinydb.executor`
- **THEN** the imports succeed
- **THEN** the same names are not reachable from `tinydb` directly

#### Scenario: New internal exceptions do not inherit TinyDBError
- **WHEN** any of the three new internal exceptions is instantiated
- **THEN** the resulting object is not an instance of any public `TinyDBError` subclass

### Requirement: Executor internal unsupported-statement error
The executor SHALL expose an `UnsupportedStatementError` internal exception that inherits from `Exception` and MUST NOT inherit from the public `TinyDBError` tree. It MUST NOT be added to the `tinydb` package-root public exports. The executor MUST raise this exception whenever it receives a top-level statement or clause it does not support.

#### Scenario: Unsupported statement raises the sentinel
- **WHEN** the executor receives a `BEGIN`, `COMMIT`, `ROLLBACK`, or `ALTER TABLE` AST, or any statement AST carrying a `WHERE`, `ORDER BY`, `LIMIT`, `OFFSET`, or `GROUP BY` clause
- **THEN** it raises `UnsupportedStatementError`
- **THEN** the raised exception is not an instance of any public `TinyDBError` subclass

### Requirement: Database.execute dispatches supported statements
The dispatch table for `Database.execute` SHALL include `BeginStatement`, `CommitStatement`, and `RollbackStatement`. The successful path for each of the three statements returns `QueryResult(columns=(), rows=(), affected_rows=0)`. `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX` SHALL each acquire a transaction via `TransactionManager.current_or_begin()` at entry. The successful path of an autocommit write statement SHALL call `commit()` on the autocommit transaction; the failure path SHALL call `rollback()` before re-raising. The shape of the returned `QueryResult(columns, rows, affected_rows)` is unchanged for all supported statements.

#### Scenario: BEGIN dispatch returns QueryResult((), (), 0)
- **WHEN** `Database.execute("BEGIN")` runs from `Idle`
- **THEN** the executor dispatches to `execute_begin` and returns `QueryResult(columns=(), rows=(), affected_rows=0)`

#### Scenario: COMMIT dispatch returns QueryResult((), (), 0)
- **WHEN** `Database.execute("COMMIT")` runs from `Active`
- **THEN** the executor dispatches to `execute_commit` and returns `QueryResult(columns=(), rows=(), affected_rows=0)`

#### Scenario: ROLLBACK dispatch returns QueryResult((), (), 0)
- **WHEN** `Database.execute("ROLLBACK")` runs from `Active`
- **THEN** the executor dispatches to `execute_rollback` and returns `QueryResult(columns=(), rows=(), affected_rows=0)`

#### Scenario: Autocommit INSERT returns affected_rows = 1
- **WHEN** `Database.execute("INSERT ...")` runs without an active transaction and the row is inserted successfully
- **THEN** the executor returns `QueryResult(columns=(), rows=(), affected_rows=1)` and the autocommit transaction is committed before return

#### Scenario: Explicit BEGIN ... INSERT ... COMMIT sequence returns matching QueryResults
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("INSERT ...")`, `Database.execute("COMMIT")` run in order
- **THEN** the BEGIN returns `QueryResult((), (), 0)`, the INSERT returns `QueryResult((), (), 1)`, and the COMMIT returns `QueryResult((), (), 0)`

### Requirement: Database.execute rejects unsupported statements
`ALTER TABLE`, `INSERT INTO ... SELECT`, parameterized statements, multi-statement batches, views, triggers, foreign keys, `JOIN`, subqueries, `WITH` / common table expressions, and any other statement outside the documented WP06 supported set SHALL continue to raise `UnsupportedOperationError` from `Database.execute`.

#### Scenario: ALTER TABLE raises UnsupportedOperationError
- **WHEN** `Database.execute("ALTER TABLE users ADD COLUMN x INT")` runs
- **THEN** `Database.execute` raises `UnsupportedOperationError`

#### Scenario: INSERT INTO ... SELECT raises UnsupportedOperationError
- **WHEN** `Database.execute("INSERT INTO t SELECT * FROM u")` runs
- **THEN** `Database.execute` raises `UnsupportedOperationError`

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

### Requirement: Database.execute translates parser and storage errors
`Database.execute(sql)` SHALL translate parser-internal failures into `InputError` and SHALL let storage-internal failures (already subclassing the public `StorageError`) pass through unchanged. In both cases the originating internal exception SHALL be preserved as `__cause__`.

#### Scenario: Parser syntax error raises InputError
- **WHEN** a caller passes a syntactically invalid SQL string to `db.execute(sql)`
- **THEN** the call raises `InputError`
- **THEN** the raised exception's `__cause__` is the parser-internal `ParseError` or `LexicalError`

#### Scenario: Storage I/O failure surfaces as StorageError
- **WHEN** the underlying `.db` file cannot be read or written because of a storage-internal I/O failure
- **THEN** the call raises `StorageError`
- **THEN** the raised exception's `__cause__` (when an internal exception preceded it) is that storage-internal exception

### Requirement: Database.open and lifecycle
`Database` SHALL expose a `Database.open(path)` factory that creates or opens the `.db` file at the given path and returns a ready-to-use `Database` instance. `Database()` constructed without arguments SHALL NOT open or create any file. `Database.close` SHALL flush storage and release the file handle, and the class SHALL support the context-manager protocol (`__enter__` / `__exit__` invoking `close`). Calling `Database.execute(sql)` on a `Database` that was not opened SHALL raise `StorageError("database not opened")`.

#### Scenario: Database() does not open a file
- **WHEN** a caller constructs `Database()` without arguments while the process is in an empty writable directory
- **THEN** no file is created or opened and the directory remains empty

#### Scenario: Database.open(path) creates a new file
- **WHEN** a caller invokes `Database.open(path)` for a non-existent path while the process is in an empty writable directory
- **THEN** a single `.db` file is created at that path
- **THEN** the returned `Database` is ready to accept `execute(sql)` calls

#### Scenario: Database.open(path) loads an existing file
- **WHEN** a caller invokes `Database.open(path)` for an existing path previously written by this package
- **THEN** the catalog snapshot and row data from that file are loaded into memory
- **THEN** the returned `Database` reflects the previously registered tables and rows

#### Scenario: Database.close flushes dirty pages
- **WHEN** a caller invokes `db.close()` after a sequence of dirty writes
- **THEN** the `.db` file at the original path contains the latest catalog snapshot and row data
- **THEN** no temporary file remains at that path

#### Scenario: Database supports context manager
- **WHEN** a caller uses `with Database.open(path) as db:` and the block exits normally
- **THEN** `db.close()` is invoked and the `.db` file at `path` contains the latest state

#### Scenario: Database.close is idempotent
- **WHEN** a caller invokes `db.close()` once and then invokes `db.close()` a second time on the same `Database` instance
- **THEN** neither call raises
- **THEN** the `.db` file at the original path remains intact and contains the latest state

#### Scenario: Execute after close is rejected
- **WHEN** a caller invokes `db.close()` on a `Database` returned by `Database.open(path)` and then invokes `db.execute(sql)` on the same instance
- **THEN** the call raises `StorageError` whose message indicates that the database has been closed
- **THEN** no file is created or reopened

#### Scenario: Execute on an unopened Database is rejected
- **WHEN** a caller constructs `Database()` and invokes `db.execute(sql)` without first calling `Database.open(path)`
- **THEN** the call raises `StorageError` whose message indicates that the database has not been opened
- **THEN** no file is created

### Requirement: Basic DML test coverage
The change SHALL provide automated executor tests that directly exercise every supported statement handler, every documented failure mode (unknown table, unknown column, type mismatch, `NOT NULL` violation, column count mismatch, duplicate table name, invalid column definition, parser syntax error, unsupported statement, storage I/O failure) and the `Database.execute(sql)` translation pipeline (including `__cause__` preservation). The boundary tests MUST also assert that `tinydb.executor` does not import the `cli`, `index`, `transaction`, `database`, or package-root boundaries and that `Database.open(path)` semantics match the documented contract. Documentation tests MUST assert that `README.md` and `docs/architecture.md` describe the executor boundary, the fact that only the six supported statements execute, and the fact that the package still has no third-party runtime dependency.

#### Scenario: Executor test suite is enumerated
- **WHEN** the automated executor tests for this change are collected
- **THEN** each requirement in this specification is matched by at least one direct test
- **THEN** the suite includes success and failure tests for every supported statement and every documented failure mode

#### Scenario: Database.execute pipeline is exercised end to end
- **WHEN** the integration tests for this change run
- **THEN** a script that opens a fresh `.db` file, issues `CREATE TABLE`, multiple `INSERT`s, an `UPDATE`, a `DELETE`, and reopens the file observes the same set of rows after reopen as before close
- **THEN** unsupported statements (`BEGIN`/`COMMIT`/`ROLLBACK`, `ALTER TABLE`) each raise `UnsupportedOperationError`

#### Scenario: Documentation describes the executor boundary
- **WHEN** a documentation test reads `README.md` and `docs/architecture.md`
- **THEN** both files describe the executor boundary, the fact that only `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`, and `SELECT` execute today, and the fact that the package still has no third-party runtime dependency