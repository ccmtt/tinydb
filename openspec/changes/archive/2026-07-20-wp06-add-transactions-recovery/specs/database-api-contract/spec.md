# database-api-contract delta (WP06 transactions)

## MODIFIED Requirements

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

### Requirement: API contract does not imply database capability

The reachable capabilities of `tinydb` SHALL be extended to include `BEGIN` / `COMMIT` / `ROLLBACK`, transactional `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`, in-transaction `SELECT` read-your-own-writes, and crash recovery on `Database.open`. The unreachable capabilities MUST remain: concurrent writers / file locking / multi-process safety / MVCC / isolation levels / `SAVEPOINT` / nested transactions / DDL inside an explicit transaction (DDL still runs as autocommit, and `ROLLBACK` does not undo a `CREATE TABLE` or `DROP TABLE`), `ALTER TABLE`, views, triggers, foreign keys, `JOIN`, subqueries, `INSERT INTO ... SELECT`, parameterized statements, multi-statement batches, CLI / REPL, and network services.

#### Scenario: Reachable capabilities include BEGIN / COMMIT / ROLLBACK
- **WHEN** `Database.execute("BEGIN")` / `"COMMIT"` / `"ROLLBACK"` runs
- **THEN** each call returns `QueryResult(columns=(), rows=(), affected_rows=0)` and is not translated to `UnsupportedOperationError`

#### Scenario: Unreachable capabilities remain rejected
- **WHEN** any of `ALTER TABLE`, `INSERT INTO ... SELECT`, subqueries, parameterized statements, multi-statement batches, network services, or CLI / REPL is invoked
- **THEN** the call is rejected with `UnsupportedOperationError` (or `StorageError` for `Database.execute` on an unopened instance)

#### Scenario: DDL inside BEGIN ... ROLLBACK behaves as autocommit
- **WHEN** `Database.execute("BEGIN")` is followed by `Database.execute("CREATE TABLE ...")` or `Database.execute("DROP TABLE ...")` and then `Database.execute("ROLLBACK")`
- **THEN** the `CREATE TABLE` / `DROP TABLE` has already taken effect when the `ROLLBACK` runs, the catalog registry reflects the DDL change, and `ROLLBACK` does not restore the pre-`BEGIN` state for the table