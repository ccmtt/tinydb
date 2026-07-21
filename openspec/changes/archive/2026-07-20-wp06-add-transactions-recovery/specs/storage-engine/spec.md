# storage-engine delta (WP06 transactions)

## ADDED Requirements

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