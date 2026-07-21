# Transaction Engine Specification

## Purpose

Define the internal `tinydb.transaction` module that owns the transaction state machine, the `Transaction` / `TransactionManager` / WAL frame value objects, the single-file append-only `<db_path>.wal` write-ahead log layout, the `begin` / `current_or_begin` / `commit` / `rollback` coordination primitives, and the `recover()` entry point that `Database.open` invokes at startup. The module is the foundation that the `transaction-dml-integration`, `basic-dml-execution`, `index-engine`, `query-execution`, and `database-api-contract` capabilities all consume when `tinydb.executor` routes INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` / `BEGIN` / `COMMIT` / `ROLLBACK` / in-transaction `SELECT` through the transaction manager and its WAL.

## ADDED Requirements

### Requirement: Internal transaction boundary

`tinydb.transaction` SHALL be an internal module boundary. Its `TransactionState` enum, `Transaction` value object, `TransactionManager` class, `WALFrame` value object, `RecordEncoder` / `RecordDecoder` helpers, internal exception types (`TransactionStateError`, `TransactionConflictError`), and any helper used to encode, decode, serialize, or frame WAL records MUST NOT be part of the `tinydb` package-root public exports and MUST NOT be re-exported by `Database`, `tinydb.__init__`, or any other public surface introduced by this change.

#### Scenario: Public package surface excludes transaction symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no `TransactionState`, `Transaction`, `TransactionManager`, `WALFrame`, `RecordEncoder`, `RecordDecoder`, `TransactionStateError`, or `TransactionConflictError` is declared as a public export

#### Scenario: Transaction types are reachable only via the internal module
- **WHEN** a test imports the transaction types from `tinydb.transaction`
- **THEN** the import succeeds
- **THEN** the same names are not reachable from `tinydb` directly

### Requirement: Transaction dependency isolation

`tinydb.transaction` MUST NOT perform a module-level `import` of `tinydb.parser`, `tinydb.catalog`, `tinydb.storage`, `tinydb.executor`, `tinydb.index`, `tinydb.cli`, `tinydb.database`, or the `tinydb` package root. The module MAY import `__future__`, `dataclasses`, `enum`, `struct`, `typing`, `zlib`, and other parts of the Python standard library. All interaction with the on-disk WAL file MUST happen through the `wal_append` / `wal_truncate` / `wal_iter_from` primitives exposed by `tinydb.storage`; the transaction module MUST NOT open, read, or write the WAL file directly. The module MUST NOT parse SQL and MUST NOT instantiate or interpret parser AST nodes.

#### Scenario: Module imports are inspected
- **WHEN** a boundary test enumerates the modules imported by `tinydb.transaction`
- **THEN** every imported name belongs to `__future__`, `dataclasses`, `enum`, `struct`, `typing`, `zlib`, or the Python standard library
- **THEN** no imported name belongs to `parser`, `catalog`, `storage`, `executor`, `index`, `cli`, `database`, or the package root

#### Scenario: Transaction operations never invoke SQL parsing
- **WHEN** `TransactionManager.begin`, `commit`, `rollback`, or `recover` runs
- **THEN** no SQL text is tokenized or parsed
- **THEN** no parser AST node type is imported in the call path

### Requirement: Transaction state machine

`TransactionState` SHALL be a public-to-the-module enumeration with four values: `Idle`, `Active`, `Committed`, `Aborted`. The state transitions MUST follow: `Idle → Active` (via `begin`); `Active → Committed` (via `commit`); `Active → Aborted` (via `rollback`); `Committed → Active` and `Aborted → Active` (via a subsequent `begin`); `Committed → Idle` and `Aborted → Idle` are NOT explicit transitions — the manager returns to `Idle` only after a new `begin` re-enters the `Active` state, and a fresh `begin` from `Committed` or `Aborted` is permitted without first calling any other method.

#### Scenario: Begin from Idle
- **WHEN** the `TransactionManager` is in `Idle` and a caller invokes `begin()`
- **THEN** the state transitions to `Active` and `begin()` returns a new `Transaction` whose `state` is `Active`

#### Scenario: Begin from Committed
- **WHEN** the `TransactionManager` is in `Committed` (a previous transaction has been committed) and a caller invokes `begin()`
- **THEN** the state transitions to `Active` and `begin()` returns a new `Transaction` whose `state` is `Active`

#### Scenario: Begin from Aborted
- **WHEN** the `TransactionManager` is in `Aborted` (a previous transaction has been rolled back) and a caller invokes `begin()`
- **THEN** the state transitions to `Active` and `begin()` returns a new `Transaction` whose `state` is `Active`

#### Scenario: Commit moves Active to Committed
- **WHEN** the `TransactionManager` is in `Active` with a current `Transaction` and a caller invokes `commit(tx)`
- **THEN** the state transitions to `Committed` after the on-disk WAL append, fsync, and `.db` flush complete successfully

#### Scenario: Rollback moves Active to Aborted
- **WHEN** the `TransactionManager` is in `Active` with a current `Transaction` and a caller invokes `rollback(tx)`
- **THEN** the state transitions to `Aborted` after the WAL `AbortRecord` is appended, fsync'd, and the WAL is truncated to `tx.start_lsn`

### Requirement: Transaction value object

`Transaction` SHALL be a frozen dataclass with the fields `tx_id: int`, `state: TransactionState`, `start_lsn: int`, `write_set: Tuple[bytes, ...]`, `read_snapshot: Optional[Any]`, `page_dirtied: FrozenSet[int]`, and `is_explicit: bool`. The `tx_id` MUST be a positive 64-bit integer that is unique within the lifetime of the `Database` instance. The `start_lsn` MUST be the LSN returned by the storage `wal_append` call that wrote the `BeginRecord` for this transaction. The `write_set` MUST be the ordered tuple of record bytes (`BeginRecord` excluded) that were appended to the WAL during this transaction. The `page_dirtied` MUST be the set of page identifiers the transaction has marked dirty via `storage.mark_dirty`. The `is_explicit` MUST be `True` when the transaction was opened by `TransactionManager.begin` (the explicit `BEGIN` statement handler) and `False` when the transaction was opened by `TransactionManager.current_or_begin(is_explicit=False)` (the autocommit entry point used by `tinydb.executor`); when `current_or_begin` returns an existing active transaction, that transaction's `is_explicit` value is preserved unchanged.

#### Scenario: Transaction fields are populated by begin
- **WHEN** `TransactionManager.begin()` returns a new `Transaction`
- **THEN** `tx_id` is a positive integer not equal to any previously returned `tx_id`
- **THEN** `state` equals `Active`
- **THEN** `start_lsn` equals the LSN returned by the `wal_append` call that wrote the `BeginRecord`
- **THEN** `write_set` is empty
- **THEN** `page_dirtied` is empty
- **THEN** `is_explicit` equals `True`

#### Scenario: Autocommit transaction has is_explicit = False
- **WHEN** `TransactionManager.current_or_begin(is_explicit=False)` is invoked while the manager state is `Idle`, `Committed`, or `Aborted`
- **THEN** a new `Transaction` is returned and the transaction's `is_explicit` equals `False`

#### Scenario: Reused transaction preserves is_explicit
- **WHEN** the manager state is `Active` with an existing explicit transaction (`is_explicit == True`) and a caller invokes `current_or_begin(is_explicit=False)`
- **THEN** the returned `Transaction` is the existing active transaction and its `is_explicit` equals `True` (the caller's `is_explicit` argument does not mutate the existing transaction)

#### Scenario: Transaction is immutable
- **WHEN** a caller attempts to assign to any field of a `Transaction` instance
- **THEN** the assignment is rejected (the frozen dataclass contract raises `dataclasses.FrozenInstanceError` or equivalent)

### Requirement: WAL frame format

The WAL file at `<db_path>.wal` SHALL consist of a sequence of fixed-size 4096-byte frames. Every frame MUST begin with a 64-byte frame header followed by the frame body and zero-padding to the 4096-byte boundary. The frame header SHALL be encoded as: `magic: bytes[16] = b"WP06\x00\x01\x00\x00"`; `page_size: uint32 little-endian = 4096`; `lsn: uint64 little-endian`; `tx_id: uint64 little-endian`; `prev_lsn: uint64 little-endian`; `body_length: uint16 little-endian`; `body_crc32: uint32 little-endian`; `_pad: bytes[20] = b"\x00" * 20`. The body MUST be `body_length` bytes long and MUST NOT exceed `4096 - 64 = 4032` bytes. The CRC SHALL be the CRC-32 of the body bytes (`zlib.crc32(body) & 0xffffffff`). The frame MUST be padded with `\x00` bytes from the end of the body to the 4096-byte boundary. The frame header magic MUST NOT be reused by any other file in `tinydb`.

#### Scenario: Frame header is well-formed
- **WHEN** a test reads the first 16 bytes of `<db_path>.wal` after a `wal_append` call
- **THEN** the bytes equal `b"WP06\x00\x01\x00\x00"`

#### Scenario: Frame is exactly 4096 bytes
- **WHEN** a test measures the file offset after reading one frame
- **THEN** the offset is exactly 4096 bytes greater than the offset before the read

#### Scenario: Body length does not exceed 4032 bytes
- **WHEN** `wal_append(record_bytes)` is called with `len(record_bytes) > 4032`
- **THEN** the transaction manager rejects the append and the WAL file remains unchanged

#### Scenario: CRC32 is computed over the body
- **WHEN** a test decodes a frame whose body was constructed as `body = b"..."`
- **THEN** the decoded `body_crc32` field equals `zlib.crc32(body) & 0xffffffff`

#### Scenario: Frame padding is zero
- **WHEN** a test reads bytes from `body_length` to 4096 within a frame whose body is shorter than 4032 bytes
- **THEN** every byte in the padding region is `\x00`

### Requirement: WAL record types

The transaction module SHALL support eight record types: `BeginRecord(tx_id, start_lsn)`, `InsertRecord(tx_id, table_name, rowid, row_bytes)`, `UpdateRecord(tx_id, table_name, rowid, old_row_bytes, new_row_bytes)`, `DeleteRecord(tx_id, table_name, rowid, deleted_row_bytes)`, `CreateIndexRecord(tx_id, index_name, table_name, column_name, column_type_token, root_index_metadata_page_id)`, `DropIndexRecord(tx_id, index_name, root_index_metadata_page_id)`, `CommitRecord(tx_id, commit_lsn)`, and `AbortRecord(tx_id, abort_lsn)`. Each record type SHALL be encoded as a sequence of little-endian fields prefixed by a one-byte record-kind tag; the encoded form MUST round-trip through `RecordEncoder.encode` and `RecordDecoder.decode`. `BeginRecord`, `CommitRecord`, and `AbortRecord` MUST be the only records permitted at the boundaries of a transaction; `InsertRecord`, `UpdateRecord`, `DeleteRecord`, `CreateIndexRecord`, and `DropIndexRecord` MUST appear only between a `BeginRecord` and the matching `CommitRecord` or `AbortRecord`.

#### Scenario: BeginRecord round-trips
- **WHEN** a test encodes `BeginRecord(tx_id=42, start_lsn=128)` and decodes the result
- **THEN** the decoded record equals the original with `kind == "BeginRecord"`

#### Scenario: InsertRecord round-trips
- **WHEN** a test encodes `InsertRecord(tx_id=42, table_name="t", rowid=7, row_bytes=b"\x01\x02\x03")` and decodes the result
- **THEN** the decoded record equals the original with `kind == "InsertRecord"`

#### Scenario: UpdateRecord round-trips
- **WHEN** a test encodes `UpdateRecord(tx_id=42, table_name="t", rowid=7, old_row_bytes=b"\x01", new_row_bytes=b"\x02")` and decodes the result
- **THEN** the decoded record equals the original with `kind == "UpdateRecord"`

#### Scenario: DeleteRecord round-trips
- **WHEN** a test encodes `DeleteRecord(tx_id=42, table_name="t", rowid=7, deleted_row_bytes=b"\x01\x02")` and decodes the result
- **THEN** the decoded record equals the original with `kind == "DeleteRecord"`

#### Scenario: CreateIndexRecord round-trips
- **WHEN** a test encodes `CreateIndexRecord(tx_id=42, index_name="i", table_name="t", column_name="c", column_type_token=0, root_index_metadata_page_id=99)` and decodes the result
- **THEN** the decoded record equals the original with `kind == "CreateIndexRecord"`

#### Scenario: DropIndexRecord round-trips
- **WHEN** a test encodes `DropIndexRecord(tx_id=42, index_name="i", root_index_metadata_page_id=99)` and decodes the result
- **THEN** the decoded record equals the original with `kind == "DropIndexRecord"`

#### Scenario: CommitRecord round-trips
- **WHEN** a test encodes `CommitRecord(tx_id=42, commit_lsn=512)` and decodes the result
- **THEN** the decoded record equals the original with `kind == "CommitRecord"`

#### Scenario: AbortRecord round-trips
- **WHEN** a test encodes `AbortRecord(tx_id=42, abort_lsn=512)` and decodes the result
- **THEN** the decoded record equals the original with `kind == "AbortRecord"`

#### Scenario: Unknown record kind is rejected
- **WHEN** `RecordDecoder.decode` receives a record whose one-byte kind tag is not one of the eight known kinds
- **THEN** decoding raises `WALCorruptError`

### Requirement: WAL append persistence primitive

`storage.wal_append(record_bytes) -> int` SHALL append `record_bytes` to `<db_path>.wal` as a single 4096-byte frame with the frame header constructed by the storage layer, `fsync` the file, and return the LSN of the appended frame. The LSN MUST be a non-negative integer that increases by exactly one for each appended frame. The first LSN returned for an empty WAL MUST be `0`. After `wal_append` returns, the WAL file MUST contain the new frame and the data MUST survive process crash (assuming the OS `fsync` succeeded).

#### Scenario: First append returns LSN 0
- **WHEN** a caller invokes `wal_append(b"...")` against an empty `<db_path>.wal`
- **THEN** the returned LSN is `0`

#### Scenario: Subsequent appends return increasing LSNs
- **WHEN** a caller invokes `wal_append` three times in sequence
- **THEN** the returned LSNs are `0`, `1`, `2` in order

#### Scenario: Appended frame is durable
- **WHEN** `wal_append` returns successfully
- **THEN** the frame bytes are visible in `<db_path>.wal` from a subsequent `wal_iter_from(0)` call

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

`storage.wal_iter_from(lsn) -> Iterator[bytes]` SHALL yield the body bytes of every frame in `<db_path>.wal` from LSN `lsn` to the end of the file, in LSN order. Each yielded value MUST be the decoded body of one frame, in the same order as the corresponding `wal_append` calls. The iterator MUST stop at end-of-file. The iterator MUST raise `WALCorruptError` if any frame's CRC32 does not match its body, if the frame header's magic bytes are not `b"WP06\x00\x01\x00\x00"`, or if the file length is not a multiple of 4096 (a truncated frame is treated as end-of-file and does not raise).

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

### Requirement: Begin transaction

`TransactionManager.begin() -> Transaction` SHALL, when the manager state is `Idle`, `Committed`, or `Aborted`, allocate a fresh `tx_id`, append a `BeginRecord(tx_id, start_lsn=wal_append(encoded_begin_record))` to the WAL, return a new `Transaction(tx_id, state=Active, start_lsn, write_set=(), read_snapshot=None, page_dirtied=frozenset(), is_explicit=True)`, and transition the manager state to `Active`. If the manager state is already `Active`, `begin` MUST raise `TransactionStateError`. If the `wal_append` call fails, `begin` MUST raise `TransactionConflictError` and leave the manager state unchanged.

#### Scenario: Begin from Idle transitions to Active
- **WHEN** the manager is in `Idle` and a caller invokes `begin()`
- **THEN** the manager state becomes `Active` and `begin` returns a new `Transaction` whose `tx_id` is a fresh positive integer

#### Scenario: Begin appends a BeginRecord
- **WHEN** `begin` returns successfully
- **THEN** `wal_iter_from(0)` after the call yields a `BeginRecord` with `tx_id` equal to the new `Transaction.tx_id`

#### Scenario: Begin from Active raises TransactionStateError
- **WHEN** the manager is in `Active` and a caller invokes `begin()`
- **THEN** `begin` raises `TransactionStateError` and no new `Transaction` is created

#### Scenario: Begin with WAL append failure raises TransactionConflictError
- **WHEN** `wal_append` raises an OS error during `begin`
- **THEN** `begin` raises `TransactionConflictError` and the manager state remains `Idle` (or whatever it was before `begin` was called)

### Requirement: Current transaction or begin

`TransactionManager.current_or_begin(is_explicit: bool = False) -> Transaction` SHALL return the current `Transaction` unchanged when the manager state is `Active` (the caller's `is_explicit` argument does not mutate the existing transaction); when the manager state is `Idle`, `Committed`, or `Aborted`, the method SHALL call `begin` internally and return a fresh `Transaction` whose `is_explicit` equals the caller's argument. The default `is_explicit=False` is the autocommit entry point used by `tinydb.executor` for non-`BEGIN` statements; passing `is_explicit=True` is equivalent to calling `begin` directly.

#### Scenario: current_or_begin returns the current transaction when Active
- **WHEN** the manager state is `Active` and a caller invokes `current_or_begin()`
- **THEN** the returned `Transaction` is the existing current transaction (no new `BeginRecord` is appended and no state transition occurs)

#### Scenario: current_or_begin from Idle starts an autocommit transaction
- **WHEN** the manager state is `Idle` and a caller invokes `current_or_begin(is_explicit=False)`
- **THEN** the manager state becomes `Active` and the returned `Transaction` has `is_explicit == False` and `start_lsn` equal to the LSN of the appended `BeginRecord`

#### Scenario: current_or_begin from Committed or Aborted starts a fresh transaction
- **WHEN** the manager state is `Committed` or `Aborted` and a caller invokes `current_or_begin(is_explicit=False)`
- **THEN** the manager state becomes `Active` and the returned `Transaction` has `is_explicit == False`

### Requirement: Commit transaction

`TransactionManager.commit(tx) -> None` SHALL, when the manager state is `Active` and `tx` is the current transaction, flush the in-memory dirty page buffer to the `.db` file via `storage.flush()`, append a `CommitRecord(tx_id, commit_lsn=wal_append(encoded_commit_record))`, `fsync` the WAL, truncate the WAL to `tx.start_lsn`, and transition the manager state to `Committed`. If the manager state is not `Active` or `tx` is not the current transaction, `commit` MUST raise `TransactionStateError`. If the `.db` flush or `wal_append` fails, `commit` MUST raise `TransactionConflictError` and the manager state MUST remain `Active` so the caller can retry or `rollback`.

#### Scenario: Commit from Active transitions to Committed
- **WHEN** the manager is in `Active` and `tx` is the current transaction and a caller invokes `commit(tx)`
- **THEN** the manager state becomes `Committed` after the on-disk steps complete

#### Scenario: Commit flushes dirty pages
- **WHEN** `commit(tx)` runs after the transaction has called `storage.mark_dirty` for several pages
- **THEN** `storage.flush()` is invoked and the latest bytes of those pages are written to the `.db` file

#### Scenario: Commit appends a CommitRecord
- **WHEN** `commit(tx)` runs
- **THEN** `wal_iter_from(tx.start_lsn)` yields a `CommitRecord` with `tx_id` equal to `tx.tx_id`

#### Scenario: Commit truncates the WAL
- **WHEN** `commit(tx)` runs successfully
- **THEN** the WAL file length is `tx.start_lsn * 4096` bytes

#### Scenario: Commit from non-Active raises TransactionStateError
- **WHEN** the manager is in `Idle` and a caller invokes `commit(tx)` on any transaction
- **THEN** `commit` raises `TransactionStateError` and no state change occurs

#### Scenario: Commit with WAL append failure raises TransactionConflictError
- **WHEN** `wal_append` raises an OS error during `commit`
- **THEN** `commit` raises `TransactionConflictError` and the manager state remains `Active`

### Requirement: Rollback transaction

`TransactionManager.rollback(tx) -> None` SHALL, when the manager state is `Active` and `tx` is the current transaction, reverse-apply the records in `tx.write_set` in reverse order to the in-memory catalog, storage, and index state; clear the in-memory dirty page buffer entries whose `page_id` is in `tx.page_dirtied`; append an `AbortRecord(tx_id, abort_lsn=wal_append(encoded_abort_record))`; `fsync` the WAL; truncate the WAL to `tx.start_lsn`; and transition the manager state to `Aborted`. If the manager state is not `Active` or `tx` is not the current transaction, `rollback` MUST raise `TransactionStateError`. A subsequent `begin()` after `rollback` MUST succeed and return a fresh `Transaction`.

#### Scenario: Rollback from Active transitions to Aborted
- **WHEN** the manager is in `Active` and `tx` is the current transaction and a caller invokes `rollback(tx)`
- **THEN** the manager state becomes `Aborted` after the on-disk steps complete

#### Scenario: Rollback reverse-applies the write set
- **WHEN** `tx.write_set` contains an `InsertRecord` followed by an `UpdateRecord` and a caller invokes `rollback(tx)`
- **THEN** the `UpdateRecord` is reversed first (the row's bytes revert to the pre-update value) and the `InsertRecord` is reversed second (the row is removed)

#### Scenario: Rollback clears dirty pages
- **WHEN** `rollback(tx)` runs after the transaction has called `storage.mark_dirty` for pages in `tx.page_dirtied`
- **THEN** the dirty page buffer entries for those `page_id`s are removed and subsequent `storage.read_through_pending` calls for those page identifiers fall through to the on-disk page cache

#### Scenario: Rollback appends an AbortRecord
- **WHEN** `rollback(tx)` runs
- **THEN** `wal_iter_from(tx.start_lsn)` (or a subsequent call to `wal_iter_from(0)` after truncation) does not contain any record with `tx_id == tx.tx_id`

#### Scenario: Rollback truncates the WAL
- **WHEN** `rollback(tx)` runs successfully
- **THEN** the WAL file length is `tx.start_lsn * 4096` bytes

#### Scenario: Rollback from non-Active raises TransactionStateError
- **WHEN** the manager is in `Idle` and a caller invokes `rollback(tx)` on any transaction
- **THEN** `rollback` raises `TransactionStateError` and no state change occurs

#### Scenario: Begin after rollback succeeds
- **WHEN** the manager is in `Aborted` and a caller invokes `begin()`
- **THEN** `begin` returns a new `Transaction` and the manager state becomes `Active`

### Requirement: Recovery on Database.open

`TransactionManager.recover() -> None` SHALL, when invoked at `Database.open` time, perform the following sequence: if `<db_path>.wal` does not exist, return immediately without modifying any state. Otherwise, iterate frames in the WAL from LSN `0` via `wal_iter_from(0)`, group records by `tx_id`, and for each `tx_id` group: if a `CommitRecord` is present, replay the group's `*Record`s in order against the in-memory catalog, storage, and index state (the redo path), then call `storage.flush()` to persist the replayed changes to the `.db` file, and `wal_truncate(commit_record.commit_lsn + 1)`; if a `AbortRecord` is present (and no `CommitRecord`), `wal_truncate(abort_record.abort_lsn + 1)` to discard the rolled-back group's WAL entries; if neither `CommitRecord` nor `AbortRecord` is present (the transaction was interrupted by a crash), reverse-apply the group's `*Record`s in reverse order to the in-memory state (the undo path) and clear the dirty page buffer. After all groups are processed, `wal_truncate(0)` to leave the WAL empty.

#### Scenario: Recover with no WAL is a no-op
- **WHEN** `<db_path>.wal` does not exist and a caller invokes `recover()`
- **THEN** `recover` returns without modifying any state and no file is created

#### Scenario: Recover redoes a committed transaction
- **WHEN** the WAL contains a `BeginRecord` followed by an `InsertRecord` and a `CommitRecord`, and `recover()` runs
- **THEN** the `InsertRecord` is replayed (the row is added to the in-memory storage state), `storage.flush()` is called, the WAL is truncated past the `CommitRecord`, and the on-disk `.db` file reflects the inserted row after `recover` returns

#### Scenario: Recover undoes an interrupted transaction
- **WHEN** the WAL contains a `BeginRecord` followed by an `InsertRecord` and an `UpdateRecord` and no `CommitRecord` or `AbortRecord`, and `recover()` runs
- **THEN** the `UpdateRecord` is reversed first and the `InsertRecord` is reversed second, the dirty page buffer is cleared, and the on-disk `.db` file is unchanged (or reflects the state from before the `BeginRecord`)

#### Scenario: Recover truncates an aborted transaction's WAL
- **WHEN** the WAL contains a `BeginRecord` followed by an `InsertRecord` and an `AbortRecord`, and `recover()` runs
- **THEN** the WAL is truncated past the `AbortRecord` and the in-memory state is not modified (because the original `rollback` already cleared it)

#### Scenario: Recover empties the WAL
- **WHEN** `recover()` returns successfully
- **THEN** the WAL file length is `0` bytes

#### Scenario: Recover with CRC error raises WALCorruptError
- **WHEN** a frame in the WAL has a CRC mismatch and `recover()` runs
- **THEN** `recover` raises `WALCorruptError` and `Database.open` translates it to a public `StorageError`

### Requirement: Internal transaction exceptions

`tinydb.transaction` SHALL define two internal exceptions: `TransactionStateError` and `TransactionConflictError`. Both MUST inherit from `Exception` and MUST NOT inherit from the public `TinyDBError` tree. Both MUST be reachable only through `tinydb.transaction` and MUST NOT be added to the `tinydb` package-root public exports. `TransactionStateError` is raised on `begin` / `commit` / `rollback` calls that are inconsistent with the manager state. `TransactionConflictError` is raised when an underlying I/O operation (WAL `wal_append`, `.db` flush) fails during `begin` / `commit` / `rollback` / `recover`. The storage module defines its own `WALCorruptError` (in `tinydb.storage`) and propagates it to the transaction module via the same `_map_internal_errors` channel used for `CorruptDatabaseError`; `WALCorruptError` is raised when a frame CRC mismatch, bad magic, or other WAL structural error is detected during `wal_iter_from`.

#### Scenario: Internal exceptions are not public exports
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** `TransactionStateError`, `TransactionConflictError`, and `WALCorruptError` are not declared as public exports

#### Scenario: Internal exceptions are reachable via the transaction module
- **WHEN** a test imports the two transaction exceptions from `tinydb.transaction`
- **THEN** the imports succeed
- **THEN** the same names are not reachable from the `tinydb` package root directly

#### Scenario: Internal exceptions do not inherit TinyDBError
- **WHEN** `TransactionStateError` or `TransactionConflictError` is instantiated
- **THEN** the resulting object is not an instance of any public `TinyDBError` subclass

#### Scenario: Internal exceptions are translated to public categories
- **WHEN** a `begin` / `commit` / `rollback` call raises `TransactionStateError` or `TransactionConflictError` and the error reaches `Database.execute`
- **THEN** `Database.execute` raises `StateError` with `__cause__` set to the originating `TransactionStateError` or `TransactionConflictError`

#### Scenario: WALCorruptError is translated to StorageError
- **WHEN** `recover` raises `WALCorruptError` and the error reaches `Database.open`
- **THEN** `Database.open` raises the public `StorageError` with `__cause__` set to the originating `WALCorruptError`

### Requirement: Transaction engine test coverage

The change SHALL provide automated transaction engine tests that directly exercise: the `TransactionState` state machine transitions for all four entry points (`Idle` / `Committed` / `Aborted` → `Active` and `Active` → `Committed` / `Aborted`); the `Transaction` frozen-dataclass contract; the WAL frame format (magic, page_size, lsn, tx_id, prev_lsn, body_length, body_crc32, padding); the eight record-type round-trips through `RecordEncoder` / `RecordDecoder`; the `wal_append` / `wal_truncate` / `wal_iter_from` persistence primitives (LSN monotonicity, truncation, CRC / magic errors, truncated-file tolerance); the `TransactionManager.begin` / `commit` / `rollback` happy paths and the `TransactionStateError` / `TransactionConflictError` failure paths; the `recover()` no-WAL / redo / undo / abort-truncate paths; the boundary isolation of `tinydb.transaction` (no parser, no catalog, no storage, no executor, no index, no CLI, no Database, no package root). Each test SHALL provide direct evidence for at least one scenario's `THEN` clause in this specification.

#### Scenario: Transaction test suite is enumerated
- **WHEN** the automated transaction engine tests for this change are collected
- **THEN** the suite includes success and failure tests for every state transition, every WAL record round-trip, every WAL persistence primitive, every `TransactionManager` entry point, every `recover` path, the boundary isolation, and the internal exception model

#### Scenario: Transaction tests run without executor or parser
- **WHEN** the transaction engine test suite runs without a configured parser, executor, catalog, index, CLI, or `Database`
- **THEN** the suite passes without invoking any of those subsystems
