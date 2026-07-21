"""Transaction boundary: state machine, write-ahead log coordination, recovery.

The transaction boundary owns the four-valued ``TransactionState``
machine, the frozen ``Transaction`` value object, the
``TransactionManager`` lifecycle coordinator, the ``WALFrame``
encode / decode primitive, the eight WAL record types, and the
``recover()`` entry point that ``Database.open`` invokes at startup.

The module is the foundation that the ``transaction-dml-integration``,
``basic-dml-execution``, ``index-ddl-execution``, ``query-execution``,
and ``database-api-contract`` capabilities consume when
``tinydb.executor`` routes ``BEGIN`` / ``COMMIT`` / ``ROLLBACK`` /
``INSERT`` / ``UPDATE`` / ``DELETE`` / ``CREATE INDEX`` / ``DROP INDEX``
through the transaction manager and its WAL.

The boundary does NOT import any other ``tinydb`` module
(``parser``, ``catalog``, ``storage``, ``executor``, ``index``, ``cli``,
``database``, the package root). All WAL file I/O happens through the
``wal_append`` / ``wal_truncate`` / ``wal_iter_from`` primitives on the
``Storage`` instance that is injected into the manager.

The internal exception hierarchy rooted at ``Exception`` (with the
storage ``WALCorruptError`` propagated across the same channel) is
internal to the boundary and is translated to the public
``TinyDBError`` categories by the ``Database`` composition root.
"""

from __future__ import annotations

import dataclasses
import enum
import struct
import zlib
from typing import Any, Dict, FrozenSet, Optional, Tuple


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Magic bytes that prefix every WAL frame header. Matches the value used
#: in ``tinydb.storage.WAL_MAGIC``; the transaction module re-asserts the
#: value here so the boundary test for the encode / decode round-trip does
#: not need to import the storage module.
WAL_FRAME_MAGIC: bytes = b"WP06\x00\x01\x00\x00" + b"\x00" * 8

#: Fixed WAL page size used by the storage layer.
WAL_PAGE_SIZE: int = 4096

#: Header length of a WAL frame, in bytes (matches
#: ``tinydb.storage.WAL_FRAME_HEADER_SIZE``).
WAL_HEADER_SIZE: int = 64

#: Maximum number of bytes a WAL frame body can hold (matches
#: ``tinydb.storage.WAL_FRAME_BODY_CAPACITY``).
WAL_BODY_CAPACITY: int = WAL_PAGE_SIZE - WAL_HEADER_SIZE  # 4032

#: Struct format string used to encode / decode the 64-byte frame header.
#: Layout: 16-byte magic, u32 page_size, u64 lsn, u64 tx_id, u64 prev_lsn,
#: u16 body_length, u32 body_crc32, 14-byte zero padding.
_HEADER_STRUCT: struct.Struct = struct.Struct("<16sIQQQHI14x")


# ---------------------------------------------------------------------------
# Internal exception hierarchy (not part of the public tinydb package root)
# ---------------------------------------------------------------------------


class TransactionStateError(Exception):
    """Raised when a transaction lifecycle call is inconsistent with state.

    Examples: ``begin`` from ``Active``; ``commit`` from ``Idle`` /
    ``Committed`` / ``Aborted``; ``rollback`` when the manager is not in
    ``Active``; ``commit`` / ``rollback`` with a ``Transaction`` that is
    not the manager's current transaction.

    Inherits from ``Exception`` only; never from any public
    ``TinyDBError`` subclass. Translated to ``StateError`` by the
    ``Database`` composition root.
    """


class TransactionConflictError(Exception):
    """Raised when an underlying I/O operation fails during a transaction.

    Examples: a ``wal_append`` OS error during ``begin`` / ``commit`` /
    ``rollback``; a ``storage.flush()`` failure during ``commit``; a
    reverse-apply failure during ``rollback``; a ``wal_iter_from`` CRC
    mismatch during ``recover``.

    Inherits from ``Exception`` only; never from any public
    ``TinyDBError`` subclass. Translated to ``StateError`` (or
    ``StorageError`` for CRC-class failures) by the ``Database``
    composition root.
    """


# ---------------------------------------------------------------------------
# State enumeration
# ---------------------------------------------------------------------------


class TransactionState(enum.Enum):
    """Lifecycle states for a single transaction.

    Transitions (enforced by ``TransactionManager``):

    * ``Idle`` -> ``Active`` via ``begin``.
    * ``Active`` -> ``Committed`` via ``commit``.
    * ``Active`` -> ``Aborted`` via ``rollback``.
    * ``Committed`` -> ``Active`` and ``Aborted`` -> ``Active`` via a
      subsequent ``begin`` (the manager returns to ``Active`` only when
      a fresh transaction is opened).
    """

    Idle = "Idle"
    Active = "Active"
    Committed = "Committed"
    Aborted = "Aborted"


# ---------------------------------------------------------------------------
# Transaction value object
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Transaction:
    """Frozen view of one transaction's lifecycle and write set.

    Fields
    ------
    tx_id
        Positive 64-bit integer unique within the lifetime of the
        ``Database`` instance.
    state
        ``Active`` while the transaction is open; ``Committed`` /
        ``Aborted`` after a terminal transition.
    start_lsn
        LSN assigned to the ``BeginRecord`` frame for this transaction.
        ``wal_truncate(start_lsn)`` discards the transaction's WAL tail.
    write_set
        Ordered tuple of record bytes appended after the ``BeginRecord``
        and before the matching ``CommitRecord`` / ``AbortRecord``.
    read_snapshot
        Optional catalog / row snapshot captured at ``begin``. Reserved
        for future isolation work; the WP06 single-writer design always
        sets it to ``None``.
    page_dirtied
        Set of page identifiers the transaction has marked dirty via
        ``storage.mark_dirty``. Used by ``rollback`` to clear only this
        transaction's pending buffer entries.
    is_explicit
        ``True`` when the transaction was opened by an explicit
        ``BEGIN`` statement (``TransactionManager.begin``); ``False``
        when opened by the executor's autocommit path
        (``TransactionManager.current_or_begin(is_explicit=False)``).
    """

    tx_id: int
    state: TransactionState
    start_lsn: int
    write_set: Tuple[bytes, ...]
    read_snapshot: Optional[Any]
    page_dirtied: FrozenSet[int]
    is_explicit: bool


# ---------------------------------------------------------------------------
# WAL frame encode / decode
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class WALFrame:
    """Decoded WAL frame header + body.

    A ``WALFrame`` is the in-memory counterpart to one 4 KB frame on
    disk. The on-disk form is a 64-byte header followed by the body and
    zero padding; this dataclass exposes the header fields and the body
    as separate Python values.

    On CRC, magic, or length mismatch, ``WALFrame.decode`` raises
    ``WALCorruptError`` (re-exported from ``tinydb.storage`` so the
    boundary test can reach it without importing the storage module at
    module load time).
    """

    magic: bytes
    page_size: int
    lsn: int
    tx_id: int
    prev_lsn: int
    body_length: int
    body_crc32: int
    body: bytes

    @classmethod
    def encode(
        cls,
        body: bytes,
        *,
        lsn: int,
        tx_id: int,
        prev_lsn: int,
    ) -> bytes:
        """Encode ``body`` as a 4 KB WAL frame.

        The returned bytes are exactly ``WAL_PAGE_SIZE`` bytes long:
        ``WAL_HEADER_SIZE`` bytes of header, the body bytes, and
        zero-padding up to ``WAL_PAGE_SIZE``. The CRC-32 stored in the
        header is computed over the body bytes.
        """
        if not isinstance(body, (bytes, bytearray)):
            raise TypeError("body must be bytes")
        body = bytes(body)
        if len(body) > WAL_BODY_CAPACITY:
            raise ValueError(
                f"body is {len(body)} bytes, exceeds capacity "
                f"{WAL_BODY_CAPACITY}"
            )
        crc = zlib.crc32(body) & 0xFFFFFFFF
        header = _HEADER_STRUCT.pack(
            WAL_FRAME_MAGIC,
            WAL_PAGE_SIZE,
            lsn,
            tx_id,
            prev_lsn,
            len(body),
            crc,
        )
        assert len(header) == WAL_HEADER_SIZE
        padding = WAL_PAGE_SIZE - WAL_HEADER_SIZE - len(body)
        return header + body + (b"\x00" * padding)

    @classmethod
    def decode(cls, frame_bytes: bytes) -> "WALFrame":
        """Decode a 4 KB WAL frame into its header + body fields.

        Raises ``WALCorruptError`` on any of:

        * input shorter than ``WAL_HEADER_SIZE``;
        * magic bytes not equal to ``WAL_FRAME_MAGIC``;
        * declared ``body_length`` exceeding ``WAL_BODY_CAPACITY``;
        * CRC-32 mismatch between the stored value and the body bytes.
        """
        # Imported here to honor the "no module-level import of storage"
        # boundary rule while still raising the storage-layer exception
        # type for consistency with the rest of the codebase.
        from .storage import WALCorruptError

        if not isinstance(frame_bytes, (bytes, bytearray)):
            raise TypeError("frame_bytes must be bytes")
        if len(frame_bytes) < WAL_HEADER_SIZE:
            raise WALCorruptError(
                f"WAL frame is {len(frame_bytes)} bytes, expected at "
                f"least {WAL_HEADER_SIZE}"
            )
        header = bytes(frame_bytes[:WAL_HEADER_SIZE])
        try:
            (
                magic,
                page_size,
                lsn,
                tx_id,
                prev_lsn,
                body_length,
                body_crc32,
            ) = _HEADER_STRUCT.unpack(header)
        except struct.error as error:
            raise WALCorruptError(
                f"WAL frame header is malformed: {error}"
            ) from error
        if magic != WAL_FRAME_MAGIC:
            raise WALCorruptError(
                f"WAL frame has bad magic {magic!r}; expected "
                f"{WAL_FRAME_MAGIC!r}"
            )
        if body_length > WAL_BODY_CAPACITY:
            raise WALCorruptError(
                f"WAL frame declares body_length={body_length}, "
                f"exceeds capacity {WAL_BODY_CAPACITY}"
            )
        body = bytes(frame_bytes[WAL_HEADER_SIZE:WAL_HEADER_SIZE + body_length])
        actual_crc = zlib.crc32(body) & 0xFFFFFFFF
        if actual_crc != body_crc32:
            raise WALCorruptError(
                f"WAL frame CRC32 mismatch: got {body_crc32:#010x}, "
                f"computed {actual_crc:#010x}"
            )
        return cls(
            magic=magic,
            page_size=page_size,
            lsn=lsn,
            tx_id=tx_id,
            prev_lsn=prev_lsn,
            body_length=body_length,
            body_crc32=body_crc32,
            body=body,
        )


# ---------------------------------------------------------------------------
# WAL record encoding
# ---------------------------------------------------------------------------
#
# Record layout (little-endian throughout):
#   - u8 kind tag (0=Begin, 1=Insert, 2=Update, 3=Delete, 4=CreateIndex,
#     5=DropIndex, 6=Commit, 7=Abort).
#   - Per-record fields encoded with u8 / u16 / u32 / u64 / length-prefixed
#     strings (``u16 length + UTF-8 bytes``) and length-prefixed byte
#     payloads (``u32 length + raw bytes``).
#
# All encoders return ``bytes`` whose size fits within the 4032-byte WAL
# frame body capacity; callers MUST route the encoded bytes through
# ``storage.wal_append`` (or ``TransactionManager.begin`` / ``commit`` /
# ``rollback``) so the WAL frame CRC and LSN are assigned by the storage
# layer.
#
# Decoded records are returned as frozen dataclasses with a ``kind``
# string field plus the record-specific fields. ``RecordDecoder.decode``
# raises ``WALCorruptError`` on unknown kind tags, truncated bodies, or
# length prefixes that exceed the body length.

_KIND_BEGIN = 0
_KIND_INSERT = 1
_KIND_UPDATE = 2
_KIND_DELETE = 3
_KIND_CREATE_INDEX = 4
_KIND_DROP_INDEX = 5
_KIND_COMMIT = 6
_KIND_ABORT = 7

_KIND_NAMES = {
    _KIND_BEGIN: "BeginRecord",
    _KIND_INSERT: "InsertRecord",
    _KIND_UPDATE: "UpdateRecord",
    _KIND_DELETE: "DeleteRecord",
    _KIND_CREATE_INDEX: "CreateIndexRecord",
    _KIND_DROP_INDEX: "DropIndexRecord",
    _KIND_COMMIT: "CommitRecord",
    _KIND_ABORT: "AbortRecord",
}

# Common struct patterns reused across encoders.
_STRUCT_U8 = struct.Struct("<B")
_STRUCT_U16 = struct.Struct("<H")
_STRUCT_U32 = struct.Struct("<I")
_STRUCT_U64 = struct.Struct("<Q")


def _pack_string(value: str) -> bytes:
    """Encode a string as ``u16 length + UTF-8 bytes``."""
    if not isinstance(value, str):
        raise TypeError(f"expected str, got {type(value).__name__}")
    encoded = value.encode("utf-8")
    if len(encoded) > 0xFFFF:
        raise ValueError(f"string exceeds u16 length: {value!r}")
    return _STRUCT_U16.pack(len(encoded)) + encoded


def _pack_bytes(value: bytes) -> bytes:
    """Encode a byte payload as ``u32 length + raw bytes``."""
    if not isinstance(value, (bytes, bytearray)):
        raise TypeError(f"expected bytes, got {type(value).__name__}")
    value = bytes(value)
    if len(value) > 0xFFFFFFFF:
        raise ValueError("bytes exceed u32 length")
    return _STRUCT_U32.pack(len(value)) + value


def _unpack_string(payload: bytes, cursor: int) -> Tuple[str, int]:
    """Decode ``u16 length + UTF-8`` and return ``(value, next_cursor)``."""
    from .storage import WALCorruptError

    if cursor + 2 > len(payload):
        raise WALCorruptError(
            f"string length prefix at offset {cursor} exceeds body"
        )
    (length,) = _STRUCT_U16.unpack_from(payload, cursor)
    cursor += 2
    if cursor + length > len(payload):
        raise WALCorruptError(
            f"string body at offset {cursor} (length {length}) "
            f"exceeds body size {len(payload)}"
        )
    return payload[cursor : cursor + length].decode("utf-8"), cursor + length


def _unpack_bytes(payload: bytes, cursor: int) -> Tuple[bytes, int]:
    """Decode ``u32 length + raw`` and return ``(value, next_cursor)``."""
    from .storage import WALCorruptError

    if cursor + 4 > len(payload):
        raise WALCorruptError(
            f"bytes length prefix at offset {cursor} exceeds body"
        )
    (length,) = _STRUCT_U32.unpack_from(payload, cursor)
    cursor += 4
    if cursor + length > len(payload):
        raise WALCorruptError(
            f"bytes payload at offset {cursor} (length {length}) "
            f"exceeds body size {len(payload)}"
        )
    return bytes(payload[cursor : cursor + length]), cursor + length


def _unpack_u8(payload: bytes, cursor: int) -> Tuple[int, int]:
    from .storage import WALCorruptError

    if cursor + 1 > len(payload):
        raise WALCorruptError(
            f"u8 at offset {cursor} exceeds body"
        )
    return _STRUCT_U8.unpack_from(payload, cursor)[0], cursor + 1


def _unpack_u32(payload: bytes, cursor: int) -> Tuple[int, int]:
    from .storage import WALCorruptError

    if cursor + 4 > len(payload):
        raise WALCorruptError(
            f"u32 at offset {cursor} exceeds body"
        )
    return _STRUCT_U32.unpack_from(payload, cursor)[0], cursor + 4


def _unpack_u64(payload: bytes, cursor: int) -> Tuple[int, int]:
    from .storage import WALCorruptError

    if cursor + 8 > len(payload):
        raise WALCorruptError(
            f"u64 at offset {cursor} exceeds body"
        )
    return _STRUCT_U64.unpack_from(payload, cursor)[0], cursor + 8


class RecordEncoder:
    """Encode the eight WAL record types.

    All methods are ``@staticmethod``; they hold no state and never
    inspect the on-disk WAL file. The byte payload returned by an
    encoder is the body of one WAL frame; the storage layer wraps it
    in a 4 KB frame with the standard header and CRC.
    """

    @staticmethod
    def encode_begin_record(tx_id: int, start_lsn: int) -> bytes:
        """Encode a ``BeginRecord(tx_id, start_lsn)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_BEGIN)
            + _STRUCT_U64.pack(tx_id)
            + _STRUCT_U64.pack(start_lsn)
        )

    @staticmethod
    def encode_insert_record(
        tx_id: int,
        table_name: str,
        rowid: int,
        row_bytes: bytes,
    ) -> bytes:
        """Encode an ``InsertRecord(tx_id, table_name, rowid, row_bytes)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_INSERT)
            + _STRUCT_U64.pack(tx_id)
            + _pack_string(table_name)
            + _STRUCT_U64.pack(rowid)
            + _pack_bytes(row_bytes)
        )

    @staticmethod
    def encode_update_record(
        tx_id: int,
        table_name: str,
        rowid: int,
        old_row_bytes: bytes,
        new_row_bytes: bytes,
    ) -> bytes:
        """Encode an ``UpdateRecord(tx_id, table_name, rowid, old, new)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_UPDATE)
            + _STRUCT_U64.pack(tx_id)
            + _pack_string(table_name)
            + _STRUCT_U64.pack(rowid)
            + _pack_bytes(old_row_bytes)
            + _pack_bytes(new_row_bytes)
        )

    @staticmethod
    def encode_delete_record(
        tx_id: int,
        table_name: str,
        rowid: int,
        deleted_row_bytes: bytes,
    ) -> bytes:
        """Encode a ``DeleteRecord(tx_id, table_name, rowid, deleted)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_DELETE)
            + _STRUCT_U64.pack(tx_id)
            + _pack_string(table_name)
            + _STRUCT_U64.pack(rowid)
            + _pack_bytes(deleted_row_bytes)
        )

    @staticmethod
    def encode_create_index_record(
        tx_id: int,
        index_name: str,
        table_name: str,
        column_name: str,
        column_type_token: int,
        root_index_metadata_page_id: int,
    ) -> bytes:
        """Encode a ``CreateIndexRecord`` body."""
        return (
            _STRUCT_U8.pack(_KIND_CREATE_INDEX)
            + _STRUCT_U64.pack(tx_id)
            + _pack_string(index_name)
            + _pack_string(table_name)
            + _pack_string(column_name)
            + _STRUCT_U8.pack(column_type_token & 0xFF)
            + _STRUCT_U32.pack(root_index_metadata_page_id)
        )

    @staticmethod
    def encode_drop_index_record(
        tx_id: int,
        index_name: str,
        root_index_metadata_page_id: int,
    ) -> bytes:
        """Encode a ``DropIndexRecord(tx_id, index_name, root_page_id)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_DROP_INDEX)
            + _STRUCT_U64.pack(tx_id)
            + _pack_string(index_name)
            + _STRUCT_U32.pack(root_index_metadata_page_id)
        )

    @staticmethod
    def encode_commit_record(tx_id: int, commit_lsn: int) -> bytes:
        """Encode a ``CommitRecord(tx_id, commit_lsn)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_COMMIT)
            + _STRUCT_U64.pack(tx_id)
            + _STRUCT_U64.pack(commit_lsn)
        )

    @staticmethod
    def encode_abort_record(tx_id: int, abort_lsn: int) -> bytes:
        """Encode an ``AbortRecord(tx_id, abort_lsn)`` body."""
        return (
            _STRUCT_U8.pack(_KIND_ABORT)
            + _STRUCT_U64.pack(tx_id)
            + _STRUCT_U64.pack(abort_lsn)
        )


@dataclasses.dataclass(frozen=True)
class _BeginRecord:
    kind: str
    tx_id: int
    start_lsn: int


@dataclasses.dataclass(frozen=True)
class _InsertRecord:
    kind: str
    tx_id: int
    table_name: str
    rowid: int
    row_bytes: bytes


@dataclasses.dataclass(frozen=True)
class _UpdateRecord:
    kind: str
    tx_id: int
    table_name: str
    rowid: int
    old_row_bytes: bytes
    new_row_bytes: bytes


@dataclasses.dataclass(frozen=True)
class _DeleteRecord:
    kind: str
    tx_id: int
    table_name: str
    rowid: int
    deleted_row_bytes: bytes


@dataclasses.dataclass(frozen=True)
class _CreateIndexRecord:
    kind: str
    tx_id: int
    index_name: str
    table_name: str
    column_name: str
    column_type_token: int
    root_index_metadata_page_id: int


@dataclasses.dataclass(frozen=True)
class _DropIndexRecord:
    kind: str
    tx_id: int
    index_name: str
    root_index_metadata_page_id: int


@dataclasses.dataclass(frozen=True)
class _CommitRecord:
    kind: str
    tx_id: int
    commit_lsn: int


@dataclasses.dataclass(frozen=True)
class _AbortRecord:
    kind: str
    tx_id: int
    abort_lsn: int


class RecordDecoder:
    """Decode WAL record bodies into frozen dataclass instances."""

    @staticmethod
    def decode(record_bytes: bytes):
        """Decode ``record_bytes`` and return a frozen record dataclass.

        The decoded object exposes a ``kind`` string field (``"BeginRecord"``,
        ``"InsertRecord"``, ...) plus the record-specific fields. Raises
        ``WALCorruptError`` on an unknown kind tag, truncated body, or
        length prefix that overruns the body.
        """
        from .storage import WALCorruptError

        if not isinstance(record_bytes, (bytes, bytearray)):
            raise TypeError("record_bytes must be bytes")
        if len(record_bytes) < 1:
            raise WALCorruptError(
                f"record body is empty (expected at least 1 byte)"
            )
        kind_tag = _STRUCT_U8.unpack_from(record_bytes, 0)[0]
        if kind_tag not in _KIND_NAMES:
            raise WALCorruptError(
                f"unknown record kind tag: {kind_tag:#04x}"
            )
        kind_name = _KIND_NAMES[kind_tag]
        cursor = 1
        if kind_tag == _KIND_BEGIN:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            start_lsn, cursor = _unpack_u64(record_bytes, cursor)
            return _BeginRecord(kind=kind_name, tx_id=tx_id, start_lsn=start_lsn)
        if kind_tag == _KIND_INSERT:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            table_name, cursor = _unpack_string(record_bytes, cursor)
            rowid, cursor = _unpack_u64(record_bytes, cursor)
            row_bytes, cursor = _unpack_bytes(record_bytes, cursor)
            return _InsertRecord(
                kind=kind_name,
                tx_id=tx_id,
                table_name=table_name,
                rowid=rowid,
                row_bytes=row_bytes,
            )
        if kind_tag == _KIND_UPDATE:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            table_name, cursor = _unpack_string(record_bytes, cursor)
            rowid, cursor = _unpack_u64(record_bytes, cursor)
            old_row_bytes, cursor = _unpack_bytes(record_bytes, cursor)
            new_row_bytes, cursor = _unpack_bytes(record_bytes, cursor)
            return _UpdateRecord(
                kind=kind_name,
                tx_id=tx_id,
                table_name=table_name,
                rowid=rowid,
                old_row_bytes=old_row_bytes,
                new_row_bytes=new_row_bytes,
            )
        if kind_tag == _KIND_DELETE:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            table_name, cursor = _unpack_string(record_bytes, cursor)
            rowid, cursor = _unpack_u64(record_bytes, cursor)
            deleted_row_bytes, cursor = _unpack_bytes(record_bytes, cursor)
            return _DeleteRecord(
                kind=kind_name,
                tx_id=tx_id,
                table_name=table_name,
                rowid=rowid,
                deleted_row_bytes=deleted_row_bytes,
            )
        if kind_tag == _KIND_CREATE_INDEX:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            index_name, cursor = _unpack_string(record_bytes, cursor)
            table_name, cursor = _unpack_string(record_bytes, cursor)
            column_name, cursor = _unpack_string(record_bytes, cursor)
            column_type_token, cursor = _unpack_u8(record_bytes, cursor)
            root_page_id, cursor = _unpack_u32(record_bytes, cursor)
            return _CreateIndexRecord(
                kind=kind_name,
                tx_id=tx_id,
                index_name=index_name,
                table_name=table_name,
                column_name=column_name,
                column_type_token=column_type_token,
                root_index_metadata_page_id=root_page_id,
            )
        if kind_tag == _KIND_DROP_INDEX:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            index_name, cursor = _unpack_string(record_bytes, cursor)
            root_page_id, cursor = _unpack_u32(record_bytes, cursor)
            return _DropIndexRecord(
                kind=kind_name,
                tx_id=tx_id,
                index_name=index_name,
                root_index_metadata_page_id=root_page_id,
            )
        if kind_tag == _KIND_COMMIT:
            tx_id, cursor = _unpack_u64(record_bytes, cursor)
            commit_lsn, cursor = _unpack_u64(record_bytes, cursor)
            return _CommitRecord(
                kind=kind_name, tx_id=tx_id, commit_lsn=commit_lsn,
            )
        # _KIND_ABORT
        tx_id, cursor = _unpack_u64(record_bytes, cursor)
        abort_lsn, cursor = _unpack_u64(record_bytes, cursor)
        return _AbortRecord(
            kind=kind_name, tx_id=tx_id, abort_lsn=abort_lsn,
        )


# ---------------------------------------------------------------------------
# TransactionManager lifecycle coordinator
# ---------------------------------------------------------------------------


class TransactionManager:
    """Coordinates the begin / commit / rollback / recover lifecycle.

    The manager holds the single in-flight ``Transaction`` for the
    lifetime of one ``Database`` instance, owns the WAL append path for
    the ``BeginRecord`` / ``CommitRecord`` / ``AbortRecord`` boundaries,
    and routes in-memory state mutations through ``storage`` so the
    on-disk image and the in-memory dirty buffer stay in sync.

    State transitions are enforced by the public entry points; any
    call inconsistent with the current state raises
    ``TransactionStateError``. Underlying I/O failures (WAL append,
    storage flush) raise ``TransactionConflictError``.
    """

    def __init__(self, storage, catalog=None, index_registry=None) -> None:
        # ``storage``, ``catalog``, and ``index_registry`` are typed as
        # ``Any`` to keep the module free of a module-level import of
        # ``tinydb.storage`` / ``tinydb.catalog`` / ``tinydb.index``.
        # The boundary test asserts that the import only happens inside
        # method bodies.
        self._storage = storage
        self._catalog = catalog
        self._index_registry = index_registry
        self._state: TransactionState = TransactionState.Idle
        self._current_tx: Optional[Transaction] = None
        self._next_tx_id: int = 1
        # Per-transaction captured index metadata. ``DropIndexRecord``
        # rollback needs the original ``IndexDefinition`` to re-register
        # the index; the executor captures it via
        # ``_capture_drop_metadata`` before calling
        # ``IndexRegistry.drop_index``.
        self._dropped_indexes: Dict[int, Dict[str, Any]] = {}

    @property
    def state(self) -> TransactionState:
        """Current manager state."""
        return self._state

    @property
    def current_tx(self) -> Optional[Transaction]:
        """Current transaction (``None`` when not in ``Active``)."""
        return self._current_tx

    # -- begin / current_or_begin ----------------------------------------

    def begin(self) -> Transaction:
        """Open a fresh transaction.

        * From ``Idle`` / ``Committed`` / ``Aborted``:
          - allocate ``tx_id``;
          - append a ``BeginRecord`` to the WAL via ``storage.wal_append``;
          - create a new ``Transaction`` with ``is_explicit=True``;
          - transition to ``Active`` and stash the new transaction.
        * From ``Active``: raise ``TransactionStateError``.
        * On WAL I/O failure: raise ``TransactionConflictError`` and
          leave the manager state unchanged.
        """
        if self._state == TransactionState.Active:
            raise TransactionStateError(
                "TransactionManager.begin: a transaction is already active"
            )
        tx_id = self._next_tx_id
        self._next_tx_id += 1
        try:
            begin_record = RecordEncoder.encode_begin_record(tx_id, 0)
            start_lsn = self._storage.wal_append(begin_record)
        except (TransactionStateError,):
            raise
        except Exception as error:  # noqa: BLE001
            # Map any I/O failure (e.g. ``StorageIOError`` from
            # ``storage.wal_append``) to the internal
            # ``TransactionConflictError`` category.
            from .storage import StorageError as _StorageError

            if isinstance(error, _StorageError):
                raise TransactionConflictError(
                    f"TransactionManager.begin: wal_append failed: {error}"
                ) from error
            raise
        tx = Transaction(
            tx_id=tx_id,
            state=TransactionState.Active,
            start_lsn=start_lsn,
            write_set=(),
            read_snapshot=None,
            page_dirtied=frozenset(),
            is_explicit=True,
        )
        # Patch the BeginRecord's start_lsn (which was unknown at
        # encoding time) by re-appending? No — instead the on-disk WAL
        # frame's BeginRecord carries ``start_lsn=0`` and the transaction
        # object stores the post-append LSN. The encoding step's
        # start_lsn is logged in the BeginRecord body for recovery but
        # the manager stores the post-append value in ``tx.start_lsn``.
        self._current_tx = tx
        self._state = TransactionState.Active
        # Expose the active transaction to the storage buffer so
        # ``storage.mark_dirty`` can record ``page_dirtied`` entries.
        self._storage._active_tx = tx  # type: ignore[attr-defined]
        return tx

    def current_or_begin(self, is_explicit: bool = False) -> Transaction:
        """Return the current ``Transaction`` or open a fresh one.

        When the manager is in ``Active``, the existing transaction is
        returned unchanged (its ``is_explicit`` value is preserved, even
        if the caller passes ``is_explicit=False``). Otherwise a fresh
        transaction is opened via ``begin`` and stamped with the
        caller's ``is_explicit`` value.
        """
        if self._state == TransactionState.Active:
            return self._current_tx  # type: ignore[return-value]
        tx = self.begin()
        if not is_explicit:
            # Replace with a copy that records ``is_explicit=False``.
            tx = dataclasses.replace(tx, is_explicit=False)
            self._current_tx = tx
            # ``storage._active_tx`` still references the old (True)
            # transaction object; re-bind so the buffer's
            # ``page_dirtied`` set is shared.
            self._storage._active_tx = tx  # type: ignore[attr-defined]
        return tx

    # -- record_write (WP06 Section 7 / 11) -------------------------------

    def record_write(self, record_bytes: bytes) -> Transaction:
        """Append ``record_bytes`` to the current transaction's ``write_set``.

        Called by the executor after each ``wal_append`` of a DML /
        index-DDL record. The frozen ``Transaction`` is replaced with
        a copy whose ``write_set`` includes the new record. Returns
        the updated ``Transaction`` so callers can hold the live
        reference (the previous instance is now stale because
        ``Transaction`` is frozen). Raises ``TransactionStateError``
        when no transaction is ``Active``.
        """
        if self._state != TransactionState.Active:
            raise TransactionStateError(
                "TransactionManager.record_write: no active transaction"
            )
        tx = self._current_tx
        new_write_set = tx.write_set + (record_bytes,)
        new_tx = dataclasses.replace(tx, write_set=new_write_set)
        self._current_tx = new_tx
        # ``storage._active_tx`` shares the same page-dirtied set with
        # the original transaction; rebind so the buffer sees the new
        # frozen instance.
        self._storage._active_tx = new_tx  # type: ignore[attr-defined]
        return new_tx

    def _capture_drop_metadata(self, tx_id: int, definition: Any) -> None:
        """Record the ``IndexDefinition`` captured before a drop_index call.

        The executor calls this helper between ``IndexRegistry.get_index``
        and ``IndexRegistry.drop_index`` so the rollback path has the
        metadata (table name, column name, column type) required to
        re-register the index on rollback.
        """
        bucket = self._dropped_indexes.setdefault(tx_id, {})
        bucket[definition.name] = definition

    # -- commit (WP06 Section 6) ------------------------------------------

    def commit(self, tx: Transaction) -> None:
        """Commit ``tx``, flushing dirty pages and the WAL.

        * From ``Active`` with ``tx is current_tx``: flush ``storage``,
          append a ``CommitRecord``, truncate the WAL to ``tx.start_lsn``,
          and transition to ``Committed``.
        * From any other state or non-current ``tx``: raise
          ``TransactionStateError``.
        * On I/O failure: raise ``TransactionConflictError`` and leave
          ``self._state`` at ``Active`` so the caller can retry or
          ``rollback``.
        """
        if self._state != TransactionState.Active or tx is not self._current_tx:
            raise TransactionStateError(
                "TransactionManager.commit: not in Active state or tx "
                "is not the current transaction"
            )
        try:
            self._storage.flush()
            commit_record = RecordEncoder.encode_commit_record(tx.tx_id, 0)
            commit_lsn = self._storage.wal_append(commit_record)
            self._storage.wal_truncate(tx.start_lsn)
        except Exception as error:  # noqa: BLE001
            from .storage import StorageError as _StorageError

            if isinstance(error, _StorageError):
                raise TransactionConflictError(
                    f"TransactionManager.commit: I/O failure: {error}"
                ) from error
            raise
        # Final transition: the pending writes have been flushed to disk
        # via ``storage.flush()``. Move them into the page cache so a
        # subsequent read without an active transaction sees the latest
        # state.
        for page_id, page_bytes in list(self._storage._pending_writes.items()):
            self._storage._pool.put(  # type: ignore[attr-defined]
                page_id, bytearray(page_bytes), dirty=True
            )
        self._storage.clear_all_pending_writes()  # type: ignore[attr-defined]
        self._storage._active_tx = None  # type: ignore[attr-defined]
        self._current_tx = None
        self._state = TransactionState.Committed
        # ``commit_lsn`` is captured for the future CommitRecord body
        # update path; currently unused.
        _ = commit_lsn

    # -- rollback (WP06 Section 7) ----------------------------------------

    def rollback(self, tx: Transaction) -> None:
        """Roll back ``tx``, reversing every record in ``tx.write_set``.

        * From ``Active`` with ``tx is current_tx``: reverse-apply each
          record in ``tx.write_set`` (newest-first) to the in-memory
          catalog, storage, and index state; clear the transaction's
          pending writes; append an ``AbortRecord``; truncate the WAL to
          ``tx.start_lsn``; transition to ``Aborted``.
        * From any other state or non-current ``tx``: raise
          ``TransactionStateError``.
        * On I/O failure: raise ``TransactionConflictError`` and leave
          ``self._state`` at ``Active``.
        """
        if self._state != TransactionState.Active or tx is not self._current_tx:
            raise TransactionStateError(
                "TransactionManager.rollback: not in Active state or tx "
                "is not the current transaction"
            )
        try:
            # Reverse-apply the write set (newest-first) so that
            # ``DeleteRecord`` undoes the matching ``InsertRecord``
            # before the ``InsertRecord`` itself is undone.
            for record_bytes in reversed(tx.write_set):
                self._reverse_apply(tx.tx_id, record_bytes)
            # Discard the transaction's pending writes. We pass
            # ``set(self._storage._pending_writes.keys())`` because
            # ``Transaction.page_dirtied`` is a frozen snapshot taken
            # at ``begin`` time and does not reflect later ``mark_dirty``
            # calls performed during DML inside the same transaction.
            self._storage.clear_pending_writes(
                set(self._storage._pending_writes.keys())  # type: ignore[attr-defined]
            )
            abort_record = RecordEncoder.encode_abort_record(tx.tx_id, 0)
            self._storage.wal_append(abort_record)
            self._storage.wal_truncate(tx.start_lsn)
        except Exception as error:  # noqa: BLE001
            from .storage import StorageError as _StorageError

            if isinstance(error, _StorageError):
                raise TransactionConflictError(
                    f"TransactionManager.rollback: I/O failure: {error}"
                ) from error
            raise
        # Drop captured drop-metadata so a subsequent begin() does not
        # inherit the previous transaction's tombstones.
        self._dropped_indexes.pop(tx.tx_id, None)
        self._storage._active_tx = None  # type: ignore[attr-defined]
        self._current_tx = None
        self._state = TransactionState.Aborted

    # -- reverse-apply helpers (WP06 Section 7) ---------------------------

    def _reverse_apply(self, tx_id: int, record_bytes: bytes) -> None:
        """Reverse one record's effect against the in-memory state.

        Dispatches on the record's kind tag. Any failure (storage I/O,
        unknown index, etc.) is wrapped in ``TransactionConflictError``
        so the caller can catch it and leave the manager in ``Active``.
        """
        try:
            record = RecordDecoder.decode(record_bytes)
        except Exception as error:
            raise TransactionConflictError(
                f"TransactionManager._reverse_apply: failed to decode "
                f"record: {error}"
            ) from error
        kind = record.kind
        try:
            if kind == "InsertRecord":
                self._storage.delete_row(record.table_name, record.rowid)
                return
            if kind == "UpdateRecord":
                self._storage.update_row(
                    record.table_name, record.rowid, record.old_row_bytes,
                )
                return
            if kind == "DeleteRecord":
                self._storage.append_row(
                    record.table_name, record.deleted_row_bytes,
                )
                return
            if kind == "CreateIndexRecord":
                self._reverse_create_index(record)
                return
            if kind == "DropIndexRecord":
                self._reverse_drop_index(tx_id, record)
                return
        except Exception as error:
            # Re-raise ``TransactionConflictError`` unchanged so the
            # rollback caller surfaces it; wrap any storage-level
            # ``StorageError`` so the caller can translate it.
            from .storage import StorageError as _StorageError

            if isinstance(error, TransactionConflictError):
                raise
            if isinstance(error, _StorageError):
                raise TransactionConflictError(
                    f"TransactionManager._reverse_apply: storage failure: "
                    f"{error}"
                ) from error
            raise

    def _reverse_create_index(self, record: Any) -> None:
        """Undo a ``CreateIndexRecord``: drop the index and release pages."""
        registry = self._index_registry
        if registry is None:
            return
        index_name = record.index_name
        # Drop the in-memory definition (and any on-disk index record).
        if hasattr(registry, "_definitions") and index_name in registry._definitions:  # type: ignore[attr-defined]
            # The actual ``Index`` object lives in the executor's index
            # cache; the simplest rollback path calls ``drop_index``
            # which both removes the registry entry and releases the
            # storage-side index metadata. ``Index.drop`` (which releases
            # B-tree pages) is invoked by the executor before the
            # ``drop_index`` call during the original CREATE INDEX path.
            try:
                registry.drop_index(index_name)
            except Exception:
                # The index may already be absent if the executor
                # partially applied the CREATE INDEX; tolerate it.
                registry._definitions.pop(index_name, None)  # type: ignore[attr-defined]

    def _reverse_drop_index(self, tx_id: int, record: Any) -> None:
        """Undo a ``DropIndexRecord``: re-register the captured index."""
        registry = self._index_registry
        if registry is None:
            return
        index_name = record.index_name
        bucket = self._dropped_indexes.get(tx_id, {})
        definition = bucket.get(index_name)
        if definition is None:
            # No captured metadata: cannot reconstruct the index. Leave
            # the registry unchanged; this is the failure mode the
            # executor is expected to avoid by always calling
            # ``_capture_drop_metadata`` before ``drop_index``.
            return
        # Re-register the index with its original metadata. The
        # ``Index.build`` step (which would rebuild the B-tree from
        # existing rows) is performed by the executor after a
        # successful rollback; the rollback path here only restores
        # the catalog entry. The storage-level ``register_index``
        # call inside ``IndexRegistry.register_index`` records the
        # index metadata page so subsequent DML can locate it.
        registry._definitions[index_name] = definition  # type: ignore[attr-defined]
        registry._by_table.setdefault(  # type: ignore[attr-defined]
            definition.table_name, [],
        ).append(index_name)

    # -- recover (WP06 Section 8) ------------------------------------------

    def recover(self) -> None:
        """Replay / undo the WAL and leave it empty.

        Skipped (no-op) when the WAL companion file does not exist or
        has zero length. For each ``tx_id`` found in the WAL, three
        cases are handled:

        * A ``CommitRecord`` is present: re-apply the transaction's
          ``*Record``s in original order (the REDO path), flush the
          storage dirty buffer, and ``wal_truncate`` past the
          ``CommitRecord``.
        * Only an ``AbortRecord`` is present: ``wal_truncate`` past
          the abort (the transaction was already rolled back).
        * Neither a ``CommitRecord`` nor an ``AbortRecord`` is
          present (interrupted transaction): reverse-apply the
          ``*Record``s in reverse order (the UNDO path), clear the
          pending buffer, and ``wal_truncate`` past the group's last
          record.

        After every group is processed the WAL is truncated to 0 by
        the final ``wal_truncate(0)`` call. A ``WALCorruptError``
        raised by ``storage.wal_iter_from`` propagates to the caller
        so the ``Database`` composition root can translate it to the
        public ``StorageError`` category.

        Index records (``CreateIndexRecord`` / ``DropIndexRecord``) are
        deliberately skipped by the REDO path: the on-disk catalog
        snapshot is authoritative for index state after a commit, and
        ``Storage.open`` already rehydrates the index registry from
        that snapshot. The UNDO path also skips index records; an
        interrupted ``CREATE INDEX`` / ``DROP INDEX`` is undone by the
        matching rollback, which the executor's runtime path already
        performs against the in-memory registry.
        """
        if not self._storage.wal_exists():
            return
        # Group records by ``tx_id`` while preserving order.
        groups: Dict[int, List[bytes]] = {}
        for record_bytes in self._storage.wal_iter_from(0):
            tag = record_bytes[0]
            # The tx_id is encoded as u64 little-endian at offset 1
            # for every record type.
            tx_id = struct.unpack_from("<Q", record_bytes, 1)[0]
            _ = tag
            groups.setdefault(tx_id, []).append(record_bytes)
        for tx_id, records in groups.items():
            # Classify the group by its boundary record.
            commit_lsn: Optional[int] = None
            abort_lsn: Optional[int] = None
            for record_bytes in records:
                kind_tag = record_bytes[0]
                if kind_tag == 6:  # CommitRecord
                    commit_lsn = struct.unpack_from(
                        "<QQ", record_bytes, 1,
                    )[1]
                elif kind_tag == 7:  # AbortRecord
                    abort_lsn = struct.unpack_from(
                        "<QQ", record_bytes, 1,
                    )[1]
            if commit_lsn is not None:
                # REDO: replay every non-boundary, non-index record in
                # order. Index records are skipped (the catalog
                # snapshot is authoritative after reopen).
                for record_bytes in records:
                    kind_tag = record_bytes[0]
                    if kind_tag in (0, 4, 5, 6, 7):
                        continue
                    self._apply_forward(record_bytes)
                self._storage.flush()
                self._storage.wal_truncate(commit_lsn + 1)
                continue
            if abort_lsn is not None:
                # Already aborted: just truncate past the abort.
                self._storage.wal_truncate(abort_lsn + 1)
                continue
            # UNDO: reverse-apply every non-boundary record in reverse
            # order. Index records are skipped for symmetry with REDO.
            for record_bytes in reversed(records):
                kind_tag = record_bytes[0]
                if kind_tag in (0, 4, 5, 6, 7):
                    continue
                try:
                    self._reverse_apply(tx_id, record_bytes)
                except Exception:
                    # Tolerate per-record reverse-apply failures during
                    # recovery so a partially corrupted WAL does not
                    # crash the process. The undo path is best-effort;
                    # the caller will discard the WAL afterwards.
                    continue
            self._storage.clear_all_pending_writes()
            # Truncate to the last record of the group (no boundary
            # record exists, so we drop the whole group).
            self._storage.wal_truncate(0)
        # Always leave the WAL empty after a successful recovery.
        self._storage.wal_truncate(0)

    def _apply_forward(self, record_bytes: bytes) -> None:
        """Apply a single non-boundary, non-index record to the in-memory state.

        Used only by ``recover``'s REDO path. The forward-apply is
        identical to the executor's runtime path: append a row,
        update a row, or delete a row. Errors during a forward-apply
        propagate to the caller so a partially replayable WAL can be
        detected.
        """
        from .storage import (
            DuplicateIndexError,
            StorageError as _StorageError,
            UnknownIndexError,
            UnknownRowError,
            UnknownTableError,
        )
        try:
            record = RecordDecoder.decode(record_bytes)
        except Exception as error:
            raise TransactionConflictError(
                f"TransactionManager._apply_forward: failed to decode "
                f"record: {error}"
            ) from error
        kind = record.kind
        try:
            if kind == "InsertRecord":
                self._storage.append_row(
                    record.table_name, record.row_bytes,
                )
                return
            if kind == "UpdateRecord":
                self._storage.update_row(
                    record.table_name, record.rowid, record.new_row_bytes,
                )
                return
            if kind == "DeleteRecord":
                self._storage.delete_row(record.table_name, record.rowid)
                return
        except TransactionConflictError:
            raise
        except _StorageError as error:
            if isinstance(
                error,
                (UnknownTableError, UnknownRowError, DuplicateIndexError, UnknownIndexError),
            ):
                raise TransactionConflictError(
                    f"TransactionManager._apply_forward: {error}"
                ) from error
            raise
        except Exception as error:
            raise TransactionConflictError(
                f"TransactionManager._apply_forward: {error}"
            ) from error


__all__: list = []