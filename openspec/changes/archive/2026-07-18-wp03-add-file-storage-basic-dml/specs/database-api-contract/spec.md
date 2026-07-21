## ADDED Requirements

### Requirement: Basic DDL and DML execution contract
`Database.execute(sql)` SHALL accept one SQL string and SHALL execute the supported statements `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, and `DELETE`. For these supported statements the call MUST return a `QueryResult` rather than raise `UnsupportedOperationError`. The `QueryResult` for `CREATE TABLE` and `DROP TABLE` MUST expose empty `columns`, empty `rows`, and `affected_rows = 0`; the `QueryResult` for `INSERT` MUST expose empty `columns`, empty `rows`, and `affected_rows` equal to the number of inserted rows; the `QueryResult` for `UPDATE` and `DELETE` MUST expose empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows affected. The call MUST NOT raise `UnsupportedOperationError` for any supported statement and MUST NOT fabricate an empty `QueryResult` in place of executing the statement.

#### Scenario: Supported DDL returns the documented QueryResult shape
- **WHEN** a caller invokes `db.execute(sql)` for a syntactically and semantically valid `CREATE TABLE` or `DROP TABLE`
- **THEN** the call returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0`
- **THEN** the database file on disk reflects the new schema state

#### Scenario: Supported DML returns affected_rows counts
- **WHEN** a caller invokes `db.execute(sql)` for a syntactically and semantically valid `INSERT`, `UPDATE`, or `DELETE`
- **THEN** the call returns a `QueryResult` whose `affected_rows` equals the number of rows the executor actually modified, inserted, or removed
- **THEN** the database file on disk reflects the modified row state

### Requirement: Unsupported statements and clauses remain unsupported
`Database.execute(sql)` SHALL raise `UnsupportedOperationError` (a public `TinyDBError` subclass) for any top-level statement other than the five supported statements, and for any `SELECT`, `UPDATE`, or `DELETE` whose AST contains a `WHERE` clause. The call MUST NOT return a fabricated `QueryResult` and MUST NOT mutate the database file or any internal state when raising this error. `ORDER BY`, `LIMIT`, `OFFSET`, and `GROUP BY` are not in this change's parser grammar; SQL strings that include them are rejected by the parser and surface as `InputError` (not `UnsupportedOperationError`) with the parser-internal `__cause__` preserved.

#### Scenario: SELECT remains unsupported
- **WHEN** a caller invokes `db.execute("SELECT * FROM t")`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no `QueryResult` is returned and no row, schema, or file state is modified

#### Scenario: WHERE clause on SELECT, UPDATE, DELETE is rejected
- **WHEN** a caller invokes `db.execute(sql)` whose parser AST carries a `WHERE` clause on `SELECT`, `UPDATE`, or `DELETE`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** the raised exception's `__cause__` is the executor-internal `UnsupportedStatementError`
- **THEN** no row or schema state is modified

#### Scenario: ORDER BY / LIMIT / OFFSET / GROUP BY surface as InputError
- **WHEN** a caller invokes `db.execute(sql)` whose SQL string contains `ORDER BY`, `LIMIT`, `OFFSET`, or `GROUP BY`
- **THEN** the parser rejects the SQL before any AST is produced
- **THEN** the call raises `InputError`
- **THEN** the raised exception's `__cause__` is the parser-internal `LexicalError` or `ParseError`
- **THEN** no row, schema, or file state is modified
- **THEN** the executor never observes those clauses in any incoming AST

#### Scenario: Transaction-control statements remain unsupported
- **WHEN** a caller invokes `db.execute("BEGIN")`, `db.execute("COMMIT")`, or `db.execute("ROLLBACK")`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no transaction state is started, committed, or rolled back

#### Scenario: ALTER TABLE remains unsupported
- **WHEN** a caller invokes `db.execute("ALTER TABLE ...")` (any spelling)
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no schema state is modified

### Requirement: Database lifecycle via Database.open factory
`Database` SHALL expose a `Database.open(path)` class method or factory that creates or opens the `.db` file at the given path and returns a ready-to-use `Database` instance bound to that path. The parameterless `Database()` constructor MUST NOT create or open any file. `Database.close` SHALL flush storage state to disk and release the file handle, and the class SHALL support the context-manager protocol (`__enter__` returns `self`, `__exit__` invokes `close`). Calling `Database.execute(sql)` on a `Database` instance that was constructed without `Database.open(path)` SHALL raise the public `StorageError` and MUST NOT create a file.

#### Scenario: Parameterless Database() has no filesystem effect
- **WHEN** a caller constructs `Database()` while the process is in an empty writable directory
- **THEN** no file is created or opened and the directory remains empty

#### Scenario: Database.open creates a new file
- **WHEN** a caller invokes `Database.open(path)` for a non-existent path
- **THEN** a single `.db` file is created at that path and the returned `Database` is bound to it

#### Scenario: Database.open loads an existing file
- **WHEN** a caller invokes `Database.open(path)` for an existing path previously written by this package
- **THEN** the catalog snapshot and row data from that file are loaded into memory

#### Scenario: Database.close flushes pending writes
- **WHEN** a caller invokes `db.close()` after a sequence of writes that left dirty pages
- **THEN** the `.db` file at the original path contains the latest catalog snapshot and row data
- **THEN** no temporary file remains at that path

#### Scenario: Context manager closes on exit
- **WHEN** a caller uses `with Database.open(path) as db:` and the block exits normally
- **THEN** `db.close()` is invoked and the file contains the latest state

#### Scenario: Execute on an unopened Database raises StorageError
- **WHEN** a caller constructs `Database()` and invokes `db.execute(sql)` without first calling `Database.open(path)`
- **THEN** the call raises `StorageError` whose message indicates that the database has not been opened
- **THEN** no file is created

### Requirement: Internal-to-public error translation at the execute boundary
When `Database.execute(sql)` translates an internal failure into a public `TinyDBError` subclass, the translation MUST follow the documented table:

- `DuplicateTableError` → `ConstraintError`
- `UnknownTableError` → `StateError`
- `UnknownColumnError` → `InputError`
- `InvalidColumnDefinitionError` → `InputError`
- `ConstraintConflictError` → `ConstraintError`
- `TypeMismatchError` → `ConstraintError`
- `MissingColumnValueError` → `ConstraintError`
- parser `LexicalError` / `ParseError` → `InputError`
- executor `UnsupportedStatementError` → `UnsupportedOperationError`
- storage `StorageIOError` / `CorruptDatabaseError` / other storage-internal failures → `StorageError`
- storage `RowTooLargeError` → `ConstraintError`

In every translated case the originating internal exception MUST be preserved as `__cause__` so that callers can introspect both the public category and the internal root cause. Translation MUST NOT swallow the originating exception and MUST NOT introduce a public error category not listed above.

#### Scenario: Catalog errors map to documented public categories
- **WHEN** an `execute(sql)` call rejects a request because of duplicate table registration, unknown table, unknown column, invalid column definition, constraint conflict, type mismatch, or not-null violation
- **THEN** the raised public `TinyDBError` subclass matches the documented mapping for that internal failure mode
- **THEN** the raised exception's `__cause__` is the originating internal exception

#### Scenario: Parser errors become InputError
- **WHEN** an `execute(sql)` call rejects the SQL because of a lexical or syntax error
- **THEN** the call raises `InputError`
- **THEN** the raised exception's `__cause__` is the originating parser-internal `LexicalError` or `ParseError`

#### Scenario: Unsupported statement becomes UnsupportedOperationError
- **WHEN** an `execute(sql)` call rejects the SQL because the executor reports the statement or clause as unsupported
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** the raised exception's `__cause__` is the executor-internal `UnsupportedStatementError`

#### Scenario: Storage failures become StorageError
- **WHEN** an `execute(sql)` call rejects the operation because of a storage-internal I/O failure, corrupt database, or unopened database
- **THEN** the call raises `StorageError`
- **THEN** the raised exception's `__cause__` (when an internal exception preceded the public raise) is that storage-internal exception

#### Scenario: Translation preserves the originating exception chain
- **WHEN** any internal-to-public translation occurs
- **THEN** a caller can recover both the public `TinyDBError` subclass via `except` and the originating internal exception via `__cause__`
- **THEN** the original internal exception is not lost

### Requirement: Public surface and runtime-dependency invariants are preserved
The presence of `Database.open(path)`, `Database.close`, the context-manager protocol, and the new execution behavior SHALL NOT introduce new public symbols beyond those already declared by the foundation, SHALL NOT widen the public import surface beyond `Database`, `QueryResult`, `TinyDBError`, `InputError`, `StateError`, `ConstraintError`, `StorageError`, `UnsupportedOperationError`, and `InternalError`, and SHALL NOT introduce any third-party runtime dependency. Storage, executor, catalog, parser, and new internal exception types MUST NOT be added to the `tinydb` package-root public exports by this change.

#### Scenario: Public import surface is unchanged after WP03
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** the exported public symbols remain exactly the set declared by the foundation requirement
- **THEN** no storage, executor, catalog, parser, or new internal exception symbol is declared as a public export

#### Scenario: Runtime dependency metadata is unchanged
- **WHEN** a caller inspects the package's declared runtime dependencies
- **THEN** no external runtime dependency is declared

#### Scenario: Public API contract remains the canonical entry point
- **WHEN** a caller imports and uses `tinydb.Database` after this change
- **THEN** the only ways to execute SQL, open a file, and observe results are through `Database.open(path)`, `Database.execute(sql)`, `Database.close()`, and the returned `QueryResult`
- **THEN** no internal module type is required to be imported by the caller

#### Scenario: Database.open factory does not violate the foundation construction invariant
- **WHEN** a caller imports the `tinydb` package and constructs `Database()` without arguments while the process is in an empty writable directory
- **THEN** no file is created or opened and the directory remains empty
- **WHEN** the caller subsequently invokes `Database.open(path)` on a different path
- **THEN** the parameterless `Database()` construction's zero-side-effect property remains true independently of the factory call

## MODIFIED Requirements

### Requirement: Database execution entry point
The original requirement is narrowed: `Database` SHALL expose an `execute(sql)` method that accepts one SQL string. For the five supported statements `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, and `DELETE` the call MUST return a `QueryResult` per the documented `basic-dml-execution` contract. For any other top-level statement (`SELECT`, `BEGIN`, `COMMIT`, `ROLLBACK`, `ALTER TABLE`) or for any `SELECT` / `UPDATE` / `DELETE` whose AST carries a `WHERE`, `ORDER BY`, `LIMIT`, `OFFSET`, or `GROUP BY` clause the call MUST raise `UnsupportedOperationError` (a public `TinyDBError` subclass); it MUST NOT return a fabricated `QueryResult` and MUST NOT mutate the database file or any internal state when raising this error. Calling `execute(sql)` on a `Database` instance that was not opened via `Database.open(path)` MUST raise the public `StorageError`.

#### Scenario: Supported statement returns a QueryResult
- **WHEN** a caller passes a syntactically and semantically valid `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, or `DELETE` SQL string to `Database.execute(sql)`
- **THEN** the call returns a `QueryResult` whose shape and `affected_rows` match the executor contract
- **THEN** the database file on disk reflects the executed change

#### Scenario: Unsupported statement or clause raises UnsupportedOperationError
- **WHEN** a caller passes any other top-level statement, or a `SELECT` / `UPDATE` / `DELETE` carrying a `WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` clause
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
The original requirement is narrowed: the presence of `Database`, `execute(sql)`, `QueryResult`, and the public error hierarchy SHALL establish interface contracts only. This change MUST NOT operate an index, begin or complete a transaction, provide CLI behavior, implement `SELECT` execution, or evaluate any `WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` clause. This change MAY successfully parse SQL for the five supported statements (`CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, `DELETE`) and MAY read and write database storage on behalf of those statements, but MUST NOT parse, execute, or persist any other statement or clause.

#### Scenario: Foundation invariants excluding supported DDL/DML are preserved
- **WHEN** a caller inspects the public surface and runtime behavior delivered by this change
- **THEN** no index, transaction, CLI, `SELECT`, or clause-evaluation capability is reported or observed as operational
- **THEN** the file-based persistence and the five supported DDL/DML statements are operational as documented elsewhere in this change

#### Scenario: Public API is available before remaining database features
- **WHEN** a caller imports and inspects the public API delivered by this change
- **THEN** the declared interface, result, and error contracts are available
- **THEN** the five supported DDL/DML statements operate against a `.db` file opened via `Database.open(path)`
- **THEN** `SELECT`, transaction control, indexes, and CLI behavior are not yet operational