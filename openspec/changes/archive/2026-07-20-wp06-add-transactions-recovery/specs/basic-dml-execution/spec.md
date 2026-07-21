# basic-dml-execution delta (WP06 transactions)

## MODIFIED Requirements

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