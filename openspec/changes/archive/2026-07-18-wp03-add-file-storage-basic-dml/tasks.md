## 1. Storage internal error model

- [x] 1.1 Define `StorageError(Exception)` base plus `InvalidStoragePathError`, `UnknownTableError`, `UnknownRowError`, `StorageIOError`, `CorruptDatabaseError` subclasses, none of which inherit from the public `TinyDBError` tree.
- [x] 1.2 Confirm no storage exception class is exported from the `tinydb` package root.
- [x] 1.3 Add tests asserting the storage exception hierarchy shape and the non-export invariant.

## 2. Storage page layout and record serialization

- [x] 2.1 Implement the 4 KB page header, slot directory, free-space management, and page-type enum (`catalog`, `data`, `free`).
- [x] 2.2 Implement `serialize_row` / `deserialize_row` for `INT`, `FLOAT`, `BOOL`, `TEXT`, and `NULL` per the strict binary format in the design.
- [x] 2.3 Add tests for page header parsing, slot allocation/release, and per-type record round-trip.

## 3. Storage file format and atomic flush

- [x] 3.1 Implement the file-header page (`b"TINYDB\x00\x01"` magic, `version = 1`, `page_size = 4096`, page count, catalog root page id) and reserve page id 0 for the file header.
- [x] 3.2 Implement `open(path)` that creates a new `.db` with header + empty catalog root page, or loads an existing valid file and rejects a file whose magic does not match.
- [x] 3.3 Implement `flush` that writes dirty pages to `<path>.tmp`, calls `fsync`, and atomically renames over the original path; on failure leave the original intact and raise `StorageIOError`.
- [x] 3.4 Implement `close` that invokes `flush` and releases the file handle.
- [x] 3.5 Add tests for header round-trip, magic rejection, atomic flush on success, atomic-flush preservation on failure, and close.

## 4. Storage catalog snapshot

- [x] 4.1 Implement the catalog root page storing a `(table_name, schema_bytes, first_data_page_id, row_count)` index with stable binary encoding sufficient to reconstruct each `TableSchema`.
- [x] 4.2 Implement `register_table(name, schema_bytes)` (allocates a first data page and a catalog entry) and `unregister_table(name)` (releases all data pages, removes the catalog entry).
- [x] 4.3 Implement catalog snapshot reload on `open(path)` so the in-memory catalog reflects the last persisted state.
- [x] 4.4 Add tests for snapshot round-trip across reopen, schema-bytes preservation, and `register_table` / `unregister_table` effects on the catalog page.

## 5. Storage row operations

- [x] 5.1 Implement `append_row(table_name, row_bytes)` that writes to the last data page or allocates a new page, links it via `next_data_page_id`, and returns a monotonic `rowid`.
- [x] 5.2 Implement `update_row(table_name, rowid, row_bytes)` that overwrites the slot in place and never relocates the slot.
- [x] 5.3 Implement `delete_row(table_name, rowid)` that tombstones the slot and adds it back to the page free list.
- [x] 5.4 Implement `iter_rows(table_name)` that yields non-tombstoned rows in slot-traversal order without consulting the catalog layer.
- [x] 5.5 Add tests for append on non-full and full pages, update in place, delete + reuse, iteration order, and `UnknownTableError` / `UnknownRowError` failure modes.
- [x] 5.6 Add a test that `append_row` with a `TEXT` payload whose serialized size exceeds the page's per-row slot capacity raises the storage-internal `RowTooLargeError` and does not write any data page or advance the table row counter.

## 6. Storage buffer pool

- [x] 6.1 Implement a page cache keyed by page id with FIFO eviction and a 64-page (256 KB) capacity.
- [x] 6.2 Implement dirty-page flush-on-evict before the cache entry is released.
- [x] 6.3 Add tests for cache hit/miss, eviction order, and dirty-page flush during eviction.

## 7. Storage isolation tests

- [x] 7.1 Add tests asserting `tinydb.storage` does not import `parser`, `executor`, `catalog`, `index`, `transaction`, `cli`, or `Database`, and that no storage symbol is reachable from the `tinydb` package root.

## 8. Executor AST projection and statement handlers

- [x] 8.1 Implement AST field readers that project parser AST nodes to Python-native `bool | int | float | str | None` values, `ColumnType` enums, and `ColumnConstraint` enums without mutating the AST.
- [x] 8.2 Implement the `CREATE TABLE` handler that calls `catalog.create_table`, persists the schema entry via storage, and returns `QueryResult(columns=[], rows=[], affected_rows=0)`.
- [x] 8.3 Implement the `DROP TABLE` handler that calls `catalog.drop_table`, releases storage data pages, and returns the empty `QueryResult`.
- [x] 8.4 Implement the `INSERT` handler that calls `catalog.validate_insert`, calls `storage.append_row`, and returns `QueryResult(columns=[], rows=[], affected_rows=1)`.
- [x] 8.5 Implement the `UPDATE` handler that calls `catalog.validate_update`, applies the assignment to every row of the target table, persists via `storage.update_row`, and returns `QueryResult` with the rewritten-row count.
- [x] 8.6 Implement the `DELETE` handler that calls `storage.delete_row` on every row of the target table and returns `QueryResult` with the deleted-row count.
- [x] 8.7 Add tests for each handler's success path and each documented failure mode (unknown table, unknown column, type mismatch, NOT NULL violation, column count mismatch, duplicate table name, invalid column definition).

## 9. Executor internal unsupported-statement sentinel and dispatcher

- [x] 9.1 Define `UnsupportedStatementError(Exception)` internal sentinel that does not inherit from `TinyDBError` and is not a package-root export.
- [x] 9.2 Implement the dispatcher that routes a statement AST to its handler, or raises the sentinel for `SELECT`, `BEGIN`, `COMMIT`, `ROLLBACK`, `ALTER TABLE`, and any `SELECT` / `UPDATE` / `DELETE` carrying a `WHERE` clause. (`ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` are out of the parser grammar in WP03 and are rejected by the parser, never reaching the dispatcher; see tasks §12 and the `database-api-contract` delta spec scenario "ORDER BY / LIMIT / OFFSET / GROUP BY surface as InputError".)
- [x] 9.3 Add tests for dispatcher success and each rejection category.

## 10. Executor isolation tests

- [x] 10.1 Add tests asserting `tinydb.executor` does not import `cli`, `index`, `transaction`, `database`, or the package root, and that no executor symbol is reachable from the `tinydb` package root.

## 11. Database.open lifecycle

- [x] 11.1 Add `Database.open(path)` factory that creates or opens the `.db` file and returns a bound `Database` instance.
- [x] 11.2 Add `Database.close()` that flushes storage and releases the file handle; `close` is idempotent.
- [x] 11.3 Add `Database.__enter__` / `__exit__` context-manager support invoking `close`.
- [x] 11.4 Confirm parameterless `Database()` does not create or open any file.
- [x] 11.5 Add tests for opening a new file, opening an existing file, close, context-manager usage, parameterless `Database()`, the no-side-effect construction invariant, close idempotency (two consecutive `close()` calls neither raise), and `execute(sql)` after `close()` raising `StorageError` with a closed-database message.

## 12. Database.execute pipeline

- [x] 12.1 Wire `parser.parse(sql)` → `executor.execute(self, ast)` → `QueryResult` inside `Database.execute(sql)`.
- [x] 12.2 Translate executor `UnsupportedStatementError` to public `UnsupportedOperationError`, preserving `__cause__`.
- [x] 12.3 Translate catalog internal errors via `_map_internal_errors` to the documented public categories, preserving `__cause__`.
- [x] 12.4 Translate parser `LexicalError` / `ParseError` to public `InputError`, preserving `__cause__`.
- [x] 12.5 Let storage internal I/O failures pass through as public `StorageError`, preserving `__cause__` when an internal exception preceded them.
- [x] 12.5a Translate storage-internal `RowTooLargeError` to public `ConstraintError`, preserving `__cause__`. The current implementation lumps `RowTooLargeError` together with the other internal `StorageError` subclasses and surfaces it as `StorageError`, which contradicts the delta spec's `database-api-contract` translation table. (Implementation defect surfaced by verify C1; this task is the remediation hook for `/opsx:apply`.)
- [x] 12.6 Raise `StorageError("database not opened")` when `execute(sql)` runs on a `Database` that was not constructed via `Database.open(path)`.
- [x] 12.7 Add tests for each supported statement's success path verifying `QueryResult` shape and `affected_rows`.
- [x] 12.8 Add tests for each supported statement's documented failure path verifying the public error category and `__cause__` chain.
- [x] 12.8a Add a `Database.execute` integration test that issues an `INSERT` (or `UPDATE`) whose `TEXT` payload exceeds the page slot capacity and asserts (a) the call raises public `ConstraintError` and (b) `error.__cause__` is the storage-internal `RowTooLargeError`. (Test evidence gap surfaced by verify C2; this task is the remediation hook for `/opsx:apply`.)

## 13. API contract and documentation tests

- [x] 13.1 Extend `tests/test_api_contract.py` to assert `Database.open(path)` semantics, `execute(sql)` success/failure paths, and that the package-root public surface remains exactly the foundation-declared set after this change.
- [x] 13.2 Extend `tests/test_documentation.py` to assert that `README.md` and `docs/architecture.md` describe the storage boundary, the executor boundary, the currently supported DDL/DML set, and the zero-runtime-dependency claim.

## 14. Documentation updates

- [x] 14.1 Update `docs/architecture.md` to describe the storage boundary (file/page/record/buffer pool) and the executor boundary (AST → catalog + storage coordination), and to spell out the currently supported DDL/DML set versus the deferred clauses (`SELECT`, `WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY`, transaction-control statements, `ALTER TABLE`).
- [x] 14.2 Update `README.md` to add an "Internal storage" section and an "Internal executor" section, and to refresh the "Public API" and "Current limitations" sections to reflect the new capabilities.
- [x] 14.3 Add documentation tests asserting the new wording in both files.

## 15. Coverage and final verification

- [x] 15.1 Maintain an explicit mapping from every `storage-engine` Requirement and Scenario to at least one direct automated test, covering page layout, file format, atomic flush, catalog snapshot, row operations, buffer pool, internal error model, and isolation.
- [x] 15.2 Maintain an explicit mapping from every `basic-dml-execution` Requirement and Scenario to at least one direct automated test, covering every supported statement handler, every documented failure mode, the `Database.execute(sql)` translation pipeline (with `__cause__` preservation), and the `Database.open(path)` lifecycle.
- [x] 15.3 Maintain an explicit mapping from every `database-api-contract` delta Requirement and Scenario to at least one direct automated test.
- [x] 15.4 Run `python3 -m unittest discover -s tests -v` and resolve every failure within this change's scope.
- [x] 15.5 Run `openspec validate wp03-add-file-storage-basic-dml --strict --json` and confirm it reports `valid: true` with zero issues.
- [x] 15.6 Inspect `tinydb.storage` and `tinydb.executor` imports plus runtime dependency metadata to verify no third-party runtime dependency is introduced, that storage does not import parser/executor/catalog/index/transaction/cli/Database, and that executor does not import cli/index/transaction/database/package-root.