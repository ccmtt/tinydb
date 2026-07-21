# tinydb

tinydb is an educational embedded relational database project. The package
provides an internal, standard-library-only SQL tokenizer, parser, immutable
AST, positioned diagnostics, schema catalog, single-file page-based storage,
and an executor that wires the parser, catalog, and storage together to support
a documented subset of `CREATE TABLE`, `DROP TABLE`, `INSERT`, `UPDATE`, and
`DELETE` statements.

## Installation

Install the package from the project root:

```console
python -m pip install .
```

The installed package has zero runtime dependencies outside the Python standard
library. Build and development tools are not runtime dependencies.

## CLI / REPL

After installation, launch the interactive REPL against a database file with:

```console
tinydb <db_path>
```

The module entry point is equivalent:

```console
python -m tinydb <db_path>
```

The REPL uses `tinydb> ` for ordinary statements and `tinydb*> ` while an
explicit transaction is open. Every SQL statement is passed to
`Database.execute`. Successful `QueryResult` values are written to stdout as a
text table containing a header, separator, rows, and a trailing
`(N rows affected)` summary; an empty zero-row result is rendered as
`(empty result)`. A public `TinyDBError` is rendered to stderr as
`ErrorClassName: message`, followed by up to three one-line `cause:` suffixes
when its `__cause__` chain contains more public `TinyDBError` values.

For example:

```console
$ tinydb app.db
tinydb> CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)
(empty result)
tinydb> BEGIN
(empty result)
tinydb*> INSERT INTO users (id, name) VALUES (1, 'alice');
(1 rows affected)
tinydb*> COMMIT
(empty result)
tinydb>
```

Run a batch from a file with `tinydb <db_path> --sql <file>`, or use
`--sql -` to read it from stdin. Batch mode stops at the first error by default;
`--continue-on-error` executes the remaining statements and returns the exit
code for the first error. Exit codes are 2 for input, state, or constraint
errors; 3 for storage or OS errors; 4 for unsupported operations; and 5 for
internal errors. In the REPL, `exit`, `quit`, or EOF (for example, Ctrl-D)
exits successfully; Ctrl-C abandons the current input line and displays the
prompt again.

## Tests

Run all contract tests with the standard library test runner:

```console
python -m unittest discover -s tests -v
```

## Public API

The package root exports `Database`, the immutable `QueryResult` value object,
and the `TinyDBError` hierarchy (`InputError`, `StateError`,
`ConstraintError`, `StorageError`, `UnsupportedOperationError`,
`InternalError`). The `Database` class is the composition root for query
execution.

`Database` exposes:

- `Database()` — parameterless construction with no file system side effects.
- `Database.open(path)` — factory that creates or opens the `.db` file at
  `path` and returns a ready-to-use `Database`.
- `Database.close()` — flushes storage and releases the file handle; idempotent.
- `Database.__enter__` / `Database.__exit__` — context-manager protocol that
  invokes `close()` on exit.
- `Database.execute(sql)` — parses the SQL, dispatches it through the
  executor, and either returns a `QueryResult` (for supported statements) or
  raises a `TinyDBError` subclass.

A short end-to-end example:

```python
from tinydb import Database

with Database.open("app.db") as db:
    db.execute(
        "CREATE TABLE users ("
        "id INT PRIMARY KEY, "
        "name TEXT NOT NULL"
        ")"
    )
    db.execute(
        "INSERT INTO users (id, name) VALUES (1, 'alice')"
    )
    db.execute("UPDATE users SET name = 'z'")
    db.execute("DELETE FROM users")
```

## Reading data

`Database.execute(sql)` returns a `QueryResult` for `SELECT` statements.
The supported projection, filtering, ordering, pagination, grouping, and
aggregation clauses are documented below; the path is strictly read-only
and never modifies the `.db` file.

```python
from tinydb import Database

with Database.open("app.db") as db:
    db.execute(
        "CREATE TABLE orders ("
        "id INT PRIMARY KEY, "
        "region TEXT NOT NULL, "
        "amount INT"
        ")"
    )
    db.execute(
        "INSERT INTO orders (id, region, amount) VALUES (1, 'east', 10)"
    )
    db.execute(
        "INSERT INTO orders (id, region, amount) VALUES (2, 'east', 20)"
    )
    db.execute(
        "INSERT INTO orders (id, region, amount) VALUES (3, 'west', 30)"
    )

    # SELECT * returns one tuple per row in source order.
    all_rows = db.execute("SELECT * FROM orders")
    # QueryResult(columns=('id', 'region', 'amount'),
    #             rows=((1, 'east', 10), (2, 'east', 20), (3, 'west', 30)),
    #             affected_rows=0)

    # WHERE filters rows before projection / ordering / pagination.
    by_id = db.execute(
        "SELECT id FROM orders WHERE amount > 10 ORDER BY id ASC"
    )
    # QueryResult(columns=('id',), rows=((2,), (3,)), affected_rows=0)

    # ORDER BY ASC / DESC, LIMIT, OFFSET are applied last.
    page = db.execute(
        "SELECT id FROM orders ORDER BY id DESC LIMIT 1 OFFSET 1"
    )
    # QueryResult(columns=('id',), rows=((2,),), affected_rows=0)

    # GROUP BY + COUNT(*), COUNT(expr), SUM(expr), AVG(expr).
    by_region = db.execute(
        "SELECT region, COUNT(*), SUM(amount) FROM orders "
        "GROUP BY region"
    )
    # QueryResult(columns=('region', 'COUNT(*)', 'SUM(amount)'),
    #             rows=(('east', 2, 30), ('west', 1, 30)),
    #             affected_rows=0)
```

NULL semantics: `WHERE` comparisons against a `NULL` value return
`False` rather than `NULL`; `ORDER BY` places `NULL`s last regardless of
direction; `SUM` and `AVG` raise `ConstraintError` when every value in
the group is `NULL`.

## Writing data with WHERE

`UPDATE` and `DELETE` accept an optional `WHERE` clause. When `WHERE` is
present, only rows for which the predicate evaluates to `True` are
rewritten or removed. When `WHERE` is absent, the existing full-table
behavior is preserved.

```python
from tinydb import Database

with Database.open("app.db") as db:
    # Rewrite only the matching rows.
    db.execute(
        "UPDATE users SET name = 'z' WHERE id = 2"
    )
    # Delete only the matching rows.
    db.execute("DELETE FROM users WHERE id > 0")
```

## Indexes and index-accelerated WHERE

`CREATE INDEX` builds a single-column B-tree on an `INT`, `FLOAT`,
`TEXT`, or `BOOL` column. `DROP INDEX` releases the B-tree's pages and
removes the registry entry. The supported `WHERE` shapes that the
executor can route through an index are:

- equality: `WHERE <indexed_column> = <literal>`
- closed / half-open / open range: `WHERE <indexed_column> [< | <=]
  <literal> AND <indexed_column> [> | >=] <literal>`

Any other predicate shape still falls back to a full-table scan; the
executor keeps the two paths observationally identical so the result
shape stays stable. `UPDATE` and `DELETE` use the same index path; an
`IndexMaintenanceError` from index maintenance is translated to the
public `ConstraintError` category with the original exception preserved
as `__cause__`.

```python
from tinydb import Database

with Database.open("app.db") as db:
    db.execute(
        "CREATE TABLE orders ("
        "id INT PRIMARY KEY, "
        "region TEXT NOT NULL, "
        "amount INT"
        ")"
    )
    db.execute(
        "CREATE INDEX idx_amount ON orders(amount)"
    )
    db.execute(
        "INSERT INTO orders (id, region, amount) VALUES (1, 'east', 10)"
    )
    db.execute(
        "INSERT INTO orders (id, region, amount) VALUES (2, 'east', 25)"
    )

    # Equality lookup routed through the B-tree.
    hit = db.execute(
        "SELECT id FROM orders WHERE amount = 25"
    )
    # QueryResult(columns=('id',), rows=((2,),), affected_rows=0)

    # Closed-range scan routed through the B-tree.
    band = db.execute(
        "SELECT id FROM orders WHERE amount >= 10 AND amount <= 25"
    )
    # QueryResult(columns=('id',), rows=((1,), (2,)), affected_rows=0)

    db.execute("DROP INDEX idx_amount")
```

## Internal storage

The internal `tinydb.storage` boundary owns a single `.db` file at a
caller-provided path. It does not parse SQL, does not call into the parser,
executor, catalog, index, transaction, or CLI boundaries, and does not
import `Database`. It exposes:

- Page-level primitives: fixed 4 KB pages, slot directory, page-type enum.
- File-level primitives: file header (magic `TINYDB\x00\x01`, version 1),
  atomic flush via temporary file + `fsync` + rename, single open/close
  lifecycle.
- Catalog snapshot: per-table schema bytes + first data page id + row count
  persisted in a catalog root page.
- Row operations: append / update / delete / iterate using strict binary
  record serialization per `ColumnType`.
- Buffer pool: 64-page FIFO cache with dirty-page flush on eviction.
- WAL primitives (single-file append-only `<db_path>.wal` companion):
  `wal_append(record_bytes)` (encodes the bytes as a 4096-byte frame with
  a 64-byte header + CRC-32 + zero padding, appends to the file, `fsync`s,
  and returns the LSN), `wal_truncate(lsn)` (truncates the WAL to
  `lsn * 4096` bytes), `wal_iter_from(lsn)` (yields the body of every
  frame from `lsn` to EOF in LSN order; raises `WALCorruptError` on a
  CRC / magic mismatch), and `wal_exists()` (so the transaction
  manager can short-circuit `recover()` on the no-WAL path).
- Transaction dirty buffer: `_pending_writes` (a `Dict[page_id,
  page_bytes]`) plus `mark_dirty`, `read_through_pending`, and
  `clear_pending_writes`. When a `Transaction` is `Active`, in-memory
  page mutations are routed through `mark_dirty` and reader-side methods
  consult `read_through_pending` first, so reads inside the transaction
  observe the latest pre-commit state without touching the on-disk page
  cache. `clear_pending_writes` discards the buffer on rollback.

The internal `StorageError` and `WALCorruptError` exception hierarchies
are internal and are not exported from the package root; `Database`
translates each subclass to a public `TinyDBError` category at the
`Database.execute(sql)` boundary and translates `WALCorruptError`
observed during `Database.open` to a public `StorageError` with
`__cause__` set.

## Internal executor

The internal `tinydb.executor` boundary consumes the immutable parser AST
and dispatches each statement to a handler that projects parser nodes
into catalog, storage, index, and transaction operations. The supported
top-level statements are `CREATE TABLE`, `DROP TABLE`, `CREATE INDEX`,
`DROP INDEX`, `INSERT`, `UPDATE`, `DELETE`, `SELECT`, `BEGIN`, `COMMIT`,
and `ROLLBACK`. `DROP TABLE` cascades `DROP INDEX` for every index
registered against the dropped table. `UPDATE` and `DELETE` accept an
optional `WHERE` clause; `SELECT` accepts `WHERE`, `GROUP BY`
(with `COUNT(*)`, `COUNT(expr)`, `SUM(expr)`, `AVG(expr)`), `ORDER BY`
(ASC / DESC), `LIMIT`, and `OFFSET`. `BEGIN` / `COMMIT` / `ROLLBACK`
route to `execute_begin` / `execute_commit` / `execute_rollback`,
respectively. `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` /
`DROP INDEX` run through the executor's autocommit path: they acquire an
implicit transaction via `TransactionManager.current_or_begin`,
write one WAL record, apply the in-memory change, and `commit` on
success or `rollback` on failure. `SELECT` opens an implicit read
transaction but never appends a WAL record. `ALTER TABLE` and other
unrecognized statements remain rejected with the internal
`UnsupportedStatementError` sentinel; `Database` translates that
sentinel to the public `UnsupportedOperationError` category.

The row-evaluation sublayer inside `tinydb.executor` is the bridge between
parser AST nodes and Python-native values: `evaluate_where`,
`evaluate_expression`, `aggregate_group`, and `compare_values_for_order`
are the only entry points that touch a stored row image. This sublayer
does not import the parser AST modules beyond what the executor already
imports, does not touch storage pages, does not raise parser-internal
exceptions, and does not raise catalog-typed type-mismatch errors (column
value types are guaranteed by the catalog's `validate_insert` and
`validate_update` entry points). Internal exceptions
(`WhereEvaluationError`, `AggregateTypeError`, `AggregateEmptyGroupError`,
`UnsupportedStatementError`) are defined inside `tinydb.executor` and are
not exported from the package root; `Database` translates them to the
public `ConstraintError` / `UnsupportedOperationError` categories.

The index access-path sublayer inside `tinydb.executor` is the bridge
between `WHERE` predicates and the `tinydb.index` B-tree: the
`try_pick_index_access_path` predicate classifier and the
`IndexAccessPlan` value object are the only entry points that touch live
`Index` objects. This sublayer falls back to the existing full-table scan
path on every misshape (`OR` at the top level, `<>` / `!=`, `IN`,
`LIKE`, `BETWEEN`, one-sided ranges, subqueries, expressions, predicates
on columns without a registered index) so observability is identical to
the WP04 full-scan result. Index maintenance failures during `INSERT` /
`UPDATE` / `DELETE` propagate the internal `IndexMaintenanceError` to
`Database` for translation to the public `ConstraintError` category.

The executor does not parse SQL, does not call into the `cli` or
`database` boundaries, and exposes no public symbols at the package
root. It pulls `tinydb.transaction` through lazy function-body imports
(in the DML autocommit helpers `_open_dml_transaction` /
`_commit_dml_transaction` / `_rollback_dml_transaction` and the
`UnsupportedStatementError` → public translation path) so the
transaction-boundary classes remain an internal module.

## Internal SQL frontend

The internal `tinydb.parser` boundary can tokenize and parse one supported
`CREATE TABLE`, `DROP TABLE`, `CREATE INDEX`, `DROP INDEX`, `INSERT`,
`SELECT`, `UPDATE`, `DELETE`, `BEGIN`, `COMMIT`, or `ROLLBACK` statement
into a positioned immutable AST. It performs no name binding, execution,
persistence, index access, or transaction action. Parser and AST types
are intentionally not exported from the package root.

## Transactions and recovery

`tinydb` provides single-writer, single-process ACID transactions backed
by an append-only write-ahead log (`<db_path>.wal`). Use `BEGIN` /
`COMMIT` to bracket an explicit transaction:

```python
from tinydb import Database

with Database.open("app.db") as db:
    db.execute(
        "CREATE TABLE users ("
        "id INT PRIMARY KEY, "
        "name TEXT NOT NULL"
        ")"
    )
    db.execute("BEGIN")
    db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
    db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
    db.execute(
        "UPDATE users SET name = 'z' WHERE id = 2"
    )
    db.execute("COMMIT")
```

`ROLLBACK` undoes every change made inside the transaction (the in-memory
dirty buffer is discarded, the WAL is truncated back to the
transaction's `start_lsn`, and an `AbortRecord` is appended):

```python
with Database.open("app.db") as db:
    db.execute("BEGIN")
    db.execute(
        "INSERT INTO users (id, name) VALUES (3, 'carol')"
    )
    db.execute("ROLLBACK")
    # The INSERT above is undone; the .db file is unchanged from its
    # pre-BEGIN snapshot.
```

Statements issued without an explicit `BEGIN ... COMMIT` pair run in
**autocommit** mode: `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` /
`DROP INDEX` each open an implicit transaction, write one WAL record,
apply the change in memory, and `commit` before returning. `SELECT` opens
an implicit read transaction that never appends a WAL record or calls
`commit`. In-transaction `SELECT` reads observe
**read-your-own-writes** semantics via the storage
`read_through_pending` path; the `.db` file is byte-for-byte unchanged.

`Database.open` replays the WAL on startup: committed groups run the
REDO path (the group's records are replayed against the in-memory
state, `storage.flush()` is called, and the WAL is truncated past the
`CommitRecord`); interrupted groups (no `CommitRecord` or
`AbortRecord`) run the UNDO path; aborted groups (only an `AbortRecord`)
are truncated past the abort. After every group is processed the WAL is
truncated to `0`. A `WALCorruptError` encountered during recovery is
translated to a public `StorageError` with the originating
`WALCorruptError` preserved as `__cause__`.

## Internal catalog

The internal `tinydb.catalog` boundary owns the schema and metadata model
for the project. It defines the immutable `ColumnType` (`INT`, `FLOAT`,
`TEXT`, `BOOL`) and `ColumnConstraint` (`PRIMARY KEY`, `NOT NULL`,
`UNIQUE`) value model, the frozen `ColumnDefinition` and `TableSchema` value
objects, and an in-memory `Catalog` registry for table creation, drop,
name resolution, and column-value validation for `INSERT` and `UPDATE`.
Schema state lives only in process-local memory; the catalog does not parse
SQL, does not access storage or index layers, and does not start
transactions. Catalog types and exceptions are intentionally not exported
from the package root.

## Internal index

The internal `tinydb.index` boundary owns single-column B-tree
structures plus the runtime-injected `_IndexPageIO` protocol that
abstracts over storage page reads and writes. The `Index` class exposes
`search` / `range` / `insert` / `delete` / `build` / `drop` against
opaque page bytes; the executor constructs one `Index` per index per
statement and never caches `Index` objects across `execute()` calls.
`Index.build` accepts an `iter_rows` callable from the executor and
silently skips `None` values and over-length `TEXT` keys per the index
key-encoding contract. The boundary does not parse SQL, does not consult
the parser, catalog, executor, transaction, CLI, `Database`, or the
package root, and exposes no public symbols at the package root. The
internal exceptions `IndexMaintenanceError` and `IndexNotFoundError` are
reachable only through this module and `Database` translates them to the
public `ConstraintError` category with the originating internal
exception preserved as `__cause__`.

## End-to-end usage, persistence, and recovery

`tinydb` is a black-box embedded database: every observable behavior —
data durability, schema persistence, index availability, and recovery
after an abrupt termination — is reachable through the same public
`Database.open` / `Database.close` / `Database.execute` surface.

### Cross-session persistence

A clean `close()` followed by a fresh `open()` of the same `.db` file
preserves the table schema, every committed row, and every index. Rows
that were never committed (i.e. written inside an explicit transaction
that did not reach `COMMIT` before `close()`) are absent after reopen:

```python
from tinydb import Database

# First session: create, populate, commit, close.
with Database.open("app.db") as db:
    db.execute(
        "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
    )
    db.execute("BEGIN")
    db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
    db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
    db.execute("COMMIT")

# Second session: reopen the same file. Both rows are present.
with Database.open("app.db") as db:
    rows = db.execute("SELECT id, name FROM users ORDER BY id").rows
    # ((1, 'alice'), (2, 'bob'))
```

### Recovery from an abrupt termination

When a process is interrupted after a `BEGIN` + `INSERT` has appended
WAL frames but before the matching `COMMIT` reaches disk, the
uncommitted rows are not observable on the next `open()`: the recovery
path runs the UNDO side of the transaction and the database reflects
its pre-`BEGIN` snapshot. `Database` performs no implicit flush on
garbage collection, so the only durable writes are the ones that were
explicitly committed before the interruption:

```python
from tinydb import Database

with Database.open("app.db") as db:
    db.execute(
        "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
    )
    db.execute("INSERT INTO users (id, name) VALUES (1, 'alice')")
    db.execute("BEGIN")
    db.execute("INSERT INTO users (id, name) VALUES (2, 'bob')")
    # Simulate an abrupt termination here: the handle is dropped
    # without ``close()`` and without ``COMMIT``. No implicit flush
    # runs, so the WAL holds the uncommitted row's frame but the
    # ``.db`` file is unchanged from the autocommit INSERT above.
    del db

with Database.open("app.db") as db:
    rows = db.execute("SELECT id, name FROM users ORDER BY id").rows
    # ((1, 'alice'),)  -- only the autocommit row survives reopen
```

### Corrupt WAL surfaces a public `StorageError`

If the `<db_path>.wal` companion file is tampered with on disk, the
next `Database.open()` raises a public `StorageError` and preserves the
originating internal `WALCorruptError` as `__cause__`. This is the
documented `WALCorruptError → StorageError` translation and is
reachable purely through the public API:

```python
from tinydb import Database, StorageError

try:
    Database.open("app.db")
except StorageError as error:
    # ``error.__cause__`` is the internal ``WALCorruptError``
    # instance; the public category is ``StorageError``.
    ...
```

## Current limitations

The following capabilities remain intentionally unavailable:

- Concurrent access; concurrent writers, file locking, multi-process
  safety / MVCC / isolation levels / `SAVEPOINT` / nested transactions.
- DDL inside an explicit transaction: `CREATE TABLE` and `DROP TABLE`
  issued between `BEGIN` and `COMMIT` are committed as autocommit
  operations and are not undone by `ROLLBACK`.
- `JOIN`, `ALTER TABLE`, views, triggers, foreign keys.
- Subqueries, `INSERT INTO ... SELECT`, `WITH` / common table expressions.
- Parameterized statements or multi-statement batches.
- Multi-column indexes, expression indexes, UNIQUE indexes, hash /
  GiST indexes.
- Network services, client-server mode, or remote protocols.

These capabilities belong to later changes.