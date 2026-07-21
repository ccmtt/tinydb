# index-engine delta (WP06 transactions)

## ADDED Requirements

### Requirement: Transaction-aware index insert

`Index.insert(key, rowid)` SHALL, when an active transaction is in progress, write the resulting B-tree page bytes to storage through `storage.mark_dirty(page_id, page_bytes)` instead of flushing to the on-disk page cache. When no active transaction is in progress, `Index.insert` SHALL continue to write the page bytes directly to the on-disk page cache (the WP05 path). `Index.insert` MUST continue to raise `IndexMaintenanceError` on a write failure (e.g., split failure, page-read failure), and the originating internal exception MUST be preserved as `__cause__` when `Database.execute` translates it to the public `ConstraintError` category.

#### Scenario: Index insert routes through mark_dirty during a transaction
- **WHEN** an active transaction is in progress and the executor invokes `index.insert(value, rowid)`
- **THEN** the B-tree page bytes are written via `storage.mark_dirty(page_id, page_bytes)` and the page id is added to the transaction's `page_dirtied` set

#### Scenario: Index insert bypasses the dirty buffer outside a transaction
- **WHEN** no active transaction is in progress and the executor invokes `index.insert(value, rowid)`
- **THEN** the B-tree page bytes are written directly to the page cache and `_pending_writes` is not consulted

### Requirement: Transaction-aware index delete

`Index.delete(key, rowid)` SHALL, when an active transaction is in progress, write the resulting B-tree page bytes to storage through `storage.mark_dirty(page_id, page_bytes)`. When no active transaction is in progress, `Index.delete` SHALL continue to write the page bytes directly to the on-disk page cache (the WP05 path). `Index.delete` MUST continue to raise `IndexMaintenanceError` on a write failure.

#### Scenario: Index delete routes through mark_dirty during a transaction
- **WHEN** an active transaction is in progress and the executor invokes `index.delete(value, rowid)`
- **THEN** the B-tree page bytes are written via `storage.mark_dirty(page_id, page_bytes)`

#### Scenario: Index delete with no match is a no-op during a transaction
- **WHEN** an active transaction is in progress and the executor invokes `index.delete(value, rowid)` for a key not present in the index
- **THEN** no `mark_dirty` call occurs and the on-disk B-tree is unchanged

### Requirement: Transaction-aware index build

`Index.build` SHALL, when an active transaction is in progress, allocate B-tree pages through the storage layer's transactional path (writing new index pages via `storage.mark_dirty` and registering metadata via the catalog). When no active transaction is in progress, `Index.build` SHALL continue to allocate pages directly (the WP05 path). If `Index.build` fails mid-insert (e.g., page-write failure during a split), the executor MUST call `TransactionManager.rollback`, which clears `_pending_writes` for the transaction's `page_dirtied` set and removes the index from the catalog registry.

#### Scenario: Index build routes through mark_dirty during a transaction
- **WHEN** an active transaction is in progress and `Index.build` runs over a non-empty table
- **THEN** every allocated index page is written via `storage.mark_dirty` and the new index is registered in the catalog registry's in-memory state

#### Scenario: Index build rollback releases allocated pages
- **WHEN** `Index.build` fails mid-insert during an active transaction and the executor invokes `TransactionManager.rollback`
- **THEN** the rollback clears `_pending_writes` for the transaction's `page_dirtied` set and the new index is removed from the catalog registry's in-memory state

#### Scenario: Index build skips NULL rows and over-length TEXT rows
- **WHEN** `Index.build` runs over a table and `iter_rows` yields a row whose key is `NULL` or whose UTF-8 byte length exceeds 32 bytes
- **THEN** that row is silently skipped per the index key-encoding contract

### Requirement: Transaction-aware index drop

`Index.drop` SHALL, when an active transaction is in progress, release the index's B-tree pages and metadata page through the storage layer's transactional path (writing through `storage.mark_dirty` for any subsequent index-page allocation that occurs during the drop). When no active transaction is in progress, `Index.drop` SHALL continue to release pages directly (the WP05 path). `Index.drop` MUST continue to raise `IndexMaintenanceError` on a page-read failure.

#### Scenario: Index drop releases pages during a transaction
- **WHEN** an active transaction is in progress and `Index.drop` runs for an existing index
- **THEN** the index is removed from the catalog registry's in-memory state and the released B-tree pages are tracked in the transaction's `page_dirtied` set

#### Scenario: Index drop rollback restores the index
- **WHEN** `Index.drop` runs during an active transaction and the executor subsequently invokes `TransactionManager.rollback`
- **THEN** the rollback restores the catalog registry's in-memory state to include the dropped index (via `IndexRegistry.register_index` + `Index.build` over the existing rows)

### Requirement: Index maintenance error translation

An `IndexMaintenanceError` raised during INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` MUST be propagated through `TransactionManager.rollback` (which clears the dirty buffer and undoes the catalog registry change) before being translated by `Database.execute` to the public `ConstraintError` category with the originating `IndexMaintenanceError` preserved as `__cause__`.

#### Scenario: IndexMaintenanceError during INSERT triggers rollback
- **WHEN** `Index.insert` raises `IndexMaintenanceError` during a `Database.execute("INSERT ...")` call inside an explicit transaction
- **THEN** the executor calls `TransactionManager.rollback` and then raises `ConstraintError` with `__cause__ == IndexMaintenanceError`

#### Scenario: IndexMaintenanceError during CREATE INDEX triggers rollback
- **WHEN** `Index.build` raises `IndexMaintenanceError` during a `Database.execute("CREATE INDEX ...")` call inside an explicit transaction
- **THEN** the executor calls `TransactionManager.rollback` and then raises `ConstraintError` with `__cause__ == IndexMaintenanceError`