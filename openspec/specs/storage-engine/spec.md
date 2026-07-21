# Storage Engine Specification

## Purpose

Define the internal storage layer that persists tinydb database state to a single-file `.db` page-based store. The storage layer is an internal module boundary and is not part of the package-root public surface.

## Requirements

### Requirement: Internal storage boundary
`tinydb.storage` SHALL be an internal module boundary. Its page, file, record, buffer pool, and exception types MUST NOT be part of the `tinydb` package-root public exports and MUST NOT be re-exported by `Database`, `tinydb.__init__`, or any other public surface introduced by this change.

#### Scenario: Public package surface excludes storage symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no storage value type, file handle, page object, or storage exception is declared as a public export

#### Scenario: Storage types are reachable only via the internal module
- **WHEN** a test imports the storage types from `tinydb.storage`
- **THEN** the import succeeds
- **THEN** the same names are not reachable from `tinydb` directly

### Requirement: Storage has no parser, executor, catalog, or Database dependency
`tinydb.storage` MUST NOT import or call into the `parser`, `executor`, `catalog`, `index`, `transaction`, `cli`, or `Database` modules. The storage layer MUST NOT use the parser, the executor, the catalog layer, the index layer, the transaction layer, the CLI, or `Database` to derive schemas, mutate state, evaluate predicates, or parse SQL.

#### Scenario: Storage imports are inspected
- **WHEN** a test enumerates the modules imported by `tinydb.storage`
- **THEN** none of the imported modules are in the `parser`, `executor`, `catalog`, `index`, `transaction`, `cli`, or `Database` boundaries

#### Scenario: Storage operates without SQL or catalog input
- **WHEN** the storage layer registers, appends, updates, deletes, or enumerates rows using only byte and table-name inputs
- **THEN** the operation completes without invoking the parser, the executor, or the catalog layer

### Requirement: Single-file .db database path
`tinydb.storage` SHALL manage a single `.db` file at a caller-provided path. Opening a non-existent path SHALL create a new `.db` file containing only the file-header page and an empty catalog root page. Opening an existing path SHALL load its schema and row data into the storage layer's in-memory state. The storage layer MUST NOT create or manage multiple files, directories, sidecar files, or auxiliary paths for one database.

#### Scenario: New .db file is created on open
- **WHEN** a caller opens a non-existent `.db` path through the storage layer
- **THEN** the storage layer creates a single file at that path containing a valid file-header page and an empty catalog root page
- **THEN** no other file or directory is created at that path

#### Scenario: Existing .db file is opened
- **WHEN** a caller opens an existing `.db` path whose file-header page is valid
- **THEN** the storage layer loads the catalog snapshot and row data from the file
- **THEN** no additional file or directory is created at that path

#### Scenario: Missing or empty path argument is rejected
- **WHEN** a caller invokes the storage open path with a `None` or empty path
- **THEN** the storage layer raises the storage-internal `InvalidStoragePathError`
- **THEN** no file is created or opened

#### Scenario: Path that is an existing directory is rejected
- **WHEN** a caller invokes the storage open path with a path that resolves to an existing directory
- **THEN** the storage layer raises the storage-internal `InvalidStoragePathError`
- **THEN** no file is created or removed inside that directory

### Requirement: File-header page format
The first page of the `.db` file SHALL be a fixed-size file-header page. It MUST begin with the magic bytes `b"TINYDB\x00\x01"` and MUST contain the page size (4096 bytes), the file format version (1), the total page count, and the catalog root page identifier. The file-header page MUST NOT be reused as a catalog or data page. A `.db` file whose first page does not begin with the expected magic bytes SHALL be rejected as corrupt.

#### Scenario: New file gets a valid file-header page
- **WHEN** the storage layer creates a new `.db` file
- **THEN** the first 16 bytes of that file equal the magic bytes `b"TINYDB\x00\x01"`
- **THEN** the first page records `page_size = 4096`, `version = 1`, and the catalog root page identifier

#### Scenario: File with invalid magic is rejected as corrupt
- **WHEN** a caller opens an existing file whose first bytes do not equal the expected magic
- **THEN** the storage layer raises the storage-internal `CorruptDatabaseError`
- **THEN** no catalog or row data is loaded from that file

#### Scenario: File with valid magic but truncated body is rejected as corrupt
- **WHEN** a caller opens an existing file whose first page begins with the expected magic bytes but whose total file length is less than `page_size` bytes, or whose body declares more pages than the file actually contains
- **THEN** the storage layer raises the storage-internal `CorruptDatabaseError`
- **THEN** no catalog or row data is loaded from that file

#### Scenario: Page identifier 0 is reserved for the file header
- **WHEN** the storage layer assigns catalog or data pages
- **THEN** it never assigns page identifier 0 to a catalog or data page

### Requirement: Fixed-size page layout
Every page in the `.db` file SHALL be exactly 4096 bytes. A page SHALL begin with a fixed-size page header followed by a data area and a slot directory that grows from the end of the page toward lower offsets. The storage layer MUST NOT mix pages of different sizes inside a single `.db` file.

#### Scenario: All pages are 4096 bytes
- **WHEN** a caller reads any page from the file
- **THEN** the page is exactly 4096 bytes long

#### Scenario: Slot directory grows from page end
- **WHEN** the storage layer writes a new record into a data page
- **THEN** the slot directory entry for that record appears at the end of the page
- **THEN** the record data appears in the data area before the slot directory

### Requirement: Page type model
The storage layer SHALL distinguish three page types: catalog pages, data pages, and free pages. The page header SHALL identify the type. Data pages MUST also identify the table they belong to and SHALL record the identifier of the next data page in the same table's chain (or a sentinel when the page is the last one in the chain).

#### Scenario: Catalog page is typed
- **WHEN** the storage layer writes a catalog page
- **THEN** that page's type is recorded as `catalog`

#### Scenario: Data page is associated with a table
- **WHEN** the storage layer allocates a data page for a table
- **THEN** that page's type is recorded as `data`
- **THEN** the page records the identifier of the table it belongs to
- **THEN** the page records the next data page identifier in the table's chain (or a sentinel when there is no next page)

#### Scenario: Free page is linked into the free list
- **WHEN** a page is released back to the storage layer
- **THEN** its type becomes `free`
- **THEN** the page is reachable from the free list for future allocation

### Requirement: Catalog snapshot persistence
The storage layer SHALL persist the catalog schema snapshot in one or more catalog pages identified by the catalog root page identifier in the file header. The catalog snapshot MUST contain, for each registered table, the table name, the schema bytes sufficient to reconstruct a `TableSchema`, the first data page identifier, and the row count. Reopening the file MUST reload the catalog snapshot into memory so that the same set of tables and row counts are observable.

#### Scenario: Catalog snapshot is written on schema change
- **WHEN** a `CREATE TABLE` or `DROP TABLE` request completes
- **THEN** the storage layer marks the catalog pages dirty
- **THEN** the snapshot reflects the new schema on the next flush

#### Scenario: Catalog snapshot is reloaded on reopen
- **WHEN** a caller closes a `.db` file and later reopens the same path
- **THEN** the storage layer reloads the same set of tables with their original schema bytes and row counts that were present at the last close

### Requirement: Row append on INSERT
The storage layer SHALL provide an `append_row(table_name, row_bytes)` operation that adds a new record to the last data page of the named table. If that page has no free slot, the storage layer SHALL allocate a new data page, link it to the table's data-page chain, and append the record there. `append_row` SHALL return the new row's monotonically-increasing row identifier.

#### Scenario: Row is appended to a non-full page
- **WHEN** the table's last data page has free space and the storage layer appends a row
- **THEN** the row occupies a free slot in that page
- **THEN** the returned row identifier is greater than any previously returned row identifier for the same table

#### Scenario: New data page is allocated when last page is full
- **WHEN** the table's last data page has no free slot and the storage layer appends a row
- **THEN** a new data page is allocated and linked into the table's chain
- **THEN** the row occupies a slot in the new page
- **THEN** the previous last page records the new page's identifier in its `next_data_page_id` field

#### Scenario: Append row on unknown table is rejected
- **WHEN** a caller invokes `append_row` for a table name not present in the catalog snapshot
- **THEN** the storage layer raises the storage-internal `UnknownTableError`

#### Scenario: Append row that exceeds per-row slot size is rejected
- **WHEN** a caller invokes `append_row` with `row_bytes` whose serialized size exceeds the page's per-row slot size (for example, a `TEXT` value whose UTF-8 byte length plus the row header exceeds the available slot capacity)
- **THEN** the storage layer raises the storage-internal `RowTooLargeError`
- **THEN** the storage layer does not write any data page, does not allocate a new page, and does not advance the row counter for the named table

### Requirement: Row update and delete
The storage layer SHALL provide an `update_row(table_name, rowid, row_bytes)` operation that overwrites the bytes of an existing row in place at its original slot, and a `delete_row(table_name, rowid)` operation that marks an existing row as deleted by tombstoning its slot and adding it back to the page's free slots. The storage layer MUST NOT relocate a row's slot during update.

#### Scenario: Row update rewrites in place
- **WHEN** a caller invokes `update_row` for an existing row
- **THEN** the bytes at that slot are replaced with the new serialized record
- **THEN** the row's slot identifier is unchanged

#### Scenario: Row delete marks tombstone
- **WHEN** a caller invokes `delete_row` for an existing row
- **THEN** the slot is marked as free in the slot directory
- **THEN** the slot can be reused by a subsequent `append_row` on the same page

#### Scenario: Update or delete of an unknown row is rejected
- **WHEN** a caller invokes `update_row` or `delete_row` for a row identifier that does not exist in the named table
- **THEN** the storage layer raises the storage-internal `UnknownRowError`

### Requirement: DROP TABLE releases all data pages
The storage layer SHALL provide an `unregister_table(name)` operation that releases every data page owned by the named table back to the free list and removes the table's entry from the catalog snapshot. After `unregister_table`, the storage layer MUST NOT return any row for that table, and a subsequent `append_row` to that table name SHALL raise the storage-internal `UnknownTableError`.

#### Scenario: DROP TABLE clears row data and frees pages
- **WHEN** a caller invokes `unregister_table` for a registered table
- **THEN** the table's data pages are added to the free list
- **THEN** the table's entry is removed from the catalog snapshot
- **THEN** no row read for that table returns a previously-stored record

#### Scenario: DROP TABLE on unknown name is rejected
- **WHEN** a caller invokes `unregister_table` for a table name not present in the catalog snapshot
- **THEN** the storage layer raises the storage-internal `UnknownTableError`

### Requirement: Row enumeration
The storage layer SHALL provide an `iter_rows(table_name)` operation that yields every non-tombstoned row of the named table in slot-traversal order (page by page, slot by slot). It MUST NOT yield tombstoned slots, MUST NOT touch the catalog layer, and MUST NOT parse SQL.

#### Scenario: All live rows are yielded in slot order
- **WHEN** a caller enumerates rows of a table after several `append_row`, `update_row`, and `delete_row` operations
- **THEN** every non-tombstoned row appears exactly once in the iteration
- **THEN** the iteration order matches the order of slots within each data page and the order of data pages in the table's chain

#### Scenario: Iterating an unknown table is rejected
- **WHEN** a caller invokes `iter_rows` for a table name not present in the catalog snapshot
- **THEN** the storage layer raises the storage-internal `UnknownTableError`

### Requirement: Buffer pool with FIFO eviction
The storage layer SHALL maintain an in-memory page cache keyed by page identifier. When the cache is full and a new page is loaded, the least recently loaded page SHALL be evicted; if that page is dirty, it SHALL be written back to the file before eviction. The buffer pool MUST NOT acquire locks or threads and MUST rely only on Python standard library data structures.

#### Scenario: Page is loaded into the cache on first read
- **WHEN** a caller reads a page that is not yet in the cache
- **THEN** the page appears in the cache after the read

#### Scenario: Dirty page is flushed on eviction
- **WHEN** a dirty page is evicted from the cache
- **THEN** its latest bytes are written to the file before the cache entry is released

### Requirement: Atomic flush with temporary file
The storage layer SHALL provide a `flush` operation that writes all dirty pages to a temporary file path adjacent to the `.db` file, calls `fsync` on the temporary file, and then atomically renames the temporary file over the `.db` file. If the write or rename fails, the existing `.db` file MUST remain intact and the storage layer SHALL raise the storage-internal `StorageIOError`.

#### Scenario: Successful flush leaves a complete .db file
- **WHEN** a caller invokes `flush` after a sequence of dirty writes
- **THEN** the `.db` file at the original path contains all flushed pages
- **THEN** no temporary file remains at the path

#### Scenario: Failed flush leaves the original .db intact
- **WHEN** writing the temporary file fails partway through a `flush`
- **THEN** the original `.db` file at the original path remains unchanged
- **THEN** the storage layer raises the storage-internal `StorageIOError`
- **THEN** no partial `.db` file replaces the original

### Requirement: Storage internal error model
The storage layer SHALL expose an internal exception hierarchy rooted at `StorageError` and including subclasses for invalid storage path, unknown table, unknown row, storage I/O failure, corrupt database, and row payload exceeding the per-row slot size. The root class and all subclasses MUST inherit from `Exception` and MUST NOT inherit from the public `TinyDBError` tree. They MUST NOT be added to the `tinydb` package-root public exports. The storage layer MUST raise the subclass whose category matches the failure mode, and callers MUST be able to distinguish each failure mode by exception type.

#### Scenario: Each storage failure has a distinct exception type
- **WHEN** the storage layer rejects a request for an invalid storage path, unknown table, unknown row, storage I/O failure, corrupt database, or a row payload that exceeds the per-row slot size
- **THEN** it raises the storage-internal exception class whose name matches the failure mode: `InvalidStoragePathError`, `UnknownTableError`, `UnknownRowError`, `StorageIOError`, `CorruptDatabaseError`, or `RowTooLargeError`
- **THEN** every raised exception is an instance of `StorageError` and is not an instance of any other storage-internal subclass except via that subclass

#### Scenario: Storage errors are not part of the public surface
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no `StorageError` or its storage-internal subclasses are declared as public exports

### Requirement: Storage test coverage
The change SHALL provide automated storage tests that directly exercise the file-header page format, page layout, page types, record serialization for each `ColumnType`, the catalog snapshot round-trip across reopen, row append/update/delete, table drop, row enumeration, buffer pool eviction of dirty pages, atomic flush, corrupt-file rejection, and the storage module's import isolation. The documentation tests MUST also assert that `README.md` and `docs/architecture.md` describe the storage boundary, the fact that it does not yet expose SQL execution or `QueryResult` production, and the fact that the package still has no third-party runtime dependency.

#### Scenario: Storage test suite is enumerated
- **WHEN** the automated storage tests for this change are collected
- **THEN** each requirement in this specification is matched by at least one direct test
- **THEN** the suite includes tests for success and failure of every documented storage operation

#### Scenario: Storage tests run without database subsystems
- **WHEN** the storage test suite runs without a configured parser, executor, catalog layer, index, transaction manager, or CLI
- **THEN** the suite passes without invoking any of those subsystems

#### Scenario: Documentation describes the storage boundary
- **WHEN** a documentation test reads `README.md` and `docs/architecture.md`
- **THEN** both files describe the storage boundary, the fact that it does not yet expose SQL execution or `QueryResult` production, and the fact that the package still has no third-party runtime dependency

### Requirement: Write-ahead log companion file
The storage layer SHALL maintain a single-file append-only write-ahead log at `<db_path>.wal` alongside the `.db` file. The WAL file SHALL consist of fixed-size 4096-byte frames. Each frame SHALL begin with a 64-byte header, followed by the frame body and zero-padding to the 4096-byte boundary. The frame header magic SHALL be `b"WP06\x00\x01\x00\x00"` and MUST NOT be reused by any other file in `tinydb`. The WAL file MUST NOT be imported, opened, read, or written by `tinydb.parser`, `tinydb.catalog`, `tinydb.executor`, `tinydb.index`, `tinydb.transaction`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root; all interaction with the WAL file MUST go through the `wal_append` / `wal_truncate` / `wal_iter_from` / `wal_exists` primitives exposed by `tinydb.storage`.

#### Scenario: WAL file lives next to the .db file
- **WHEN** `Database.open(path)` opens `path`
- **THEN** the storage layer is capable of appending to `<db_path>.wal` and reading it on subsequent `recover()` calls

#### Scenario: WAL header magic matches WP06
- **WHEN** a test reads the first 16 bytes of `<db_path>.wal` after a `wal_append` call
- **THEN** the bytes equal `b"WP06\x00\x01\x00\x00"`

#### Scenario: WAL frame is exactly 4096 bytes
- **WHEN** a test measures the file offset after reading one frame
- **THEN** the offset is exactly 4096 bytes greater than the offset before the read

### Requirement: WAL append persistence primitive
`storage.wal_append(record_bytes) -> int` SHALL append `record_bytes` to `<db_path>.wal` as a single 4096-byte frame with the frame header constructed by the storage layer, `fsync` the file, and return the LSN of the appended frame. The LSN MUST be a non-negative integer that increases by exactly one for each appended frame. The first LSN returned for an empty WAL MUST be `0`. After `wal_append` returns, the WAL file MUST contain the new frame and the data MUST survive process crash (assuming the OS `fsync` succeeded). `wal_append` MUST raise `WALCorruptError` when `len(record_bytes)` exceeds `4096 - 64 = 4032` bytes and MUST leave the WAL file length unchanged on rejection.

#### Scenario: First append returns LSN 0
- **WHEN** a caller invokes `wal_append(b"...")` against an empty `<db_path>.wal`
- **THEN** the returned LSN is `0`

#### Scenario: Subsequent appends return increasing LSNs
- **WHEN** a caller invokes `wal_append` three times in sequence
- **THEN** the returned LSNs are `0`, `1`, `2` in order

#### Scenario: Appended frame is durable
- **WHEN** `wal_append` returns successfully
- **THEN** the frame bytes are visible in `<db_path>.wal` from a subsequent `wal_iter_from(0)` call

#### Scenario: Oversized body is rejected
- **WHEN** `wal_append(record_bytes)` is called with `len(record_bytes) > 4032`
- **THEN** the storage layer raises `WALCorruptError` and the WAL file length is unchanged

### Requirement: WAL truncate persistence primitive
`storage.wal_truncate(lsn) -> None` SHALL truncate `<db_path>.wal` to `lsn * 4096` bytes. After `wal_truncate(0)`, the WAL file length MUST be `0`. After `wal_truncate(n)` for `n > 0`, the WAL file length MUST be exactly `n * 4096` bytes. The truncation MUST be durable (`fsync` is called before the truncate returns). If `<db_path>.wal` does not exist, `wal_truncate` is a no-op.

#### Scenario: Truncate to 0 clears the file
- **WHEN** a caller invokes `wal_truncate(0)` on a WAL containing frames
- **THEN** the WAL file length is `0`

#### Scenario: Truncate to n keeps n frames
- **WHEN** a caller invokes `wal_truncate(3)` on a WAL containing 5 frames
- **THEN** the WAL file length is `12288` bytes (3 * 4096)

#### Scenario: Truncate on missing WAL is a no-op
- **WHEN** `<db_path>.wal` does not exist and a caller invokes `wal_truncate(0)`
- **THEN** the call returns without raising and no file is created

### Requirement: WAL iter persistence primitive
`storage.wal_iter_from(lsn) -> Iterator[bytes]` SHALL yield the body bytes of every frame in `<db_path>.wal` from LSN `lsn` to the end of the file, in LSN order. Each yielded value MUST be the decoded body of one frame, in the same order as the corresponding `wal_append` calls. The iterator MUST stop at end-of-file. The iterator MUST raise `WALCorruptError` if any frame's CRC32 does not match its body, if the frame header's magic bytes are not `b"WP06\x00\x01\x00\x00"`, or if the file length is not a multiple of 4096 (a truncated trailing frame is treated as end-of-file and does not raise).

#### Scenario: Iter returns appended bodies in order
- **WHEN** a caller invokes `wal_iter_from(0)` after `wal_append(b"X")`, `wal_append(b"Y")`, `wal_append(b"Z")`
- **THEN** the iterator yields `b"X"`, `b"Y"`, `b"Z"` in that order

#### Scenario: Iter from a non-zero LSN skips earlier frames
- **WHEN** a caller invokes `wal_iter_from(2)` after three `wal_append` calls
- **THEN** the iterator yields only the body of the third frame

#### Scenario: Iter on an empty WAL yields nothing
- **WHEN** a caller invokes `wal_iter_from(0)` on an empty (or non-existent) WAL
- **THEN** the iterator yields no values

#### Scenario: Iter with CRC mismatch raises WALCorruptError
- **WHEN** a frame in the WAL has been corrupted such that its body no longer matches its `body_crc32`
- **THEN** `wal_iter_from(0)` raises `WALCorruptError` at that frame

#### Scenario: Iter with bad magic raises WALCorruptError
- **WHEN** a frame in the WAL has a magic field that does not equal `b"WP06\x00\x01\x00\x00"`
- **THEN** `wal_iter_from(0)` raises `WALCorruptError` at that frame

#### Scenario: Iter with truncated trailing bytes stops cleanly
- **WHEN** the WAL file length is not a multiple of 4096 (for example, an incomplete final frame from a crash)
- **THEN** `wal_iter_from(0)` yields the complete frames and stops at the boundary of the last complete frame without raising

### Requirement: WAL existence probe
`storage.wal_exists() -> bool` SHALL return `True` when `<db_path>.wal` exists on disk and `False` otherwise. The TransactionManager SHALL consult `wal_exists()` before invoking `recover()` and SHALL skip recovery entirely when the file does not exist, preserving WP05 behavior on a `.db` opened for the first time.

#### Scenario: wal_exists returns False on a fresh .db
- **WHEN** `Database.open(path)` opens a `.db` file with no companion `<db_path>.wal`
- **THEN** `storage.wal_exists()` returns `False` and `TransactionManager.recover()` is a no-op

#### Scenario: wal_exists returns True after the first append
- **WHEN** `wal_append(b"...")` runs against an empty WAL
- **THEN** `wal_exists()` returns `True`

### Requirement: Transaction dirty page buffer
The storage layer SHALL maintain an in-memory `_pending_writes: Dict[int, bytes]` dictionary (key = page id, value = latest 4 KB page bytes) and a `_active_tx` reference. The buffer is consulted by the read paths when an active transaction is in progress. `storage.mark_dirty(page_id, page_bytes)` SHALL write `(page_id, page_bytes)` to `_pending_writes` and add `page_id` to `_active_tx.page_dirtied` when an active transaction is in progress; outside an active transaction, `mark_dirty` SHALL update the page cache directly and MUST NOT write to `_pending_writes`. `storage.read_through_pending(page_id)` SHALL return `_pending_writes[page_id]` if present and an active transaction is in progress, otherwise return `None`. `storage.clear_pending_writes(page_ids)` SHALL delete every `page_id` in `page_ids` from `_pending_writes` and leave the on-disk page cache untouched.

#### Scenario: mark_dirty routes to _pending_writes during a transaction
- **WHEN** an active transaction is in progress and a caller invokes `mark_dirty(page_id=7, page_bytes=...)`
- **THEN** `_pending_writes[7]` equals the supplied bytes and `7 in _active_tx.page_dirtied`

#### Scenario: mark_dirty bypasses _pending_writes outside a transaction
- **WHEN** no active transaction is in progress and a caller invokes `mark_dirty(page_id=7, page_bytes=...)`
- **THEN** the page cache for page 7 reflects the new bytes and `_pending_writes` does not contain key `7`

#### Scenario: read_through_pending returns pending bytes during a transaction
- **WHEN** an active transaction is in progress and `_pending_writes[7]` exists
- **THEN** `read_through_pending(7)` returns those bytes and the page cache is not consulted

#### Scenario: read_through_pending returns None outside a transaction
- **WHEN** no active transaction is in progress
- **THEN** `read_through_pending(7)` returns `None` regardless of any leftover `_pending_writes` entry

#### Scenario: clear_pending_writes removes only listed pages
- **WHEN** `clear_pending_writes([7, 9])` runs with `_pending_writes == {7: ..., 9: ..., 11: ...}`
- **THEN** the resulting `_pending_writes` is `{11: ...}` and the page cache is untouched

### Requirement: Row operations route through mark_dirty during a transaction
When an active transaction is in progress, `storage.append_row`, `update_row`, `delete_row`, `unregister_table`, index page allocation, and `write_index_page` SHALL route the resulting page bytes through `mark_dirty`. The methods MUST continue to return the same values as in WP05 / WP03 (rowid for `append_row`, etc.) regardless of transaction state.

#### Scenario: append_row marks dirty during a transaction
- **WHEN** an active transaction is in progress and `append_row("t", row_bytes)` runs
- **THEN** the new row's data page is registered in `_pending_writes` via `mark_dirty`, the method returns the new rowid, and no `.db` flush happens before `commit`

#### Scenario: append_row bypasses dirty buffer outside a transaction
- **WHEN** no active transaction is in progress and `append_row("t", row_bytes)` runs
- **THEN** the method returns the new rowid and the new page bytes are written to the page cache without populating `_pending_writes`

### Requirement: Read paths consult read_through_pending during a transaction
When an active transaction is in progress, `storage.iter_rows`, `read_row`, `iter_index_pages`, and `read_index_page` SHALL consult `read_through_pending(page_id)` first and return the pending bytes if present. When no active transaction is in progress, the WP05 / WP03 read path is used unchanged.

#### Scenario: read_row returns pending bytes during a transaction
- **WHEN** an active transaction is in progress and a row's page has been marked dirty with new bytes
- **THEN** `read_row` returns the latest in-memory bytes (not the on-disk bytes)

#### Scenario: iter_rows reflects inserted rows during a transaction
- **WHEN** an active transaction has appended a new row through `append_row`
- **THEN** `iter_rows` for the same table yields the inserted row

#### Scenario: iter_rows returns committed state outside a transaction
- **WHEN** no active transaction is in progress
- **THEN** `iter_rows` ignores `_pending_writes` and returns the on-disk rows unchanged

### Requirement: WALCorruptError internal exception
`tinydb.storage` SHALL define `WALCorruptError(Exception)`. It MUST inherit from `Exception` only (not from any public `TinyDBError` subclass) and MUST NOT be added to the `tinydb` package-root public exports. `Database.open` translates a `WALCorruptError` observed during `TransactionManager.recover()` into the public `StorageError` category with the originating `WALCorruptError` preserved as `__cause__`.

#### Scenario: WALCorruptError does not inherit TinyDBError
- **WHEN** `WALCorruptError` is instantiated
- **THEN** the resulting object is not an instance of any public `TinyDBError` subclass

#### Scenario: WALCorruptError is not exported from the package root
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** `WALCorruptError` is not declared as a public export

#### Scenario: Database.open translates WALCorruptError to StorageError
- **WHEN** `TransactionManager.recover()` raises `WALCorruptError` and the error reaches `Database.open`
- **THEN** `Database.open` raises the public `StorageError` with `__cause__` set to the originating `WALCorruptError`