# Index Engine Specification

## Purpose

Define the internal `tinydb.index` module that owns the single-column B-tree data structure, the index value-object model, the runtime-injected storage page IO interface, and the internal exceptions raised on index operations. The module is the foundation that the `index-ddl-execution`, `basic-dml-execution`, `query-execution`, and `database-api-contract` capabilities all consume when the executor chooses an index access path or maintains an index on `INSERT` / `UPDATE` / `DELETE`.

## Requirements

### Requirement: Internal index boundary

`tinydb.index` SHALL be an internal module boundary. Its `IndexDefinition`, `IndexKey`, `IndexEntry`, `Index`, internal exception types, and any helper used to encode, decode, or compare index keys MUST NOT be part of the `tinydb` package-root public exports and MUST NOT be re-exported by `Database`, `tinydb.__init__`, or any other public surface introduced by this change.

#### Scenario: Public package surface excludes index symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no `IndexDefinition`, `IndexKey`, `IndexEntry`, `Index`, `IndexMaintenanceError`, or `IndexNotFoundError` is declared as a public export

#### Scenario: Index types are reachable only via the internal module
- **WHEN** a test imports the index types from `tinydb.index`
- **THEN** the import succeeds
- **THEN** the same names are not reachable from the `tinydb` package root directly

### Requirement: Index dependency isolation

`tinydb.index` MUST NOT perform a module-level `import` of `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.executor`, `tinydb.transaction`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root. The module MAY import `__future__`, `dataclasses`, `enum`, `struct`, `typing`, and other parts of the Python standard library. All interaction with on-disk index pages MUST happen through a runtime-injected page IO protocol that conforms to `tinydb.index._IndexPageIO` and is supplied by `tinydb.executor` or `tinydb.catalog` when the `Index` instance is constructed. The module MUST NOT parse SQL and MUST NOT own transaction state.

#### Scenario: Module imports are inspected
- **WHEN** a boundary test enumerates the modules imported by `tinydb.index`
- **THEN** every imported name belongs to `__future__`, `dataclasses`, `enum`, `struct`, `typing`, or the Python standard library
- **THEN** no imported name belongs to `parser`, `catalog`, `storage`, `executor`, `transaction`, `cli`, `database`, or the package root

#### Scenario: Page IO is supplied at runtime
- **WHEN** a caller constructs an `Index` instance
- **THEN** the constructor receives the runtime page IO protocol object and stores it on the instance
- **THEN** the constructor does not call any module-level function from `tinydb.storage` during instantiation

#### Scenario: Index operations never invoke SQL parsing
- **WHEN** an `Index` instance performs `search`, `range`, `insert`, or `delete`
- **THEN** no SQL text is tokenized or parsed
- **THEN** no parser AST node type is imported in the call path

### Requirement: Single-column indexable types

The index engine SHALL accept single-column indexes built on columns whose declared `ColumnType` is one of `INT`, `FLOAT`, `TEXT`, or `BOOL`. The index engine SHALL refuse to construct or operate on indexes declared on any other `ColumnType` and SHALL refuse to insert, search, or range over key values that are `None` (the SQL `NULL` value). A `None` key SHALL NOT produce an `IndexEntry` and SHALL NOT trigger an `IndexMaintenanceError`.

#### Scenario: INT key is accepted
- **WHEN** an `Index` is `insert`-ed with a `(key=42, rowid=7)` tuple and the index was declared on an `INT` column
- **THEN** the entry is added to the B-tree and `search(42)` returns a rowid sequence that includes `7`

#### Scenario: FLOAT key is accepted
- **WHEN** an `Index` is `insert`-ed with a `(key=1.5, rowid=8)` tuple and the index was declared on a `FLOAT` column
- **THEN** the entry is added to the B-tree and `search(1.5)` returns a rowid sequence that includes `8`

#### Scenario: TEXT key up to 32 bytes is accepted
- **WHEN** an `Index` is `insert`-ed with a `(key="abc", rowid=9)` tuple and the index was declared on a `TEXT` column
- **THEN** the entry is added to the B-tree and `search("abc")` returns a rowid sequence that includes `9`

#### Scenario: TEXT key longer than 32 bytes is silently skipped
- **WHEN** an `Index` is `insert`-ed with a `(key="a" * 64, rowid=12)` tuple and the index was declared on a `TEXT` column
- **THEN** no entry is added to the B-tree and no exception is raised
- **THEN** `search("a" * 64)` returns an empty tuple (the row remains reachable only via the full-table-scan path)

#### Scenario: BOOL key is accepted
- **WHEN** an `Index` is `insert`-ed with a `(key=True, rowid=10)` tuple and the index was declared on a `BOOL` column
- **THEN** the entry is added to the B-tree and `search(True)` returns a rowid sequence that includes `10`

#### Scenario: NULL key is silently skipped
- **WHEN** an `Index` is `insert`-ed with a `(key=None, rowid=11)` tuple
- **THEN** no entry is added to the B-tree and no exception is raised

#### Scenario: Non-indexable column type is rejected by the catalog before Index construction
- **WHEN** a caller invokes `IndexRegistry.register_index(name, table_name, column_name, column_type)` with a `column_type` that is not `INT`, `FLOAT`, `TEXT`, or `BOOL`
- **THEN** the catalog raises a catalog-internal rejection (e.g. `TypeMismatchError`) and `Index.__init__` is never invoked
- **THEN** no page IO is performed and no `Index.build` runs

#### Scenario: Index constructor does not invoke page IO and does not re-validate column type
- **WHEN** an `Index` instance is constructed via `Index.__init__(index_definition, metadata_page_id, page_io)` with a fully-validated `IndexDefinition`
- **THEN** the constructor stores `page_io` and the metadata page identifier
- **THEN** the constructor does not invoke any page IO method and does not raise on the column type
- **THEN** the resulting `Index` instance is ready for subsequent `search` / `range` / `insert` / `delete` / `build` / `drop` calls but holds no cached page contents

### Requirement: B-tree search operation

The `Index.search(key)` operation SHALL descend from the root page of the B-tree to the relevant leaf page using the key type's sort encoding and SHALL return a tuple of row identifiers whose stored key equals the queried key. The operation SHALL tolerate duplicate keys (multiple rows sharing the same value) by returning every matching rowid in slot-traversal order. The operation MUST raise `IndexMaintenanceError` if a node page read fails or if the B-tree structure is corrupted in a way the engine cannot recover from internally.

#### Scenario: search returns the matching rowid
- **WHEN** the B-tree contains the entries `(key=1, rowid=100)` and `(key=1, rowid=101)` and a caller invokes `search(1)`
- **THEN** the returned tuple contains both `100` and `101` in ascending slot order

#### Scenario: search with no match returns an empty tuple
- **WHEN** the B-tree contains entries for keys `1` and `3` and a caller invokes `search(2)`
- **THEN** the returned tuple is empty

#### Scenario: search on an empty tree returns an empty tuple
- **WHEN** the B-tree has no entries and a caller invokes `search(0)`
- **THEN** the returned tuple is empty

#### Scenario: search on a corrupted node raises IndexMaintenanceError
- **WHEN** a `read_index_page` call returns bytes that do not parse as a leaf or internal node of the declared key type
- **THEN** `search` raises `IndexMaintenanceError`

### Requirement: B-tree range operation

The `Index.range(lo, hi, inclusive_lo, inclusive_hi)` operation SHALL walk the leaf chain starting from the first leaf page, collect every row identifier whose stored key satisfies the predicate `lo op_lo key op_hi hi` where `op_lo` and `op_hi` are derived from the `inclusive_lo` and `inclusive_hi` flags, and SHALL return the rowids in ascending key order (and ascending slot order within a key). The operation MUST raise `IndexMaintenanceError` if any leaf page read fails.

#### Scenario: closed range returns keys inside the bounds
- **WHEN** the B-tree contains entries for keys `1, 2, 3, 4, 5` and a caller invokes `range(2, 4, inclusive_lo=True, inclusive_hi=True)`
- **THEN** the returned tuple contains the rowids for keys `2`, `3`, and `4` in that order

#### Scenario: half-open range excludes the bound
- **WHEN** the B-tree contains entries for keys `1, 2, 3, 4, 5` and a caller invokes `range(2, 4, inclusive_lo=True, inclusive_hi=False)`
- **THEN** the returned tuple contains only the rowids for keys `2` and `3`

#### Scenario: empty range returns an empty tuple
- **WHEN** the B-tree contains entries for keys `1, 5, 10` and a caller invokes `range(2, 4, inclusive_lo=True, inclusive_hi=True)`
- **THEN** the returned tuple is empty

#### Scenario: range reads traverse the leaf chain
- **WHEN** the B-tree spans multiple leaf pages and a caller invokes `range(lo, hi, True, True)`
- **THEN** the implementation walks from `first_leaf_page_id` until the upper bound is exceeded without revisiting a page

### Requirement: B-tree insert operation

The `Index.insert(key, rowid)` operation SHALL locate the leaf page responsible for the key, allocate a free or deleted slot (or split the page when no slot is available), persist the updated page, propagate any split upward through parent internal pages, and finally update the metadata page so that the new root and `first_leaf_page_id` are recorded. The operation MUST raise `IndexMaintenanceError` when any page IO call fails; when the failure occurs after some pages have already been written, the operation SHALL return the B-tree to a state that the access-path layer can recognise as unavailable (either by rolling back the previously written pages or by leaving a clearly detectable inconsistency that the next `search` or `range` raises `IndexMaintenanceError` for).

#### Scenario: insert into a non-full leaf persists and updates counts
- **WHEN** the leaf page responsible for a key has at least one free slot and the caller invokes `insert(7, 1000)`
- **THEN** the leaf page is written back through `write_index_page`
- **THEN** a subsequent `search(7)` returns a rowid sequence that includes `1000`

#### Scenario: insert into a full leaf triggers a split
- **WHEN** the leaf page responsible for a key has zero free slots and the caller invokes `insert(7, 1000)`
- **THEN** the implementation allocates new pages via the page IO protocol
- **THEN** the split key is propagated to the parent internal page (or to a new root if there was no parent)
- **THEN** a subsequent `search(7)` returns a rowid sequence that includes `1000`

#### Scenario: insert with write failure raises IndexMaintenanceError
- **WHEN** a `write_index_page` call raises during `insert`
- **THEN** `insert` raises `IndexMaintenanceError`
- **THEN** no caller-visible side effect remains beyond what the page IO layer itself retained

#### Scenario: insert with NULL key is a no-op
- **WHEN** a caller invokes `insert(None, 123)`
- **THEN** no page IO call is made and no exception is raised

### Requirement: B-tree delete operation

The `Index.delete(key, rowid)` operation SHALL locate the leaf page containing the matching `(key, rowid)` slot, mark that slot as deleted, and persist the leaf page. The operation SHALL rebalance with a sibling leaf when the leaf falls below the configured free-slot threshold, merge siblings when neither can rebalance, and adjust any internal separator keys as a consequence; root simplification (removing the root internal page and promoting its single child when the tree shrinks) is also part of the operation. The operation MUST raise `IndexMaintenanceError` when any page IO call fails and SHALL NOT silently leave the tree in a state where subsequent searches would return wrong rowids.

#### Scenario: delete marks the matching slot
- **WHEN** the B-tree contains `(key=42, rowid=500)` and a caller invokes `delete(42, 500)`
- **THEN** the slot is marked deleted in the leaf page
- **THEN** `search(42)` no longer returns `500`

#### Scenario: delete with no match is a no-op
- **WHEN** the B-tree contains no entry with the supplied `(key, rowid)` pair and a caller invokes `delete(99, 500)`
- **THEN** no exception is raised and the B-tree shape is unchanged

#### Scenario: delete with write failure raises IndexMaintenanceError
- **WHEN** a `write_index_page` call raises during `delete`
- **THEN** `delete` raises `IndexMaintenanceError`

### Requirement: Index root introspection

`Index.root_page_id()` SHALL return the integer page identifier of the B-tree's current root (leaf or internal page, depending on tree height) as recorded in the metadata page. The metadata page's `tree_height`, `first_leaf_page_id`, and `root_*_page_id` fields SHALL be updated atomically with respect to `search` / `range` results; in particular, after a successful `insert` that promotes the root, a subsequent `search` SHALL observe the new root.

#### Scenario: Initial root is recorded by build
- **WHEN** an `Index.build` reconstruction completes successfully
- **THEN** `root_page_id()` returns the B-tree root leaf page identifier as recorded in the metadata page's `root_leaf_or_internal_page_id` field

#### Scenario: Root changes after a root-promoting insert
- **WHEN** an `insert` causes the tree height to grow from 1 to 2
- **THEN** `root_page_id()` returns the newly promoted internal page identifier
- **THEN** `search` for any inserted key still locates the entry

#### Scenario: read_index_page is invoked through the page IO protocol
- **WHEN** `search`, `range`, `insert`, or `delete` needs to load a page
- **THEN** the call is dispatched through the page IO protocol object supplied at construction time
- **THEN** no `tinydb.storage` module-level function is invoked from `tinydb.index`

### Requirement: Internal index exceptions

`tinydb.index` SHALL define two internal exceptions: `IndexMaintenanceError` and `IndexNotFoundError`. Both MUST inherit from `Exception` and MUST NOT inherit from the public `TinyDBError` tree. Both MUST be reachable only through `tinydb.index` and MUST NOT be added to the `tinydb` package-root public exports. The executor and the catalog layer translate `IndexMaintenanceError` and `IndexNotFoundError` to the public `ConstraintError` through the existing `_EXECUTOR_ERROR_MAP` channel; they do not become public surface.

#### Scenario: Internal exceptions are not public exports
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** `IndexMaintenanceError` and `IndexNotFoundError` are not declared as public exports

#### Scenario: Internal exceptions are reachable via the index module
- **WHEN** a test imports the two exceptions from `tinydb.index`
- **THEN** the imports succeed
- **THEN** the same names are not reachable from the `tinydb` package root directly

#### Scenario: Internal exceptions do not inherit TinyDBError
- **WHEN** either `IndexMaintenanceError` or `IndexNotFoundError` is instantiated
- **THEN** the resulting object is not an instance of any public `TinyDBError` subclass

#### Scenario: Internal exceptions are translated to ConstraintError
- **WHEN** an `Index` operation raises `IndexMaintenanceError` during `INSERT` / `UPDATE` / `DELETE` and the error reaches `Database.execute`
- **THEN** `Database.execute` raises `ConstraintError`
- **THEN** the raised `ConstraintError`'s `__cause__` is the originating `IndexMaintenanceError`

### Requirement: Index engine test coverage

The change SHALL provide automated index engine tests that directly exercise: the `search` operation with single match, multiple matches, no match, and empty tree; the `range` operation with closed, half-open, and empty ranges across multi-leaf trees; the `insert` operation on non-full leaves, on full leaves that trigger splits, and on root-promoting splits; the `delete` operation with single match, no match, and rebalance / merge paths; `Index.build` reconstruction from the storage row iterator; the index boundary assertions (no parser, no executor, no storage module-level imports); and the index internal exception model. Each test SHALL provide direct evidence for at least one scenario's `THEN` clause in this specification.

#### Scenario: Index test suite is enumerated
- **WHEN** the automated index engine tests for this change are collected
- **THEN** the suite includes success and failure tests for `search`, `range`, `insert`, `delete`, `Index.build`, the boundary isolation, and the internal exception model

#### Scenario: Index tests run without executor or parser
- **WHEN** the index engine test suite runs without a configured executor, parser, catalog layer, transaction manager, CLI, or `Database`
- **THEN** the suite passes without invoking any of those subsystems

#### Scenario: Index tests use the runtime-injected page IO protocol
- **WHEN** a test instantiates an `Index`
- **THEN** the test provides a page IO object that implements `read_index_page`, `write_index_page`, `allocate_index_pages`, and `release_index_pages`
- **THEN** the test does not import `tinydb.storage` modules to satisfy the dependency

### Requirement: Index build operation

`Index.build(table_name, column_name, column_type, *, page_io, iter_rows) -> Index` SHALL reconstruct a B-tree from the existing row data of the named table. The operation MUST allocate one metadata page and one initial root leaf page via `page_io.allocate_index_pages`, MUST iterate every row exposed by the supplied `iter_rows(table_name)` callable, MUST compute the indexed column value for each row, MUST silently skip rows whose value is `None`, MUST silently skip rows whose `TEXT` value's UTF-8 byte length exceeds 32, and MUST call `Index.insert(value, rowid)` for every remaining row. The operation MUST be atomic with respect to page IO: when any `Index.insert` raises `IndexMaintenanceError` after some pages have been allocated, the build operation SHALL release every page it allocated through `page_io.release_index_pages` and SHALL rethrow `IndexMaintenanceError`. The operation MUST NOT mutate any existing storage row, MUST NOT touch the catalog, and MUST NOT depend on the page IO protocol being implemented by `tinydb.storage` at module-import time.

#### Scenario: Build with non-empty table populates the index
- **WHEN** `Index.build` iterates a table whose indexed column holds the values `1`, `2`, `3` on three rows with rowids `100`, `101`, `102`
- **THEN** the resulting `Index.search(1)` returns a rowid sequence containing `100`
- **THEN** `Index.search(2)` returns a rowid sequence containing `101`
- **THEN** `Index.search(3)` returns a rowid sequence containing `102`
- **THEN** `Index.root_page_id()` returns the root leaf page identifier recorded in the metadata page

#### Scenario: Build skips NULL rows
- **WHEN** `Index.build` iterates a table where one row's indexed column value is `None`
- **THEN** no entry is added for that row
- **THEN** `Index.search(None)` returns an empty tuple

#### Scenario: Build skips TEXT rows whose UTF-8 byte length exceeds 32
- **WHEN** `Index.build` iterates a table where one row's indexed `TEXT` column value has UTF-8 length 64
- **THEN** no entry is added for that row
- **THEN** the row remains reachable via the full-table-scan path but not via `Index.search`

#### Scenario: Build with mid-insert failure releases allocated pages
- **WHEN** `Index.insert` raises `IndexMaintenanceError` after some pages have been allocated during `Index.build`
- **THEN** `Index.build` releases every page it allocated through `page_io.release_index_pages`
- **THEN** `Index.build` rethrows `IndexMaintenanceError`
- **THEN** no partial B-tree state remains observable from any subsequent `Index.search`

#### Scenario: Build with iter_rows yielding zero rows returns an empty index
- **WHEN** `Index.build` iterates an empty table
- **THEN** `Index.root_page_id()` returns a valid root leaf page identifier
- **THEN** every `Index.search` returns an empty tuple

### Requirement: Index drop operation

`Index.drop()` SHALL release every page owned by this B-tree — including the metadata page, every leaf page reachable from `metadata.first_leaf_page_id` via the leaf-chain next-pointer field, and every internal page reachable by walking the root internal page's child pointers — by invoking `page_io.release_index_pages` once with the full collected set of page identifiers. The operation MUST release the metadata page last (placed at the end of the page-id list) so that a partial failure leaves the metadata page as the single authoritative record of what is still live. The operation MUST raise `IndexMaintenanceError` if a `page_io.read_index_page` call fails during the leaf-chain or child-pointer traversal, and in that case MUST release every page successfully enumerated so far before rethrowing. After `Index.drop` returns successfully, every subsequent `Index.search`, `Index.range`, `Index.insert`, or `Index.delete` invocation MUST raise `IndexMaintenanceError`.

#### Scenario: Drop releases metadata page and every node page
- **WHEN** an `Index` has a metadata page and a non-empty B-tree and the caller invokes `Index.drop()`
- **THEN** the metadata page identifier and every B-tree node page identifier observed during leaf-chain and child-pointer traversal are passed to `page_io.release_index_pages`
- **THEN** a subsequent `Index.search` raises `IndexMaintenanceError`

#### Scenario: Drop with page-read failure still releases enumerated pages
- **WHEN** a `page_io.read_index_page` call raises during the leaf-chain or child-pointer traversal of `Index.drop()`
- **THEN** `Index.drop` releases every page successfully enumerated so far
- **THEN** `Index.drop` raises `IndexMaintenanceError`

#### Scenario: Drop on a single-page (height-1) index still releases the metadata page and root leaf
- **WHEN** an `Index` consists of one metadata page plus one root leaf page and the caller invokes `Index.drop()`
- **THEN** both page identifiers are passed to `page_io.release_index_pages` with the metadata page last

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