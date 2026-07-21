# Architecture

## Public boundary

`Database` is the composition root. Callers use the public package API rather
than assembling internal modules. `QueryResult` and the public
`TinyDBError` hierarchy are implementation-neutral values shared by later
changes.

## Internal boundaries

- `parser`: converts one supported SQL statement into internal positioned
  tokens and an immutable syntax AST; it does not access catalog, storage,
  index, transaction, executor, CLI, or `Database` behavior. WP06 added
  `BeginStatement`, `CommitStatement`, and `RollbackStatement` to the
  AST so `BEGIN` / `COMMIT` / `ROLLBACK` parse as first-class statements
  rather than reaching the executor through a sentinel rejection.
- `catalog`: owns schema and metadata models; it does not execute SQL or
  access data pages. It owns the immutable table, column, type
  (`INT`/`FLOAT`/`TEXT`/`BOOL`), and constraint (`PRIMARY KEY`,
  `NOT NULL`, `UNIQUE`) value objects, the in-memory table registry,
  name resolution for tables and columns, and value-type validation
  entry points for `INSERT` and `UPDATE`.
- `storage`: owns single-file page-based persistence. It does not parse SQL
  or call into parser, executor, catalog, index, transaction, CLI, or
  `Database`. It exposes fixed 4 KB pages, slot-directory record layout,
  file header (`TINYDB\x00\x01` magic + version 1), atomic flush via
  temporary file + `fsync` + rename, and a 64-page FIFO buffer pool with
  dirty-page flush on eviction. WP06 appended three WAL primitives —
  `wal_append(record_bytes)`, `wal_truncate(lsn)`, `wal_iter_from(lsn)` —
  and a per-transaction `_pending_writes` dirty buffer with `mark_dirty`,
  `read_through_pending`, and `clear_pending_writes` accessors so that
  in-transaction page mutations are buffered until `commit` (when the
  buffer is flushed into the page cache and then to disk) or until
  `rollback` (when the buffer is discarded). The storage layer also
  exposes `wal_exists()` so `TransactionManager.recover()` can short-circuit
  on the no-WAL path.
- `executor`: coordinates parser, catalog, storage, index, transaction, and
  the public `errors` module for the supported statement set. It consumes
  the immutable parser AST, projects parser nodes into catalog, storage,
  and index operations, and routes statements to the appropriate
  handler. The supported statements are `CREATE TABLE`, `DROP TABLE`,
  `CREATE INDEX`, `DROP INDEX`, `INSERT`, `UPDATE`, `DELETE`,
  `SELECT`, `BEGIN`, `COMMIT`, and `ROLLBACK`. `DROP TABLE` cascades
  `DROP INDEX` for every index registered against the dropped table
  (cascade order: release B-tree pages first, then delete the registry
  entry). `UPDATE` and `DELETE` accept an optional `WHERE` clause;
  `SELECT` accepts `WHERE`, `GROUP BY` (with `COUNT(*)`, `COUNT(expr)`,
  `SUM(expr)`, `AVG(expr)`), `ORDER BY` (ASC / DESC), `LIMIT`, and
  `OFFSET`. `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX`
  run through the executor's autocommit path: they open an implicit
  transaction via `TransactionManager.current_or_begin(is_explicit=False)`,
  write one WAL record (`InsertRecord` / `UpdateRecord` / `DeleteRecord` /
  `CreateIndexRecord` / `DropIndexRecord`), apply the in-memory change,
  and `commit` on success or `rollback` on failure. `SELECT` opens an
  implicit read transaction but never appends a WAL record or calls
  `commit`. `BEGIN` / `COMMIT` / `ROLLBACK` route to `execute_begin` /
  `execute_commit` / `execute_rollback`. `ALTER TABLE` and other
  unrecognized statements remain rejected with the internal
  `UnsupportedStatementError` sentinel so `Database.execute` can translate
  them to the public `UnsupportedOperationError` category.

  Inside the executor, the row-evaluation sublayer is the only place
  that touches a stored row image: `evaluate_where`, `evaluate_expression`,
  `aggregate_group`, and `compare_values_for_order` consume a parser
  expression plus the row image + schema and return Python-native values,
  booleans, or aggregate results. This sublayer does not import the parser
  AST modules beyond what the executor already imports, does not touch
  storage pages, does not raise parser-internal exceptions, and does not
  raise catalog-typed type-mismatch errors (column value types are
  guaranteed by the catalog's `validate_insert` and `validate_update`
  entry points). Internal exceptions (`WhereEvaluationError`,
  `AggregateTypeError`, `AggregateEmptyGroupError`,
  `UnsupportedStatementError`) are defined inside `tinydb.executor` and
  are not exported from the package root.

  Inside the executor, the index access-path sublayer is the only place
  that touches live `Index` objects: `try_pick_index_access_path`
  classifies `WHERE` predicates into `EQ` / `RANGE` plans carried by
  the `IndexAccessPlan` value object, and the `_collect_matches`
  helper threads each plan through `Index.search` / `Index.range` with a
  graceful fall-back to the WP04 full-table scan. Index maintenance
  failures during `INSERT` / `UPDATE` / `DELETE` are translated to the
  public `ConstraintError` category by `Database` while preserving
  `IndexMaintenanceError` as `__cause__`.
- `index`: owns single-column B-tree index structures and access. It
  implements `search` / `range` / `insert` / `delete` / `build` / `drop`
  against opaque page bytes and accepts the runtime-injected
  `_IndexPageIO` protocol that `Storage` satisfies. It does not parse
  SQL, does not consult the parser, catalog, executor, transaction,
  CLI, `Database`, or the package root, and exposes no public symbols
  at the package root. The internal exceptions `IndexMaintenanceError`
  and `IndexNotFoundError` are reachable only through this module and
  are translated to the public `ConstraintError` category by `Database`.
- `transaction`: owns the transaction state machine, `Transaction` and
  `TransactionManager` value objects, the single-file append-only
  `<db_path>.wal` write-ahead log, the eight `RecordEncoder` /
  `RecordDecoder` record kinds (`BeginRecord`, `InsertRecord`,
  `UpdateRecord`, `DeleteRecord`, `CreateIndexRecord`, `DropIndexRecord`,
  `CommitRecord`, `AbortRecord`), and the `recover()` entry point that
  replays committed groups (REDO), undoes interrupted groups (UNDO), and
  truncates an aborted group's records. WAL file I/O is routed entirely
  through `storage.wal_append` / `wal_truncate` / `wal_iter_from`; the
  module never opens the file directly. The module never parses SQL or
  imports parser AST node types. Its only module-level imports are
  `__future__`, `dataclasses`, `enum`, `struct`, `typing`, `zlib`,
  and (for decode-time error types) the `tinydb.storage` `WALCorruptError`
  brought in lazily. The internal exceptions `TransactionStateError`,
  `TransactionConflictError`, and (re-exported from storage)
  `WALCorruptError` are reachable only through this module / storage and
  are translated to the public `StateError` or `StorageError` categories
  by `Database` while preserving `__cause__`.
- `cli`: adapts command-line input to the public `database` api. The
  internal `tinydb.cli` boundary adapts command-line input to the public
  `Database` API. Its REPL uses the `tinydb> ` prompt in single-line
  mode and the `tinydb*> ` prompt between `BEGIN` and `COMMIT` / `ROLLBACK`;
  every SQL statement is routed through `Database.execute`. Batch mode reads
  statements from `--sql <file>` or `--sql -`, fails on the first error by
  default, and accepts `--continue-on-error` to process the remaining
  statements. `format_query_result` renders successful `QueryResult` values,
  while `format_tinydb_error` renders a one-line public error and its
  `__cause__` cause chain with a depth cap 3. The centralized exit-code mapping
  is 2 for input / state / constraint errors, 3 for storage / OS errors, 4 for
  unsupported operations, and 5 for internal or otherwise unmapped
  `TinyDBError` values. `python -m tinydb` and the tinydb console script both
  invoke `tinydb.cli.main`. This boundary only depends on the package-root
  public surface and the Python standard library; it does not import parser,
  catalog, storage, executor, index, transaction, or database internals.

The parser, catalog, storage, and executor boundaries now contain behavior.
The parser performs deterministic SQL tokenization and syntax-only AST
construction. The catalog holds immutable table, column, type, and
constraint value objects, an in-memory table registry, name resolution for
tables and columns, and value-validation entry points for `INSERT` and
`UPDATE`. Storage provides the file, page, record, and buffer-pool
primitives and exposes a `Storage.open(path)` factory plus `close()` /
`flush()`. The executor dispatches the supported statement set and
propagates catalog and storage errors to the `Database` composition root
for translation.

`Database.execute(sql)` accepts one SQL statement, parses it, dispatches
the resulting AST through the executor, and either returns a `QueryResult`
or raises a `TinyDBError` subclass. Unsupported statements are rejected
with `UnsupportedOperationError`.

### SELECT execution pipeline

`SELECT` runs a fixed pipeline inside the executor:

1. Catalog lookup of the target table; unknown table → `UnknownTableError`.
2. `storage.iter_rows` materialization of every row in the table.
3. Row-image deserialization.
4. `WHERE` filtering via `evaluate_where` (skipped when `WHERE` is absent).
5. `GROUP BY` grouping (with `COUNT(*)`, `COUNT(expr)`, `SUM(expr)`,
   `AVG(expr)` aggregates when present; the parser already rejects an
   aggregate projection that lacks a `GROUP BY` clause).
6. Projection construction: `SELECT *` expands to the schema's full
   column list; `SELECT <col>` projects only the named columns in
   source order.
7. Optional stable `ORDER BY` sort via `compare_values_for_order`
   (NULLs last, regardless of direction).
8. Optional `OFFSET` / `LIMIT` slicing.
9. Return `QueryResult(columns=<projection names>, rows=<row tuples>,
   affected_rows=0)`.

The `SELECT` path is read-only: it consumes `storage.iter_rows` only and
never introduces new storage APIs. The `.db` file remains byte-for-byte
unchanged after a successful `SELECT`.

`UPDATE ... WHERE ...` and `DELETE ... WHERE ...` use the same
`evaluate_where` predicate: when `WHERE` is present, the executor walks
the target table, evaluates the predicate against each row image, and
applies the assignment or deletion only to rows that evaluate to `True`.
The full-table rewrite / delete behavior remains when `WHERE` is absent.

## Dependency direction

Dependencies flow from entry points to coordination and then to domain or
infrastructure boundaries. The dependency rules are:

- `parser` may import only `__future__`, `dataclasses`, `enum`, `typing`.
- `catalog` may import only `__future__`, `dataclasses`, `enum`, `typing`.
- `storage` may import only the Python standard library; it does not
  import parser, executor, catalog, index, transaction, CLI, or
  `Database`.
- `executor` may import parser, catalog, storage, index, transaction,
  and the public `errors` module; it does not import CLI, `Database`,
  or the package root. Transaction access happens through lazy
  `tinydb.transaction` imports inside the executor's DML handlers
  (`_open_dml_transaction`, `_commit_dml_transaction`,
  `_rollback_dml_transaction`) plus the transaction-boundary exception
  classes reached via the same channel.
- `index` may import only `__future__`, `dataclasses`, `struct`, and
  `typing`; it does not import parser, catalog, storage, executor,
  transaction, CLI, `Database`, or the package root.
- `transaction` may import `__future__`, `dataclasses`, `enum`, `struct`,
  `typing`, `zlib`, plus lazy `tinydb.storage` imports for the
  `WALCorruptError` and `StorageError` sentinel classes. It does not
  import parser, catalog, executor, index, CLI, `Database`, or the
  package root.
- `database` imports parser, executor, storage, transaction, and `errors`.
- `cli` may import only the `tinydb` package-root public surface
  (`Database`, `QueryResult`, `TinyDBError`, and its public subclasses) plus
  the Python standard library. It does not import parser, catalog, storage,
  executor, index, transaction, or database internals.

Shared pure-data protocols added later must live in a neutral internal
module rather than creating reverse imports through executor.

## Error boundary

Public callers catch `TinyDBError` or one of its public categories
(`InputError`, `StateError`, `ConstraintError`, `StorageError`,
`UnsupportedOperationError`, `InternalError`). When an internal failure
crosses `Database`, the failure is mapped to the appropriate public
category and the original exception is preserved as `__cause__`. The
mapping rules are:

- `DuplicateTableError` → `ConstraintError`
- `UnknownTableError` → `StateError`
- `UnknownColumnError` → `InputError`
- `InvalidColumnDefinitionError` → `InputError`
- `ConstraintConflictError` → `ConstraintError`
- `TypeMismatchError` → `ConstraintError`
- `MissingColumnValueError` → `ConstraintError`
- Parser `SQLDiagnostic` (lexical or syntax error) → `InputError`
- Executor `UnsupportedStatementError` → `UnsupportedOperationError`
- Executor `WhereEvaluationError` → `ConstraintError`
- Executor `AggregateTypeError` → `ConstraintError`
- Executor `AggregateEmptyGroupError` → `ConstraintError`
- Transaction `TransactionStateError` → `StateError`
- Transaction `TransactionConflictError` → `StateError`
- Storage `WALCorruptError` → public `StorageError`
- Storage `StorageError` subclass → public `StorageError`
- Index `IndexMaintenanceError` → `ConstraintError`
- Index `IndexNotFoundError` → `ConstraintError`

`Database._map_internal_errors(category)` is the foundation-provided
context manager that performs the mapping while preserving `__cause__`.
Internal parser, catalog, storage, transaction, and executor exceptions
are not exported from the package root.

## End-to-end hardening

The `end-to-end-hardening` capability validates the contracts above
*across* the internal boundaries rather than within any single one. It
exercises the composed system through the same surface a real caller
uses — the public `Database` root and the `python -m tinydb` process
entry point — and asserts observable behavior for:

- **Persistence round-trip**: data, schema, and indexes survive a clean
  `close()` followed by a fresh `open()` of the same `.db` file, with
  `QueryResult`s identical in columns and row order.
- **Crash-before-commit recovery**: dropping an uncommitted `Database`
  handle (no implicit flush is performed) is followed by a reopen that
  reflects the pre-`BEGIN` snapshot and an absent rolled-back row.
- **Corrupt-WAL detection**: byte-level corruption in the on-disk
  `<db_path>.wal` causes `Database.open()` to raise a public
  `StorageError` with `WALCorruptError` preserved as `__cause__`.
- **Index / full-scan parity**: for the same data set, an equality or
  range `WHERE` routed through an index returns a `QueryResult`
  byte-for-byte identical (columns and row order) to the same query
  evaluated by a full-table scan; non-eligible predicate shapes fall
  back to the full-table scan with identical results.
- **Scale beyond the buffer pool**: a row count large enough to
  substantially exceed the 64-page buffer pool forces eviction and
  B-tree page splits on the indexed column; full-table `SELECT`s,
  equality / range lookups, and `WHERE`-scoped `UPDATE`/`DELETE`
  remain correct, and the data survives a `close()` + `open()` cycle.
- **Autocommit / explicit transaction interleaving**: an autocommit
  row survives a subsequent `BEGIN` / `INSERT` / `ROLLBACK`, in-
  transaction reads observe read-your-own-writes, and `COMMIT`-ed
  changes are durable across reopen.
- **Public error categories**: `InputError`, `StateError`,
  `ConstraintError`, `UnsupportedOperationError`, and `StorageError`
  are each reachable through `Database.execute` or `Database.open`
  with the originating internal failure preserved as `__cause__`.
  `InternalError` end-to-end triggering is out of scope because no
  stable black-box trigger exists through the public surface; its
  translation is covered by existing unit evidence.
- **CLI subprocess**: `python -m tinydb <db> --sql -` drives the
  full stack end-to-end, renders successful results, and maps public
  error categories to the documented exit codes (2 for
  input/state/constraint, 3 for storage, 4 for unsupported, 5 for
  internal).

The end-to-end tests are constrained to import only the public
`tinydb` package root plus the Python standard library; the CLI tests
additionally route through `python -m tinydb` as a real subprocess.
Byte-level inspection or mutation of the on-disk `.db` and
`<db_path>.wal` files is permitted as an external-observer action and
does not count as importing an internal module.

## Deferred clauses

The following clauses remain out of scope until a later change:

- Concurrency / file locking / multi-process safety / MVCC / isolation
  levels / `SAVEPOINT` / nested transactions.
- DDL inside an explicit transaction: `CREATE TABLE` and `DROP TABLE`
  issued between `BEGIN` and `COMMIT` are committed as autocommit
  operations and are not undone by `ROLLBACK`.
- `JOIN` / `ALTER TABLE` / views / triggers / foreign keys.
- Subqueries, `INSERT INTO ... SELECT`, common table expressions.
- Parameterized statements or multi-statement batches.
- Multi-column indexes, expression indexes, UNIQUE indexes, hash /
  GiST indexes.
- Network services / client-server mode / remote protocols.

The executor's row-evaluation sublayer enforces a strict boundary: it
must not import parser AST modules beyond what the executor already
imports, must not touch storage pages, must not raise parser-internal
exceptions, and must not raise catalog-typed type-mismatch errors.