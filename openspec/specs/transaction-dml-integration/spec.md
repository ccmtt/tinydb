# Transaction DML Integration Specification

## Purpose

Define the integration contract between the executor's DML / DDL handlers and the `TransactionManager` owned by `Database`. This capability governs how `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX` acquire transactions, when they call `commit` / `rollback`, how DDL inside an explicit transaction interacts with the autocommit path, and how WAL records relate to in-memory state changes.

## Requirements

### Requirement: Autocommit transaction on DML
`tinydb.executor` SHALL acquire a transaction via `TransactionManager.current_or_begin(is_explicit=False)` at the entry of every `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX` handler. When no active transaction is in progress, the returned transaction is a fresh autocommit transaction whose `is_explicit == False`. When an active explicit transaction (`is_explicit == True`) is in progress, `current_or_begin` returns the existing transaction unchanged and the executor's autocommit flag remains unset.

#### Scenario: DML without active transaction acquires an autocommit transaction
- **WHEN** `Database.execute("INSERT ...")` runs and the transaction manager is in `Idle` / `Committed` / `Aborted`
- **THEN** `TransactionManager.current_or_begin(is_explicit=False)` returns a fresh `Transaction` whose `is_explicit == False` and the WAL gains a `BeginRecord`

#### Scenario: DML inside an explicit transaction reuses the existing transaction
- **WHEN** `Database.execute("BEGIN")` has been called and `Database.execute("INSERT ...")` runs
- **THEN** `TransactionManager.current_or_begin(is_explicit=False)` returns the existing `Transaction` whose `is_explicit == True` and no new `BeginRecord` is appended

### Requirement: Autocommit commit-on-success
After a successful autocommit write statement (`INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`), the executor SHALL call `TransactionManager.commit(tx)` on the autocommit transaction. The commit flushes the in-memory dirty page buffer to the `.db` file, appends a `CommitRecord`, fsyncs the WAL, and truncates the WAL to `tx.start_lsn`.

#### Scenario: Autocommit INSERT persists on return
- **WHEN** `Database.execute("INSERT ...")` runs without an active transaction
- **THEN** the executor calls `TransactionManager.commit(tx)` after the `INSERT`, the inserted row is visible on disk after the call returns, and the WAL is truncated to `tx.start_lsn`

#### Scenario: Autocommit UPDATE persists on return
- **WHEN** `Database.execute("UPDATE ...")` runs without an active transaction
- **THEN** the executor calls `TransactionManager.commit(tx)` after the `UPDATE`, the updated rows are visible on disk after the call returns

#### Scenario: Autocommit DELETE persists on return
- **WHEN** `Database.execute("DELETE ...")` runs without an active transaction
- **THEN** the executor calls `TransactionManager.commit(tx)` after the `DELETE`, the deleted rows are not visible on disk after the call returns

#### Scenario: Autocommit CREATE INDEX persists on return
- **WHEN** `Database.execute("CREATE INDEX ...")` runs without an active transaction
- **THEN** the executor calls `TransactionManager.commit(tx)` after the `CREATE INDEX`, the new index is registered in the catalog snapshot on disk

#### Scenario: Autocommit DROP INDEX persists on return
- **WHEN** `Database.execute("DROP INDEX ...")` runs without an active transaction
- **THEN** the executor calls `TransactionManager.commit(tx)` after the `DROP INDEX`, the dropped index is no longer registered in the catalog snapshot on disk

### Requirement: Autocommit rollback-on-failure
After a failed autocommit write statement (`INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`), the executor SHALL call `TransactionManager.rollback(tx)` on the autocommit transaction before re-raising the original internal exception. The rollback clears the in-memory dirty page buffer entries for `tx.page_dirtied`, undoes the catalog registry changes, appends an `AbortRecord`, fsyncs the WAL, and truncates the WAL to `tx.start_lsn`.

#### Scenario: Autocommit INSERT failure triggers rollback
- **WHEN** `Database.execute("INSERT ...")` runs without an active transaction and the executor encounters an error (e.g., `IndexMaintenanceError` during index maintenance)
- **THEN** the executor calls `TransactionManager.rollback(tx)` and then re-raises the original exception; the inserted row is not visible on disk

#### Scenario: Autocommit CREATE INDEX failure triggers rollback
- **WHEN** `Database.execute("CREATE INDEX ...")` runs without an active transaction and `Index.build` fails mid-insert
- **THEN** the executor calls `TransactionManager.rollback(tx)` and then re-raises the original exception; the index is not registered in the catalog registry

### Requirement: Explicit transaction DML
When `Database.execute("BEGIN")` has been called and the executor processes a subsequent `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`, the executor MUST NOT call `commit()` or `rollback()` on the transaction after the statement. The transaction remains `Active` until the user calls `Database.execute("COMMIT")` or `Database.execute("ROLLBACK")`.

#### Scenario: Explicit BEGIN ... INSERT ... COMMIT makes the row visible only on COMMIT
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("INSERT ...")`, and `Database.execute("COMMIT")` run in order
- **THEN** after the `INSERT` the row is not yet visible on disk, and after the `COMMIT` the row is visible on disk and the WAL is truncated to `tx.start_lsn`

#### Scenario: Explicit BEGIN ... UPDATE ... COMMIT updates the row only on COMMIT
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("UPDATE ...")` matching at least one row, and `Database.execute("COMMIT")` run in order
- **THEN** after the `UPDATE` the row's bytes are not yet visible on disk, and after the `COMMIT` the updated bytes are visible on disk

#### Scenario: Explicit BEGIN ... DELETE ... ROLLBACK keeps the row
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("DELETE ...")` matching at least one row, and `Database.execute("ROLLBACK")` run in order
- **THEN** after the `ROLLBACK` the deleted row is still present on disk and the WAL is truncated to `tx.start_lsn`

#### Scenario: Explicit BEGIN ... CREATE INDEX ... COMMIT registers the index only on COMMIT
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("CREATE INDEX ...")`, and `Database.execute("COMMIT")` run in order
- **THEN** after the `CREATE INDEX` the new index is not yet visible on disk, and after the `COMMIT` the new index is registered in the catalog snapshot on disk

#### Scenario: Explicit BEGIN ... DROP INDEX ... ROLLBACK keeps the index
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("DROP INDEX ...")` for an existing index, and `Database.execute("ROLLBACK")` run in order
- **THEN** after the `ROLLBACK` the index is still registered in the catalog registry and the B-tree pages are still allocated

### Requirement: WAL append per write statement
Every successful autocommit or explicit-transaction write statement (`INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`) SHALL append exactly one WAL record of the corresponding kind (`InsertRecord` / `UpdateRecord` / `DeleteRecord` / `CreateIndexRecord` / `DropIndexRecord`) before applying the in-memory change. The append MUST be `fsync`-ed before the in-memory change is applied.

#### Scenario: INSERT appends an InsertRecord before the in-memory change
- **WHEN** `Database.execute("INSERT ...")` runs (autocommit or explicit) and the row is inserted successfully
- **THEN** the WAL contains exactly one `InsertRecord` for the new row, appended and fsync-ed, before the storage `append_row` call

#### Scenario: UPDATE appends an UpdateRecord before the in-memory change
- **WHEN** `Database.execute("UPDATE ...")` runs (autocommit or explicit) and at least one row matches
- **THEN** the WAL contains exactly one `UpdateRecord` per affected row, appended and fsync-ed, before the storage `update_row` call

#### Scenario: DELETE appends a DeleteRecord before the in-memory change
- **WHEN** `Database.execute("DELETE ...")` runs (autocommit or explicit) and at least one row matches
- **THEN** the WAL contains exactly one `DeleteRecord` per affected row, appended and fsync-ed, before the storage `delete_row` call

#### Scenario: CREATE INDEX appends a CreateIndexRecord before the in-memory change
- **WHEN** `Database.execute("CREATE INDEX ...")` runs (autocommit or explicit)
- **THEN** the WAL contains exactly one `CreateIndexRecord`, appended and fsync-ed, before `catalog.register_index` and `Index.build`

#### Scenario: DROP INDEX appends a DropIndexRecord before the in-memory change
- **WHEN** `Database.execute("DROP INDEX ...")` runs (autocommit or explicit)
- **THEN** the WAL contains exactly one `DropIndexRecord`, appended and fsync-ed, before `Index.drop` and `catalog.drop_index`

### Requirement: DDL inside an explicit transaction behaves as autocommit
`CREATE TABLE` and `DROP TABLE` issued between `BEGIN` and `COMMIT` / `ROLLBACK` SHALL behave as autocommit. The DDL change is committed immediately by the executor (without waiting for `COMMIT`), and `ROLLBACK` does not restore the pre-`BEGIN` state for the table.

#### Scenario: CREATE TABLE inside BEGIN ... ROLLBACK persists
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("CREATE TABLE ...")` for a new table, and `Database.execute("ROLLBACK")` run in order
- **THEN** after the `CREATE TABLE` the new table is visible on disk, and after the `ROLLBACK` the new table remains visible on disk

#### Scenario: DROP TABLE inside BEGIN ... ROLLBACK persists
- **WHEN** `Database.execute("BEGIN")`, `Database.execute("DROP TABLE ...")` for an existing table, and `Database.execute("ROLLBACK")` run in order
- **THEN** after the `DROP TABLE` the table is no longer visible on disk, and after the `ROLLBACK` the table remains dropped

### Requirement: Index maintenance is part of the write transaction
`Index.insert` / `Index.delete` / `Index.build` / `Index.drop` invoked during `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX` are part of the same transaction as the DML statement. An `IndexMaintenanceError` raised during index maintenance MUST be propagated through `TransactionManager.rollback` (which clears the dirty buffer and undoes the catalog registry change) before being translated by `Database.execute` to the public `ConstraintError` category with the originating `IndexMaintenanceError` preserved as `__cause__`.

#### Scenario: IndexMaintenanceError during INSERT triggers rollback
- **WHEN** `Index.insert` raises `IndexMaintenanceError` during an in-transaction `Database.execute("INSERT ...")` call
- **THEN** the executor calls `TransactionManager.rollback(tx)` and then raises `ConstraintError` with `__cause__ == IndexMaintenanceError`

#### Scenario: IndexMaintenanceError during CREATE INDEX triggers rollback
- **WHEN** `Index.build` raises `IndexMaintenanceError` during an in-transaction `Database.execute("CREATE INDEX ...")` call
- **THEN** the executor calls `TransactionManager.rollback(tx)` and then raises `ConstraintError` with `__cause__ == IndexMaintenanceError`
