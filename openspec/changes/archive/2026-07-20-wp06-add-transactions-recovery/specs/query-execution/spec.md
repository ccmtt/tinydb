# query-execution delta (WP06 transactions)

## ADDED Requirements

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