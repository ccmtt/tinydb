# database-api-contract delta (WP07 CLI / REPL)

## MODIFIED Requirements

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
