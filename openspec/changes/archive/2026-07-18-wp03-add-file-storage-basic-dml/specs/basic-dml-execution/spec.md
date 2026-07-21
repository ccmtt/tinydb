## ADDED Requirements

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
The executor SHALL support the five statements `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, and `DELETE`. It MUST NOT support `SELECT`, `BEGIN`, `COMMIT`, `ROLLBACK`, or `ALTER TABLE` in this change. It MUST NOT evaluate any `WHERE` clause on `SELECT`/`UPDATE`/`DELETE`; `UPDATE` and `DELETE` SHALL apply to all rows of the target table. `ORDER BY`, `LIMIT`, `OFFSET`, and `GROUP BY` are not in this change's parser grammar; SQL strings that include them are rejected by the parser (and surface as `InputError` through `Database.execute`), not by the executor.

#### Scenario: Supported statements are listed
- **WHEN** a caller asks the executor which top-level statements it currently handles
- **THEN** the executor reports exactly `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, and `DELETE`

#### Scenario: Unsupported statements are rejected with a sentinel
- **WHEN** the executor receives a `SELECT`, `BEGIN`, `COMMIT`, `ROLLBACK`, or `ALTER TABLE` AST
- **THEN** the executor raises the executor-internal `UnsupportedStatementError`

#### Scenario: WHERE clause on a supported DML statement is rejected by the executor
- **WHEN** the executor receives a `SELECT`, `UPDATE`, or `DELETE` AST whose `where` field is non-`None`
- **THEN** the executor raises the executor-internal `UnsupportedStatementError`

#### Scenario: ORDER BY, LIMIT, OFFSET, GROUP BY do not appear in the executor's AST
- **WHEN** a caller invokes `db.execute(sql)` whose SQL string contains `ORDER BY`, `LIMIT`, `OFFSET`, or `GROUP BY`
- **THEN** the parser rejects the SQL before an AST is produced
- **THEN** the executor never observes those clauses in any incoming AST
- **THEN** `Database.execute(sql)` surfaces the parser failure as `InputError`, preserves the parser-internal `__cause__`, returns no `QueryResult`, and does not modify the database file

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

### Requirement: UPDATE execution (no WHERE)
The executor SHALL implement `UPDATE` by projecting the parser assignments into an ordered Python-native assignment list, calling `catalog.validate_update(table, assignments)`, and then iterating every row of the target table, applying each assignment to the in-memory row image, and persisting the rewritten row through `storage.update_row`. It SHALL return a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows rewritten.

#### Scenario: UPDATE without WHERE rewrites every row
- **WHEN** the executor handles a syntactically and semantically valid `UPDATE` AST that contains no `WHERE` clause
- **THEN** it rewrites every row of the target table and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows in the table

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

### Requirement: DELETE execution (no WHERE)
The executor SHALL implement `DELETE` by iterating every row of the target table and calling `storage.delete_row` for each. It SHALL return a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows deleted.

#### Scenario: DELETE without WHERE removes every row
- **WHEN** the executor handles a syntactically valid `DELETE` AST that contains no `WHERE` clause
- **THEN** it deletes every row of the target table and returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows deleted

#### Scenario: DELETE on unknown table is rejected
- **WHEN** the executor handles a `DELETE` AST whose target table is not registered in the catalog
- **THEN** the catalog raises `UnknownTableError`
- **THEN** the executor propagates that internal error to the caller without touching storage

### Requirement: Executor internal unsupported-statement error
The executor SHALL expose an `UnsupportedStatementError` internal exception that inherits from `Exception` and MUST NOT inherit from the public `TinyDBError` tree. It MUST NOT be added to the `tinydb` package-root public exports. The executor MUST raise this exception whenever it receives a top-level statement or clause it does not support.

#### Scenario: Unsupported statement raises the sentinel
- **WHEN** the executor receives a `SELECT`, `BEGIN`, `COMMIT`, `ROLLBACK`, or `ALTER TABLE` AST, or any statement AST carrying a `WHERE`, `ORDER BY`, `LIMIT`, `OFFSET`, or `GROUP BY` clause
- **THEN** it raises `UnsupportedStatementError`
- **THEN** the raised exception is not an instance of any public `TinyDBError` subclass

### Requirement: Database.execute dispatches supported statements
`Database.execute(sql)` SHALL parse the SQL into an AST, dispatch the AST through the executor, and on success return the `QueryResult` produced by the executor. The caller observes a `QueryResult` whose `columns`, `rows`, and `affected_rows` reflect the executed statement.

#### Scenario: CREATE TABLE returns an empty QueryResult
- **WHEN** a caller invokes `db.execute("CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL)")`
- **THEN** the call returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 0`
- **THEN** the database file on disk contains the registered table schema

#### Scenario: INSERT returns affected_rows = 1
- **WHEN** a caller invokes `db.execute("INSERT INTO t (id, name) VALUES (1, 'a')")` after the table exists
- **THEN** the call returns a `QueryResult` with empty `columns`, empty `rows`, and `affected_rows = 1`
- **THEN** the row is visible via `db.execute("UPDATE t SET name = 'b'")` returning `affected_rows = 1` and via a subsequent `DELETE FROM t` returning `affected_rows = 1`

#### Scenario: UPDATE and DELETE return correct affected_rows counts
- **WHEN** a table contains multiple rows and the caller invokes `db.execute("UPDATE t SET name = 'x'")` or `db.execute("DELETE FROM t")`
- **THEN** the returned `QueryResult` has empty `columns`, empty `rows`, and `affected_rows` equal to the number of rows affected

### Requirement: Database.execute rejects unsupported statements
`Database.execute(sql)` SHALL raise `UnsupportedOperationError` (a public `TinyDBError`) for any top-level statement or clause the executor reports as unsupported. It MUST NOT return a fabricated empty `QueryResult` and MUST NOT mutate the database file.

#### Scenario: SELECT raises UnsupportedOperationError
- **WHEN** a caller invokes `db.execute("SELECT * FROM t")`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no `QueryResult` is returned and no database file is modified

#### Scenario: UPDATE with WHERE raises UnsupportedOperationError
- **WHEN** a caller invokes `db.execute("UPDATE t SET name = 'x' WHERE id = 1")`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no row in the table is modified

#### Scenario: BEGIN/COMMIT/ROLLBACK raise UnsupportedOperationError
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

#### Scenario: Duplicate table raises ConstraintError
- **WHEN** a caller creates a table that already exists
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `DuplicateTableError`

#### Scenario: Unknown table raises StateError
- **WHEN** a caller drops, inserts into, updates, or deletes from a table that does not exist
- **THEN** the call raises `StateError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `UnknownTableError`

#### Scenario: Type mismatch raises ConstraintError
- **WHEN** a caller inserts or updates a value whose Python type is incompatible with the column type
- **THEN** the call raises `ConstraintError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `TypeMismatchError`

#### Scenario: Unknown column raises InputError
- **WHEN** a caller inserts or updates a column that does not exist in the target table
- **THEN** the call raises `InputError`
- **THEN** the raised exception's `__cause__` is the catalog-internal `UnknownColumnError`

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
The change SHALL provide automated executor tests that directly exercise every supported statement handler, every documented failure mode (unknown table, unknown column, type mismatch, `NOT NULL` violation, column count mismatch, duplicate table name, invalid column definition, parser syntax error, unsupported statement, storage I/O failure) and the `Database.execute(sql)` translation pipeline (including `__cause__` preservation). The boundary tests MUST also assert that `tinydb.executor` does not import the `cli`, `index`, `transaction`, `database`, or package-root boundaries and that `Database.open(path)` semantics match the documented contract. Documentation tests MUST assert that `README.md` and `docs/architecture.md` describe the executor boundary, the fact that only the five supported statements execute, and the fact that the package still has no third-party runtime dependency.

#### Scenario: Executor test suite is enumerated
- **WHEN** the automated executor tests for this change are collected
- **THEN** each requirement in this specification is matched by at least one direct test
- **THEN** the suite includes success and failure tests for every supported statement and every documented failure mode

#### Scenario: Database.execute pipeline is exercised end to end
- **WHEN** the integration tests for this change run
- **THEN** a script that opens a fresh `.db` file, issues `CREATE TABLE`, multiple `INSERT`s, an `UPDATE`, a `DELETE`, and reopens the file observes the same set of rows after reopen as before close
- **THEN** unsupported statements (`SELECT`, `WHERE`-bearing `UPDATE`/`DELETE`, `BEGIN`/`COMMIT`/`ROLLBACK`, `ALTER TABLE`) each raise `UnsupportedOperationError`

#### Scenario: Documentation describes the executor boundary
- **WHEN** a documentation test reads `README.md` and `docs/architecture.md`
- **THEN** both files describe the executor boundary, the fact that only `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, and `DELETE` execute today, and the fact that the package still has no third-party runtime dependency