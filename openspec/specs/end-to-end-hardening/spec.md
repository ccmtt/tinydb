# End-to-end hardening Specification

## Purpose

Define the `end-to-end-hardening` capability that validates the composed `tinydb` system exclusively through the public package-root surface (`tinydb.Database`, `tinydb.QueryResult`, `tinydb.TinyDBError` and its public subclasses) and the `python -m tinydb` process entry point. The capability proves cross-boundary invariants — persistence round-trip, crash-before-commit recovery, corrupt-WAL detection, index/full-scan parity, scale beyond the buffer pool, autocommit/explicit transaction interleaving, public error category reachability, and CLI exit-code mapping — without importing any internal `tinydb.parser` / `tinydb.catalog` / `tinydb.storage` / `tinydb.executor` / `tinydb.index` / `tinydb.transaction` / `tinydb.database` / `tinydb.cli` module. Byte-level inspection or mutation of the on-disk `.db` and `<db_path>.wal` files is permitted as an external-observer action and does not count as importing an internal module.

## Requirements

### Requirement: End-to-end tests drive only the public surface

The `end-to-end-hardening` capability SHALL be validated exclusively through the
public package-root surface (`tinydb.Database`, `tinydb.QueryResult`,
`tinydb.TinyDBError` and its public subclasses) and the `python -m tinydb`
process entry point. End-to-end test modules MUST NOT import the internal
`parser`, `catalog`, `storage`, `executor`, `index`, `transaction`, `database`,
or `cli` modules. Byte-level inspection or mutation of the on-disk `.db` and
`<db_path>.wal` files is permitted as an external-observer action and does not
count as importing an internal module.

#### Scenario: End-to-end modules import only the public root

- **WHEN** the import statements of every WP08 end-to-end test module are inspected
- **THEN** each module imports only from `tinydb` (the package root public
  symbols) and the Python standard library
- **AND** no end-to-end test module imports `tinydb.parser`, `tinydb.catalog`,
  `tinydb.storage`, `tinydb.executor`, `tinydb.index`, `tinydb.transaction`,
  `tinydb.database`, or `tinydb.cli`

#### Scenario: CLI is exercised through the process entry point

- **WHEN** the CLI is driven end-to-end
- **THEN** it is invoked as a subprocess via `sys.executable -m tinydb`
  against a database file in a temporary directory
- **AND** the assertions read only the subprocess stdout, stderr, and exit code

### Requirement: Data, schema, and indexes survive a reopen

The composed system SHALL persist table schema, row data, and index availability
across a clean `Database.close()` followed by a fresh `Database.open()` of the
same `.db` file, returning query results identical to those observed before the
close.

#### Scenario: Rows and schema survive reopen

- **WHEN** a database opens a file, creates a table, inserts rows, and calls `close()`
- **AND** a new `Database.open()` targets the same file
- **THEN** `SELECT *` returns the same `QueryResult` columns and rows in the same
  order as before the close

#### Scenario: Index remains usable after reopen

- **WHEN** an index is created and rows are inserted, then the database is closed
- **AND** the same file is reopened
- **THEN** an equality `WHERE` on the indexed column returns the correct rows via
  the index path
- **AND** a range `WHERE` on the indexed column returns the correct rows

### Requirement: Crash before commit leaves a consistent database

When a process is interrupted after WAL frames are written but before an explicit
transaction commits, reopening the same `.db` file SHALL run recovery so that the
interrupted writes are not observable and the database reflects its pre-`BEGIN`
snapshot.

#### Scenario: Abandoned uncommitted transaction is undone on reopen

- **WHEN** a database opens a file, executes `BEGIN` and one or more `INSERT`
  statements, and the `Database` handle is abandoned without calling `close()`
  (simulating an abrupt process termination)
- **AND** a new `Database.open()` targets the same file
- **THEN** the rows written inside the abandoned transaction are absent
- **AND** the reopened database reflects the state that existed before `BEGIN`

### Requirement: Corrupt WAL is reported as a public StorageError

When the `<db_path>.wal` companion file is corrupted, `Database.open()` SHALL
raise a public `StorageError` and preserve the originating internal failure as
its `__cause__`.

#### Scenario: Byte corruption in the WAL surfaces StorageError

- **WHEN** a valid `<db_path>.wal` exists and its frame header or CRC bytes are
  altered so the frame fails validation
- **AND** `Database.open()` is called on the corresponding `.db` file
- **THEN** a public `StorageError` is raised
- **AND** the raised error's `__cause__` is not `None`

### Requirement: Index and full-scan paths return identical results

For the same table and data set, a `WHERE` query routed through an index SHALL
return a `QueryResult` byte-for-byte identical (columns and row order) to the same
query evaluated by a full-table scan, and predicate shapes that are not
index-eligible SHALL fall back to the full-table scan while returning the same
results.

#### Scenario: Equality and range parity before and after CREATE INDEX

- **WHEN** an equality `WHERE` and each supported range `WHERE` (closed,
  half-open, open) are evaluated against a table with no index and the results
  are captured
- **AND** an index is then created on the queried column and the same statements
  are re-executed
- **THEN** each post-index `QueryResult` equals the corresponding pre-index
  `QueryResult` in columns and row order

#### Scenario: Non-eligible predicate falls back with identical results

- **WHEN** a predicate shape that is not index-eligible (for example a top-level
  `OR` or a `<>` comparison) is executed against a table with an index on the
  referenced column
- **THEN** the returned `QueryResult` equals the result the same predicate
  produces against the same data without the index

### Requirement: Reads and writes remain correct beyond buffer-pool capacity

The composed system SHALL return correct results when the working set exceeds the
64-page buffer-pool capacity and when index key volume forces B-tree page splits,
including after a close-and-reopen cycle.

#### Scenario: Large data set forces eviction and splits

- **WHEN** enough rows are inserted to require substantially more data pages than
  the buffer-pool capacity and to force B-tree page splits on an indexed column
- **THEN** a full-table `SELECT` returns the full inserted row count (observed as
  `len(QueryResult.rows)`, since the engine intentionally rejects a bare
  `COUNT(*)` without `GROUP BY`)
- **AND** equality and range lookups on the indexed column return the correct rows
- **AND** an `UPDATE`/`DELETE` with a `WHERE` clause reports the correct affected
  row count

#### Scenario: Large data set survives reopen

- **WHEN** the large data set is written, the database is closed, and the same
  file is reopened
- **THEN** a full-table `SELECT` still returns the full inserted row count
  (observed as `len(QueryResult.rows)`)

### Requirement: Autocommit and explicit transactions interleave correctly

The composed system SHALL preserve WP06 transaction semantics when autocommit
statements and explicit `BEGIN`/`COMMIT`/`ROLLBACK` transactions are interleaved:
committed and autocommit changes are durable, rolled-back changes leave the `.db`
snapshot unchanged, and in-transaction reads observe read-your-own-writes.

#### Scenario: Rollback after autocommit preserves only committed work

- **WHEN** an autocommit `INSERT` runs, then an explicit `BEGIN`/`INSERT`/`ROLLBACK`
  sequence runs
- **THEN** the autocommit row remains present
- **AND** the rolled-back row is absent

#### Scenario: Explicit transaction reads its own writes and commits durably

- **WHEN** an explicit `BEGIN` is followed by DML and an in-transaction `SELECT`
- **THEN** the in-transaction `SELECT` observes the uncommitted writes
- **AND** after `COMMIT`, close, and reopen, those writes are still present

### Requirement: Public error categories are reachable end-to-end

The composed system SHALL expose end-to-end evidence that `InputError`,
`StateError`, `ConstraintError`, `UnsupportedOperationError`, and `StorageError`
are each reachable through the public entry points (`Database.execute` or
`Database.open`) with the originating internal failure preserved as `__cause__`
where an internal failure is translated. `InternalError` end-to-end triggering is
out of scope for this capability because no stable black-box trigger exists
through the public surface; its translation is covered by existing unit evidence.

#### Scenario: Input, state, constraint, and unsupported categories via execute

- **WHEN** a syntactically invalid statement is executed
- **THEN** `Database.execute` raises `InputError`
- **WHEN** a statement references a table that does not exist
- **THEN** `Database.execute` raises `StateError`
- **WHEN** a statement violates a `NOT NULL`, `UNIQUE`, or `PRIMARY KEY` constraint
- **THEN** `Database.execute` raises `ConstraintError`
- **WHEN** an unsupported statement such as `ALTER TABLE` is executed
- **THEN** `Database.execute` raises `UnsupportedOperationError`

#### Scenario: Storage category via corrupt WAL preserves cause

- **WHEN** `Database.open()` is called on a file whose WAL companion is corrupted
- **THEN** a `StorageError` is raised with a non-`None` `__cause__`

### Requirement: CLI drives the full stack end-to-end

The `python -m tinydb` entry point SHALL drive the composed stack end-to-end,
rendering successful results and mapping public error categories to the
documented exit codes without importing internal modules.

#### Scenario: Batch run over stdin renders results and exits zero

- **WHEN** `python -m tinydb <db> --sql -` is invoked as a subprocess with a
  valid multi-statement SQL script on stdin
- **THEN** the process exits with code 0
- **AND** stdout contains the rendered `QueryResult` output for the statements

#### Scenario: Error category maps to the documented exit code

- **WHEN** `python -m tinydb <db> --sql -` is invoked with a script whose first
  statement raises a constraint violation
- **THEN** the process exits with code 2
- **AND** stderr contains the rendered public error

### Requirement: End-to-end documentation is present and complete

The project documentation SHALL describe the end-to-end usage, persistence, and
recovery behavior of the composed system while retaining the existing
unreachable-capability lists.

#### Scenario: README documents end-to-end usage and recovery

- **WHEN** `README.md` is inspected
- **THEN** it contains a section describing end-to-end usage, cross-session
  persistence (reopen survival), and recovery behavior
- **AND** its "Current limitations" list still enumerates the unreachable
  capabilities (for example JOIN, concurrency, network services)

#### Scenario: Architecture doc describes the hardening capability

- **WHEN** `docs/architecture.md` is inspected
- **THEN** it contains a description of how the end-to-end hardening capability
  validates existing contracts across boundaries
- **AND** its deferred-clauses list still enumerates the unreachable capabilities
