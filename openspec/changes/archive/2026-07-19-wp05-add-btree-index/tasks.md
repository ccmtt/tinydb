## 1. Storage index page types and persistence primitives

- [x] 1.1 Add `INDEX_INTERNAL_PAGE`, `INDEX_LEAF_PAGE`, `INDEX_METADATA_PAGE` page-type constants inside `tinydb.storage`, each following the WP03 4 KB fixed-size + page header + data area + slot-from-end layout. The new types MUST NOT be part of the `tinydb` package-root public exports.
- [x] 1.2 Implement `storage.allocate_index_pages(index_metadata_id, n) -> Tuple[int, ...]`, `storage.release_index_pages(index_metadata_id, page_ids)`, `storage.read_index_page(page_id) -> bytes`, and `storage.write_index_page(page_id, payload) -> None`. Storage MUST NOT parse index slots, key bytes, or child pointers; bytes are read and written opaquely.
- [x] 1.3 Define the `INDEX_METADATA_PAGE` fixed layout (index_name 32 B, table_name 32 B, column_name 32 B, column_type_token 1 B, tree_height u16, first_leaf_page_id u32, root_leaf_or_internal_page_id u32, next_metadata_page_id u32, metadata_entry_count u16) per design Decision 3.
- [x] 1.4 Extend the catalog snapshot persistence area with an "index registry section" placed after the tables section, recording `(index_name, table_name, column_name, column_type_token, root_index_metadata_page_id)` per index.
- [x] 1.5 Confirm old WP03 / WP04 `.db` files open with an empty index registry (no migration, no version bump, `TINYDB\x00\x01` magic and `version=1` unchanged).
- [x] 1.6 Add storage tests asserting: each new page type round-trips bytes, `allocate_index_pages` reuses freed ids via the WP03 free-list path, `release_index_pages` returns ids to the free list, and an old-format file (no index registry section) opens without error.

## 2. Catalog index registry

- [x] 2.1 Add `IndexDefinition(name: str, table_name: str, column_name: str, column_type: ColumnType, root_page_id: int)` as a frozen dataclass inside `tinydb.catalog`. It MUST NOT be added to the `tinydb` package-root public exports.
- [x] 2.2 Add `IndexRegistry` to `tinydb.catalog` with internal state `Dict[str, IndexDefinition]` (by index name) and `Dict[str, Tuple[str, ...]]` (by table name). Catalog MUST NOT import `tinydb.parser`, `tinydb.storage`, `tinydb.executor`, `tinydb.index`, `tinydb.transaction`, `tinydb.cli`, or `tinydb.database`.
- [x] 2.3 Implement `IndexRegistry.register_index(name, table_name, column_name, column_type) -> IndexDefinition` validating: index name unique, table exists in `TableSchema`, column exists, and `column_type` is `INT` / `FLOAT` / `TEXT` / `BOOL`. Reject duplicate or non-indexable columns with the existing catalog-internal exceptions.
- [x] 2.4 Implement `IndexRegistry.drop_index(name)`, `IndexRegistry.get_index(name)`, and `IndexRegistry.list_indexes(table_name) -> Tuple[IndexDefinition, ...]`.
- [x] 2.5 Persist the `IndexRegistry` into the catalog snapshot's index registry section on each successful `register_index` / `drop_index` call, and reload it on `Database.open(path)`.
- [x] 2.6 Add catalog tests asserting registry CRUD, type validation, uniqueness, persistence to snapshot, reload on reopen, and that `IndexDefinition` is not a package-root public export.

## 3. Index module: value objects and internal exceptions

- [x] 3.1 Add `IndexKey(value: int | float | str | bool)` and `IndexEntry(key: IndexKey, rowid: int)` as frozen dataclasses inside `tinydb.index`.
- [x] 3.2 Define `IndexMaintenanceError(Exception)` and `IndexNotFoundError(Exception)` inside `tinydb.index`. Both MUST inherit from `Exception` only and MUST NOT inherit from any public `TinyDBError` subclass; neither MUST be added to the package-root public exports.
- [x] 3.3 Confirm `tinydb.index` performs no module-level `import` of `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.executor`, `tinydb.transaction`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root; the only allowed imports are from `__future__`, `dataclasses`, `enum`, `struct`, `typing`, and the Python standard library.
- [x] 3.4 Add boundary tests asserting the import isolation above and that the two exceptions are reachable only via `tinydb.index`.

## 4. Index module: key sort encoding and comparison

- [x] 4.1 Implement `_encode_key(value, column_type) -> bytes` per design Decision 2: INT → 8 B signed big-endian; FLOAT → 8 B IEEE 754 double bit pattern; BOOL → 1 B (`\x00` / `\x01`) + 7 B pad; TEXT → UTF-8 truncated / right-padded to 32 B. `_encode_key` MUST NOT raise on a TEXT key whose UTF-8 byte length exceeds 32 B; over-length TEXT handling is the responsibility of `Index.insert` (which silently skips the entry per design Decision 2 and the index-engine spec "TEXT key longer than 32 bytes is silently skipped" Scenario) and `IndexRegistry.register_index` (which rejects any `CREATE INDEX` whose target TEXT column's declared length is greater than 32 B with a catalog-internal rejection).
- [x] 4.2 Implement `_compare_bytes(left, right, key_type) -> int` returning `-1` / `0` / `+1`, treating `None` as out-of-band (skipped at insertion time, never compared).
- [x] 4.3 Add unit tests for `_encode_key` round-tripping each indexable type and for `_compare_bytes` ordering across INT, FLOAT, BOOL, and TEXT (including cross-sign floats and mixed-case text).

## 5. Index module: `_IndexPageIO` protocol

- [x] 5.1 Define `tinydb.index._IndexPageIO` as a `typing.Protocol` with `read_index_page(page_id) -> bytes`, `write_index_page(page_id, payload) -> None`, `allocate_index_pages(n) -> Tuple[int, ...]`, and `release_index_pages(page_ids) -> None`. The protocol MUST be the only contract `tinydb.index` uses for page IO.
- [x] 5.2 Add tests asserting `tinydb.storage.Storage` (or the equivalent concrete class) satisfies the protocol and that the protocol itself does not require importing `tinydb.storage`.

## 6. Index module: `Index` class, B-tree algorithms, and rebuild

- [x] 6.1 Implement `Index.__init__(self, *, index_definition: IndexDefinition, metadata_page_id: int, page_io: _IndexPageIO)`; the constructor stores the protocol object and never calls any module-level `tinydb.storage` function.
- [x] 6.2 Implement `Index.build(table_name, column_name, column_type, *, page_io, iter_rows) -> Index` reconstructing a B-tree by: (a) calling `page_io.allocate_index_pages(2)` to obtain a metadata page id and an initial root leaf page id, writing the metadata page header; (b) iterating `iter_rows(table_name)`, computing the indexed column value per row, silently skipping `None` values and over-length TEXT keys (UTF-8 byte length > 32), and calling `Index.insert(value, rowid)` for the remaining rows; (c) on any `IndexMaintenanceError` from `Index.insert`, releasing every page allocated during this build via `page_io.release_index_pages` and rethrowing. The build MUST NOT mutate any existing storage row, MUST NOT touch the catalog, and MUST NOT depend on the page IO protocol being implemented by `tinydb.storage` at module-import time.
- [x] 6.3 Implement `Index.search(key) -> Tuple[int, ...]` descending from `metadata_page_id.root_*_page_id` through internal pages to the responsible leaf and returning every rowid whose stored key equals the queried key. Raise `IndexMaintenanceError` on a parse / page-read failure.
- [x] 6.4 Implement `Index.range(lo, hi, inclusive_lo, inclusive_hi) -> Tuple[int, ...]` walking the leaf chain starting at `first_leaf_page_id` and returning rowids in ascending key order (and ascending slot order within a key). Raise `IndexMaintenanceError` on a leaf page read failure.
- [x] 6.5 Implement `Index.insert(key, rowid) -> None` with a single-page split at leaf (split key = median of 32 slots, propagated to parent internal page) and root-promoting split when the root overflows; update `metadata_page_id.tree_height`, `first_leaf_page_id`, and `root_*_page_id` accordingly. Release any newly allocated pages on a partial-write failure.
- [x] 6.6 Implement `Index.delete(key, rowid) -> None` marking the matching slot as deleted, rebalancing with a sibling when the leaf's deleted-slot share exceeds the configured threshold (50%), merging siblings when neither can rebalance, simplifying the root internal page when it has a single child, and propagating separator-key adjustments. Raise `IndexMaintenanceError` on a page-write failure.
- [x] 6.7 Implement `Index.root_page_id() -> int` returning the current root (leaf or internal) page id as recorded in the metadata page.
- [x] 6.8 Implement `Index.drop() -> None` by reading the metadata page's `first_leaf_page_id` and `root_leaf_or_internal_page_id`, walking the leaf chain via the leaf page's next-pointer field to collect every leaf page id, walking the root internal page's child pointers recursively to collect every internal page id (only when `tree_height > 1`), and then calling `page_io.release_index_pages(metadata_page_id + all_collected_node_page_ids)` exactly once with the metadata page id last. On any `page_io.read_index_page` failure during traversal, release every page successfully enumerated so far and raise `IndexMaintenanceError`.
- [x] 6.9 Add `tests/test_index_engine.py` covering: single-match / multi-match / no-match / empty-tree search; closed / half-open / empty / multi-leaf range; insert on non-full leaf, insert on full leaf (single-page split), insert triggering root promotion; delete on single match, delete on no match, delete triggering rebalance, delete triggering merge, delete triggering root simplification; `Index.build` reconstruction from a row iterator; and the boundary that no parser / executor / storage module-level import is reachable from `tinydb.index`.

## 7. Parser: `CreateIndexStatement` / `DropIndexStatement` and grammar

- [x] 7.1 Add `CreateIndexStatement(AstNode)` with frozen, positioned fields `name: Identifier`, `table_name: Identifier`, `column_name: Identifier` and `DropIndexStatement(AstNode)` with `name: Identifier` inside `tinydb.parser`. Neither MUST be added to the `tinydb` package-root public exports.
- [x] 7.2 Extend the parser grammar to dispatch `CREATE INDEX <name> ON <table>(<column>)` and `DROP INDEX <name>` at the top level after the existing CREATE TABLE / DROP TABLE / INSERT / UPDATE / DELETE / SELECT statements.
- [x] 7.3 Reject `UNIQUE`, `IF NOT EXISTS`, `IF EXISTS`, multi-column lists, expression arguments such as `lower(col)`, and any `WHERE` clause inside `CREATE INDEX` / `DROP INDEX` with a `SQLDiagnostic(category="syntax")`.
- [x] 7.4 Reject `CREATE INDEX` whose column name is missing from the referenced table or whose column type is not `INT` / `FLOAT` / `TEXT` / `BOOL` with a `SQLDiagnostic` mapped to `InputError` at the executor boundary.
- [x] 7.5 Add parser tests covering: positive parses for both statement shapes; rejection of `UNIQUE`, `IF NOT EXISTS`, `IF EXISTS`, multi-column, expression, and `WHERE`; rejection of unknown columns and non-indexable column types; and that the new AST nodes are not exported from the `tinydb` package root.

## 8. Executor: CREATE INDEX / DROP INDEX handlers

- [x] 8.1 Implement `executor.execute_create_index(database, statement) -> QueryResult` that delegates to `catalog.IndexRegistry.register_index` and then `Index.build`, returning `QueryResult(columns=(), rows=(), affected_rows=0)` on success.
- [x] 8.2 Implement `executor.execute_drop_index(database, statement) -> QueryResult` that calls `Index.drop` and `catalog.IndexRegistry.drop_index`, returning `QueryResult(columns=(), rows=(), affected_rows=0)`.
- [x] 8.3 Translate `IndexNotFoundError` and `IndexMaintenanceError` from the DDL path to the public `ConstraintError` via `_EXECUTOR_ERROR_MAP`, preserving the originating exception as `__cause__`.
- [x] 8.4 Add `tests/test_index_ddl_execution.py` covering: successful `CREATE INDEX` shape and persistence on reopen, successful `DROP INDEX`, `CREATE INDEX` on unknown table / unknown column / non-indexable column / duplicate name, `DROP INDEX` on unknown index, and the public error categories with `__cause__` chains.
- [x] 8.5 Extend `executor.execute_drop_table` so that, before invoking `catalog.drop_table(name)`, it enumerates `IndexRegistry.list_indexes(table_name)`, calls `Index.drop()` and `IndexRegistry.drop_index(name)` for each registered index in cascade order, and propagates any `IndexMaintenanceError` through `_EXECUTOR_ERROR_MAP`. The cascade order MUST be "release B-tree pages first, then delete the registry entry" so that no orphan `IndexDefinition` references the dropped table after the call returns. Add tests asserting: DROP TABLE on a table with two registered indexes releases both indexes' pages and removes both `IndexDefinition` entries; DROP TABLE on a table with no indexes behaves identically to WP04; an `IndexMaintenanceError` during the cascade surfaces as `ConstraintError` with `__cause__` preserved.

## 9. Executor: access-path selection sublayer

- [x] 9.1 Define `IndexAccessPlan` inside `tinydb.executor` (frozen dataclass) carrying `kind: Literal["EQ", "RANGE"]`, `index_name: str`, `column_name: str`, optional `literal`, `lo`, `hi`, `inclusive_lo`, `inclusive_hi`, and optional `residual_expr`.
- [x] 9.2 Implement `executor.try_pick_index_access_path(where_expr, table_schema, index_registry) -> Optional[IndexAccessPlan]` recognizing only `WHERE <indexed_column> = <literal>` (kind `EQ`) and `WHERE <indexed_column> [<=|>] <literal> AND <indexed_column> [<|<=] <literal>` on the same column (kind `RANGE`, with `inclusive_lo` / `inclusive_hi` derived from the operators). All other shapes (OR, `<>` / `!=`, `IN`, `LIKE`, `BETWEEN`, one-sided ranges, subqueries, expressions, non-indexable columns) MUST return `None`.
- [x] 9.3 Collect any additional `AND`-sibling expressions into `residual_expr` so that the executor still calls `evaluate_where` for the remaining predicates against the materialized row image.
- [x] 9.4 Add access-path unit tests covering: equality hit, closed range hit, half-open range hit, `OR` rejected, `<>` rejected, `IN` rejected, `LIKE` rejected, `BETWEEN` rejected, residual `AND` accepted, single-sided range rejected, unknown column rejected, and `None` returned when no index is registered.

## 10. Executor: SELECT / UPDATE / DELETE with index-aware access

- [x] 10.1 Modify `executor.execute_select` to call `try_pick_index_access_path`; when a plan is returned, materialize candidate rowids via `Index.search` / `Index.range`, fetch each row image through `storage.read_row(table_name, rowid)` (or the equivalent rowid single-point path), apply `evaluate_where(plan.residual_expr, row_values, schema)` for any residual predicates, then continue with projection / `GROUP BY` / `ORDER BY` / `OFFSET` / `LIMIT` exactly as in WP04. When the plan is `None`, fall back to the WP04 full-table scan + `evaluate_where` path unchanged.
- [x] 10.2 Modify `executor.execute_update` to call `try_pick_index_access_path`; on a plan, iterate rowids, run `evaluate_where(plan.residual_expr, row_values, schema)` per row, and apply the assignment list. The index maintenance (delete old, write storage, insert new) MUST follow design Decision 8 step 2. On `IndexMaintenanceError`, reverse the index deletes with `Index.insert` and restore the original storage row image before rethrowing.
- [x] 10.3 Modify `executor.execute_delete` to call `try_pick_index_access_path`; on a plan, iterate rowids, evaluate any residual predicates, then call `Index.delete(value, rowid)` for every registered index whose column is referenced by the WHERE or appears in any index for the table, and finally `storage.delete_row(table_name, rowid)`. On `IndexMaintenanceError`, restore deleted index entries with `Index.insert` and rethrow.
- [x] 10.4 Add `tests/test_index_access_paths.py` covering: `SELECT WHERE = <literal>` matching the index returns the same `QueryResult` as the full-scan path; `SELECT WHERE` range hit returns the same rows as the full-scan path; `SELECT WHERE` with residual `AND` returns the same rows as the full-scan path; no index registered falls back to full scan with identical result shape; `UPDATE WHERE` rewrites only matching rows and keeps every affected index in sync; `DELETE WHERE` deletes only matching rows and removes their index entries; `.db` file is byte-for-byte unchanged after a successful indexed `SELECT`.

## 11. Executor: INSERT index maintenance and rollback

- [x] 11.1 Modify `executor.execute_insert` so that after `storage.append_row(table_name, row_bytes)` returns a new `rowid`, the executor enumerates `index_registry.list_indexes(table_name)` and calls `Index.insert(value, rowid)` for each non-`None` column value. `None` values MUST be silently skipped.
- [x] 11.2 On `IndexMaintenanceError` raised by any `Index.insert`, the executor MUST call `storage.delete_row(table_name, rowid)` to reverse the append, then rethrow `IndexMaintenanceError` for translation by `_EXECUTOR_ERROR_MAP`.
- [x] 11.3 Add tests covering: INSERT with a registered index populates the index and a subsequent indexed `SELECT` finds the row; INSERT with a `None` indexed-column value leaves the index untouched; INSERT that triggers `IndexMaintenanceError` reverses the storage append and surfaces `ConstraintError` with `__cause__` set.

## 12. Database.execute: error mapping and statement dispatch

- [x] 12.1 Extend `_EXECUTOR_ERROR_MAP` (or the equivalent dispatcher in `tinydb.database`) with `IndexNotFoundError → ConstraintError` and `IndexMaintenanceError → ConstraintError`, each preserving the originating internal exception as `__cause__`.
- [x] 12.2 Update `_map_unsupported_statement` so that `CREATE INDEX` and `DROP INDEX` are no longer rejected as `UnsupportedOperationError`; `BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` MUST still be rejected.
- [x] 12.3 Add top-level dispatch branches in `Database.execute(sql)` for `CreateIndexStatement` / `DropIndexStatement` that route to the new executor handlers and return `QueryResult(columns=(), rows=(), affected_rows=0)`.
- [x] 12.4 Add tests asserting each new translation entry's public `TinyDBError` category, the `__cause__` chain, and that `BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` still raise `UnsupportedOperationError`.

## 13. Module boundary and public surface tests

- [x] 13.1 Extend `tests/test_module_boundaries.py` to assert `tinydb.index` does not module-level import `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.executor`, `tinydb.transaction`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root.
- [x] 13.2 Assert `tinydb.executor`'s updated import set now includes `tinydb.catalog` and `tinydb.index` (in addition to the previously allowed `parser`, `storage`, `errors`), and still excludes `tinydb.cli`, `tinydb.transaction`, `tinydb.database`, and the package root.
- [x] 13.3 Assert the new internal exceptions (`IndexMaintenanceError`, `IndexNotFoundError`), the new value objects (`IndexDefinition`, `IndexKey`, `IndexEntry`), and the new AST nodes (`CreateIndexStatement`, `DropIndexStatement`) are reachable only via their owning module and are NOT in the `tinydb` package-root public exports.
- [x] 13.4 Confirm `tinydb.parser` continues to import only from the Python standard library (no `tinydb.executor` / `tinydb.catalog` / `tinydb.storage` / `tinydb.index` / `tinydb.transaction` / `tinydb.cli` / `tinydb.database` imports).

## 14. API contract and documentation tests

- [x] 14.1 Extend `tests/test_api_contract.py` to assert `Database.execute("CREATE INDEX ...")` and `Database.execute("DROP INDEX ...")` return `QueryResult(columns=(), rows=(), affected_rows=0)`; assert indexed `SELECT` returns a legal `QueryResult` and leaves the `.db` file byte-for-byte unchanged; assert that `Database.execute("BEGIN")` / `"COMMIT"` / `"ROLLBACK"` / `"ALTER TABLE ..."` still raise `UnsupportedOperationError`.
- [x] 14.2 Extend `tests/test_documentation.py` to assert `README.md` and `docs/architecture.md` describe the new `tinydb.index` internal boundary (node layout, search / insert / delete / range, no SQL parsing, no transaction ownership, runtime-injected page IO via `_IndexPageIO`), the reachable `CREATE INDEX` / `DROP INDEX` / single-column index acceleration for `WHERE` equality and closed-range predicates, and the still-deferred capabilities (transactions, CLI / REPL, concurrency, `JOIN` / `ALTER TABLE` / views / triggers / foreign keys / subqueries / multi-column indexes / expression indexes / `UNIQUE` indexes / hash / GiST / WAL).

## 15. Documentation updates

- [x] 15.1 Update `docs/architecture.md`: replace the placeholder index paragraph with the implemented `tinydb.index` boundary (B-tree node structure, search / insert / delete / range, no SQL parsing, no transaction ownership, runtime-injected `_IndexPageIO`); update the executor "may import" list to `parser, catalog, storage, index, errors`; remove "B-tree indexes" from the deferred list and add a new "non-transactional index maintenance" item deferred to WP06.
- [x] 15.2 Update `README.md`: add a section describing `CREATE INDEX` / `DROP INDEX` and the index-accelerated `WHERE` equality / closed-range predicates on `SELECT` / `UPDATE` / `DELETE`; refresh "Current limitations" so it lists only what remains deferred (transactions, CLI / REPL, concurrency, `JOIN` / `ALTER TABLE` / views / triggers / foreign keys / subqueries / multi-column / expression / `UNIQUE` / hash / GiST / WAL) and no longer lists B-tree indexes.

## 16. Coverage and final verification

- [x] 16.1 Maintain an explicit mapping from every `index-engine` Requirement and Scenario to at least one direct automated test (success path, failure path, and `__cause__` chain where applicable).
- [x] 16.2 Maintain an explicit mapping from every modified main-spec Requirement and Scenario (`storage-engine`, `basic-dml-execution`, `query-execution`, `database-api-contract`, `sql-parser-ast`) and the new `index-ddl-execution` delta spec to at least one direct automated test. (These six delta specs MUST be created via `/opsx:continue` before this mapping can be verified end-to-end; the mapping itself is maintained as soon as the delta specs exist.)
- [x] 16.3 Run `python3 -m unittest discover -s tests -v` and resolve every failure within this change's scope.
- [x] 16.4 Run `openspec validate wp05-add-btree-index --strict --json` and confirm `valid: true` with zero issues.
- [x] 16.5 Inspect `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.index`, `tinydb.executor`, and `tinydb.database` imports plus runtime dependency metadata to verify: parser / catalog / storage / index / executor continue to honor the documented module boundary; the public `tinydb` package-root export set is unchanged (still `Database`, `QueryResult`, `TinyDBError` and its declared subclasses only); the installed Python package has zero third-party runtime dependencies.