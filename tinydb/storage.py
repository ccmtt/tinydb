"""Storage boundary: single-file page-based persistence for tinydb.

The storage boundary owns a single ``.db`` file at a caller-provided path.
It does not parse SQL, does not consult or call into the parser,
executor, catalog, index, transaction, or CLI boundaries, and does not
import ``Database``. It exposes the following primitives:

* Page-level primitives: fixed 4 KB pages, slot directory, page-type enum.
* File-level primitives: file header, atomic flush via temporary file
  + ``fsync`` + rename, single open/close lifecycle.
* Catalog snapshot: per-table schema bytes + first data page id + row
  count persisted in a catalog root page.
* Row operations: append / update / delete / iterate using strict binary
  record serialization per ``ColumnType``.
* Buffer pool: 64-page FIFO cache with dirty-page flush on eviction.

The internal exception hierarchy rooted at ``StorageError`` is internal
and is not exported from the ``tinydb`` package root; ``Database``
translates each subclass to a public ``TinyDBError`` category at the
``Database.execute(sql)`` boundary.
"""

from __future__ import annotations

import collections
import enum
import os
import pathlib
import struct
import tempfile
import uuid
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, Iterable, Iterator, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PAGE_SIZE: int = 4096
FILE_MAGIC: bytes = b"TINYDB\x00\x01"
FILE_VERSION: int = 1
FILE_HEADER_PAGE_ID: int = 0
CATALOG_ROOT_PAGE_SENTINEL: int = 0  # overwritten on first flush
NO_NEXT_PAGE: int = 0xFFFFFFFF  # uint32 sentinel
ROW_ID_COUNTER_PAGE_ID: int = 0xFFFFFFFE  # not used; reserved for WP06
BUFFER_POOL_CAPACITY: int = 64

# Slot directory entry: 16 bytes (offset uint32 + length uint16 +
# flags uint16 + rowid uint64). The rowid is tracked in the slot
# directory rather than in the row payload so callers can find a row by
# its assigned rowid without trusting the row payload's rowid header.
SLOT_ENTRY_SIZE: int = 16
SLOT_FLAG_FREE: int = 0x0001  # slot is available for reuse
SLOT_FLAG_LIVE: int = 0x0000  # slot holds a live row

# Page header layout (first 32 bytes of every page except file header)
# 0..15: page_type (16 bytes ASCII), but encoded more compactly below.
# We pack: u8 type_id, u16 flags, u32 table_id_or_zero, u32 next_data_page,
#          u16 slot_count, u16 free_space_offset, u32 page_lsn
# Total 1+2+4+4+2+2+4 = 19 bytes. We pad to 32 to keep alignment.
_PAGE_HEADER_STRUCT: struct.Struct = struct.Struct("<BHIIHHI")
# Codes: 0=free, 1=file_header, 2=catalog, 3=data,
#        4=index_internal, 5=index_leaf, 6=index_metadata
_PAGE_TYPE_FREE: int = 0
_PAGE_TYPE_FILE_HEADER: int = 1
_PAGE_TYPE_CATALOG: int = 2
_PAGE_TYPE_DATA: int = 3
_PAGE_TYPE_INDEX_INTERNAL: int = 4
_PAGE_TYPE_INDEX_LEAF: int = 5
_PAGE_TYPE_INDEX_METADATA: int = 6

# Index metadata page layout (after the standard 19-byte page header).
#  index_name                          32B   offset 19
#  table_name                          32B   offset 51
#  column_name                         32B   offset 83
#  column_type_token                    1B   offset 115
#  tree_height                          u16  offset 116
#  first_leaf_page_id                   u32  offset 118
#  root_leaf_or_internal_page_id        u32  offset 122
#  next_metadata_page_id                u32  offset 126
#  metadata_entry_count                 u16  offset 130
# Total used = 132 bytes; the rest of the 4 KB page is reserved.
_INDEX_METADATA_AREA_END: int = 132
_INDEX_METADATA_NAME_LIMIT: int = 32

# Magic marker that prefixes the index-registry section of the catalog
# snapshot. Older WP03/WP04 files do not carry this marker; their index
# registry is treated as empty.
_INDEX_REGISTRY_MAGIC: bytes = b"IRID"

# ---------------------------------------------------------------------------
# WAL (write-ahead log) constants (WP06)
# ---------------------------------------------------------------------------
#
# The WAL is a single append-only file ``<db_path>.wal`` consisting of
# 4096-byte frames. Each frame begins with a 64-byte header followed by
# the variable-length body and zero-padding to the page boundary. The
# header layout is little-endian throughout:
#
#   0..15    magic         16 bytes  = b"WP06\x00\x01\x00\x00"
#   16..19   page_size      4 bytes  u32 LE  (always 4096)
#   20..27   lsn            8 bytes  u64 LE
#   28..35   tx_id          8 bytes  u64 LE
#   36..43   prev_lsn       8 bytes  u64 LE
#   44..45   body_length    2 bytes  u16 LE
#   46..49   body_crc32     4 bytes  u32 LE
#   50..63   _pad          14 bytes  zero-filled
#
# The body length MUST NOT exceed 4096 - 64 = 4032 bytes. The CRC is
# computed over the body bytes (``zlib.crc32(body) & 0xFFFFFFFF``) and
# validated by ``wal_iter_from``. This magic MUST NOT be reused by any
# other file in tinydb.

WAL_MAGIC: bytes = b"WP06\x00\x01\x00\x00" + b"\x00" * 8  # exactly 16 bytes
WAL_FRAME_HEADER_SIZE: int = 64
WAL_FRAME_BODY_CAPACITY: int = PAGE_SIZE - WAL_FRAME_HEADER_SIZE  # 4032
_WAL_HEADER_STRUCT: struct.Struct = struct.Struct("<16sIQQQHI14x")

# File header layout (64 bytes; first 16 = magic, then 48 bytes metadata)
# magic: 16 bytes
# version: u32
# page_size: u32
# page_count: u32
# catalog_root_page_id: u32
# free_list_head_page_id: u32
# row_id_counter: u64
# reserved: 16 bytes
_FILE_HEADER_STRUCT: struct.Struct = struct.Struct(
    "<16s I I I I I I 16x"
)


# ---------------------------------------------------------------------------
# Internal exception hierarchy (storage-internal; not part of public API)
# ---------------------------------------------------------------------------


class StorageError(Exception):
    """Base class for storage-internal failures.

    Storage exceptions inherit from ``Exception`` and never from the
    public ``TinyDBError`` tree. They are translated to public
    categories by the ``Database`` composition root.
    """


class InvalidStoragePathError(StorageError):
    """The storage path is missing, empty, or refers to a directory."""


class UnknownTableError(StorageError):
    """The requested table is not in the catalog snapshot."""


class UnknownRowError(StorageError):
    """The requested row id does not exist in the named table."""


class StorageIOError(StorageError):
    """A read, write, fsync, or rename on the .db file failed."""


class CorruptDatabaseError(StorageError):
    """The .db file's file-header or catalog snapshot is invalid."""


class RowTooLargeError(StorageError):
    """A serialized row exceeds the per-row slot capacity of the page."""


class UnknownIndexError(StorageError):
    """The requested index name is not in the persisted index registry."""


class DuplicateIndexError(StorageError):
    """An index with the given name is already registered."""


class WALCorruptError(Exception):
    """Raised when a WAL frame fails structural or CRC validation.

    Inherits from ``Exception`` only; never from any public
    ``TinyDBError`` subclass. Translated to the public ``StorageError``
    category by the ``Database`` composition root. This sentinel is not
    exported from the ``tinydb`` package root.
    """


# ---------------------------------------------------------------------------
# Buffer pool (internal FIFO page cache with dirty-page flush-on-evict)
# ---------------------------------------------------------------------------


class _BufferPool:
    """FIFO page cache with dirty-page flush-on-evict.

    The cache is bounded at ``capacity`` pages. When ``put`` would push
    the cache over capacity, the oldest cached page is evicted. If that
    page is dirty, the supplied ``on_evict`` callback is invoked with
    the page's id and payload so the caller can persist the page before
    the cache entry is dropped.

    The cache is plain Python data structures (``dict`` + ``deque``) so
    it does not acquire locks or threads and is independent of the file
    I/O layer.
    """

    def __init__(
        self,
        capacity: int,
        on_evict: Callable[[int, bytearray], None],
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self._capacity = capacity
        self._on_evict = on_evict
        self._pages: Dict[int, bytearray] = {}
        self._dirty: set = set()
        self._order: Deque[int] = collections.deque()

    @property
    def capacity(self) -> int:
        return self._capacity

    def __len__(self) -> int:
        return len(self._pages)

    def __contains__(self, page_id: int) -> bool:
        return page_id in self._pages

    def __iter__(self) -> Iterator[int]:
        return iter(list(self._order))

    def get(self, page_id: int) -> Optional[bytearray]:
        return self._pages.get(page_id)

    def put(
        self,
        page_id: int,
        payload: bytearray,
        dirty: bool = False,
    ) -> None:
        if page_id not in self._pages:
            self._order.append(page_id)
        self._pages[page_id] = payload
        if dirty:
            self._dirty.add(page_id)
        self._maybe_evict()

    def mark_dirty(self, page_id: int) -> None:
        if page_id in self._pages:
            self._dirty.add(page_id)

    def unmark_dirty(self, page_id: int) -> None:
        self._dirty.discard(page_id)

    def is_dirty(self, page_id: int) -> bool:
        return page_id in self._dirty

    def remove(self, page_id: int) -> None:
        if page_id in self._pages:
            del self._pages[page_id]
            try:
                self._order.remove(page_id)
            except ValueError:
                pass
            self._dirty.discard(page_id)

    def dirty_pages(self) -> List[Tuple[int, bytearray]]:
        return [
            (pid, self._pages[pid])
            for pid in self._dirty
            if pid in self._pages
        ]

    def clear_dirty(self) -> None:
        self._dirty.clear()

    def page_ids_in_order(self) -> List[int]:
        return list(self._order)

    def _maybe_evict(self) -> None:
        while len(self._pages) > self._capacity:
            oldest_id = self._order[0]
            payload = self._pages[oldest_id]
            # The eviction callback is invoked for every evicted page,
            # including clean ones; the callback is responsible for
            # checking ``is_dirty`` and deciding whether to flush.
            self._on_evict(oldest_id, payload)
            self._dirty.discard(oldest_id)
            del self._pages[oldest_id]
            self._order.popleft()


# ---------------------------------------------------------------------------
# Page type enum
# ---------------------------------------------------------------------------


class PageType(enum.Enum):
    """Logical page type persisted in each page's header."""

    FREE = _PAGE_TYPE_FREE
    FILE_HEADER = _PAGE_TYPE_FILE_HEADER
    CATALOG = _PAGE_TYPE_CATALOG
    DATA = _PAGE_TYPE_DATA
    INDEX_INTERNAL = _PAGE_TYPE_INDEX_INTERNAL
    INDEX_LEAF = _PAGE_TYPE_INDEX_LEAF
    INDEX_METADATA = _PAGE_TYPE_INDEX_METADATA


# ---------------------------------------------------------------------------
# Record serialization
# ---------------------------------------------------------------------------
#
# Row header: u64 rowid, u16 column_count, u16 null_bitmap_bytes,
#             then null_bitmap_bytes of bitmap, then column values.
# Column serialization by type:
#   INT    -> int64 little-endian
#   FLOAT  -> float64 little-endian
#   BOOL   -> uint8 (0x00 / 0x01)
#   TEXT   -> uint32 length prefix + UTF-8 bytes (empty string = 0 length)
#   NULL   -> no value bytes (signaled only by the bitmap)
#
# The ``serialize_row`` / ``deserialize_row`` functions take a schema
# described as ``[(column_name, type_token)]`` where ``type_token`` is
# one of the strings ``"INT"``, ``"FLOAT"``, ``"BOOL"``, ``"TEXT"``.
# ``deserialize_row`` returns ``(rowid, [values])`` in column order.
# ``None`` values are returned for any column whose bitmap bit is set.

_TYPE_SIZES = {"INT": 8, "FLOAT": 8, "BOOL": 1}

_STRUCT_INT = struct.Struct("<q")
_STRUCT_FLOAT = struct.Struct("<d")
_STRUCT_BOOL = struct.Struct("<B")
_STRUCT_TEXT_LEN = struct.Struct("<I")


@dataclass(frozen=True)
class _ColumnSpec:
    name: str
    type_name: str  # one of INT / FLOAT / BOOL / TEXT

    @property
    def is_fixed(self) -> bool:
        return self.type_name in _TYPE_SIZES


def _row_header_size(column_count: int) -> int:
    # 8 (rowid) + 2 (column_count) + 2 (bitmap bytes) + bitmap bytes
    bitmap_bytes = (column_count + 7) // 8
    return 8 + 2 + 2 + bitmap_bytes


def _fixed_size(specs: Tuple[_ColumnSpec, ...]) -> int:
    return sum(_TYPE_SIZES[spec.type_name] for spec in specs if spec.is_fixed)


def _compute_slot_size(
    specs: Tuple[_ColumnSpec, ...],
    max_text_bytes: int,
) -> int:
    """Maximum serialized size of a row (used to size a page's slots).

    A page divides its data area into ``slot_count`` equal slots; the
    largest possible row must fit in one slot. Each ``TEXT`` column
    reserves 4 bytes for its length prefix plus the caller-provided
    ``max_text_bytes`` budget for the UTF-8 payload. Fixed-size columns
    always contribute their fixed size.
    """
    text_columns = sum(1 for spec in specs if spec.type_name == "TEXT")
    return (
        _row_header_size(len(specs))
        + _fixed_size(specs)
        + text_columns * (4 + max_text_bytes)
    )


def serialize_row(
    rowid: int,
    specs: Tuple[Tuple[str, str], ...],
    values: Tuple[Any, ...],
) -> bytes:
    """Serialize one row in the strict binary format described above.

    ``specs`` is an ordered list of ``(column_name, type_name)`` tuples;
    ``values`` must provide one value per column (use ``None`` for NULL).
    """
    if not isinstance(rowid, int) or rowid < 0:
        raise ValueError("rowid must be a non-negative int")
    if len(specs) != len(values):
        raise ValueError(
            f"specs has {len(specs)} columns, values has {len(values)}"
        )
    column_count = len(specs)
    bitmap_bytes = (column_count + 7) // 8
    bitmap = bytearray(bitmap_bytes)
    body = bytearray()
    for index, (spec, value) in enumerate(zip(specs, values)):
        if value is None:
            bitmap[index // 8] |= 1 << (index % 8)
            continue
        type_name = spec[1]
        if type_name == "INT":
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(
                    f"column {spec[0]!r} expects INT, got {type(value).__name__}"
                )
            body.extend(_STRUCT_INT.pack(value))
        elif type_name == "FLOAT":
            if not isinstance(value, float):
                raise ValueError(
                    f"column {spec[0]!r} expects FLOAT, got {type(value).__name__}"
                )
            body.extend(_STRUCT_FLOAT.pack(value))
        elif type_name == "BOOL":
            if not isinstance(value, bool):
                raise ValueError(
                    f"column {spec[0]!r} expects BOOL, got {type(value).__name__}"
                )
            body.extend(_STRUCT_BOOL.pack(1 if value else 0))
        elif type_name == "TEXT":
            if not isinstance(value, str):
                raise ValueError(
                    f"column {spec[0]!r} expects TEXT, got {type(value).__name__}"
                )
            encoded = value.encode("utf-8")
            body.extend(_STRUCT_TEXT_LEN.pack(len(encoded)))
            body.extend(encoded)
        else:
            raise ValueError(f"unsupported type_name: {type_name!r}")
    header = struct.pack(
        "<Q HH",
        rowid,
        column_count,
        bitmap_bytes,
    )
    return header + bytes(bitmap) + bytes(body)


def deserialize_row(
    specs: Tuple[Tuple[str, str], ...],
    data: bytes,
) -> Tuple[int, Tuple[Any, ...]]:
    """Reverse of ``serialize_row``; returns ``(rowid, values)``."""
    if len(data) < 12:
        raise ValueError("row payload too small to contain a row header")
    rowid, column_count, bitmap_bytes = struct.unpack_from("<Q HH", data, 0)
    if column_count != len(specs):
        raise ValueError(
            f"row declares {column_count} columns, schema has {len(specs)}"
        )
    cursor = 12
    if bitmap_bytes != (column_count + 7) // 8:
        raise ValueError("row header bitmap size mismatch")
    bitmap = data[cursor : cursor + bitmap_bytes]
    cursor += bitmap_bytes
    values: List[Any] = []
    for index, spec in enumerate(specs):
        if bitmap[index // 8] & (1 << (index % 8)):
            values.append(None)
            continue
        type_name = spec[1]
        if type_name == "INT":
            value = _STRUCT_INT.unpack_from(data, cursor)[0]
            cursor += 8
        elif type_name == "FLOAT":
            value = _STRUCT_FLOAT.unpack_from(data, cursor)[0]
            cursor += 8
        elif type_name == "BOOL":
            raw = _STRUCT_BOOL.unpack_from(data, cursor)[0]
            cursor += 1
            if raw not in (0, 1):
                raise ValueError(f"invalid BOOL byte: {raw}")
            value = raw == 1
        elif type_name == "TEXT":
            (length,) = _STRUCT_TEXT_LEN.unpack_from(data, cursor)
            cursor += 4
            if length > len(data) - cursor:
                raise ValueError("TEXT length exceeds row payload")
            value = data[cursor : cursor + length].decode("utf-8")
            cursor += length
        else:
            raise ValueError(f"unsupported type_name: {type_name!r}")
        values.append(value)
    return rowid, tuple(values)


# ---------------------------------------------------------------------------
# Page-level primitives
# ---------------------------------------------------------------------------


@dataclass
class _Slot:
    offset: int  # byte offset of the slot's row data within the page
    length: int  # byte length of the row data
    free: bool  # True if the slot is available for reuse
    rowid: Optional[int] = None  # populated for live slots


def _empty_page_bytes(page_id: int) -> bytes:
    """Return a fresh data-page payload (4096 bytes) with no slots."""
    if page_id == FILE_HEADER_PAGE_ID:
        raise ValueError("page id 0 is reserved for the file header")
    header = _PAGE_HEADER_STRUCT.pack(
        _PAGE_TYPE_DATA,
        0,  # flags
        0,  # table_id (overwritten when assigned to a table)
        NO_NEXT_PAGE,
        0,  # slot_count
        PAGE_SIZE,  # free_space_offset = end of page
        0,  # page_lsn (reserved)
    )
    return header + b"\x00" * (PAGE_SIZE - len(header))


def _page_type(payload: bytes) -> int:
    return _PAGE_HEADER_STRUCT.unpack_from(payload, 0)[0]


def _read_slot_directory(payload: bytes) -> Tuple[int, List[_Slot]]:
    """Parse (free_space_offset, slots) from a data page's tail bytes.

    The rowid is stored in the slot directory entry itself (not in the
    row payload) so callers can identify a row without trusting the
    row payload's rowid header.
    """
    fields = _PAGE_HEADER_STRUCT.unpack_from(payload, 0)
    _type, _flags, _table_id, _next, slot_count, free_space_offset, _lsn = fields
    slots: List[_Slot] = []
    tail_start = PAGE_SIZE - SLOT_ENTRY_SIZE * slot_count
    for index in range(slot_count):
        entry_offset = tail_start + index * SLOT_ENTRY_SIZE
        (
            slot_offset,
            slot_length,
            slot_flags,
            slot_rowid,
        ) = struct.unpack_from(
            "<I H H Q", payload, entry_offset
        )
        free = bool(slot_flags & SLOT_FLAG_FREE)
        rowid: Optional[int] = None if free else slot_rowid
        slots.append(
            _Slot(
                offset=slot_offset,
                length=slot_length,
                free=free,
                rowid=rowid,
            )
        )
    return free_space_offset, slots


def _write_slot_directory(
    payload: bytearray,
    free_space_offset: int,
    slots: List[_Slot],
) -> None:
    """Patch slot_count and free_space_offset, then write the tail.

    The remaining page header fields (type, flags, table_id,
    next_data_page, page_lsn) are preserved so callers do not have to
    re-stamp them.
    """
    struct.pack_into("<H", payload, 11, len(slots))
    struct.pack_into("<H", payload, 13, free_space_offset)
    tail_start = PAGE_SIZE - SLOT_ENTRY_SIZE * len(slots)
    for index, slot in enumerate(slots):
        flags = SLOT_FLAG_FREE if slot.free else SLOT_FLAG_LIVE
        rowid_value = slot.rowid if slot.rowid is not None else 0
        struct.pack_into(
            "<I H H Q",
            payload,
            tail_start + index * SLOT_ENTRY_SIZE,
            slot.offset, slot.length, flags, rowid_value,
        )


def _set_page_table_id(payload: bytearray, table_id: int) -> None:
    _PAGE_HEADER_STRUCT.pack_into(
        payload, 0,
        _PAGE_TYPE_DATA, 0, table_id, NO_NEXT_PAGE, 0, PAGE_SIZE, 0,
    )


def _set_page_next(payload: bytearray, next_page_id: int) -> None:
    struct.pack_into("<I", payload, 7, next_page_id)


def _new_data_page(
    page_id: int,
    table_id: int,
    slot_size: int,
) -> Tuple[bytearray, List[_Slot]]:
    """Create a fresh data page with ``slots_per_page`` empty slots."""
    slots_per_page = max(1, (PAGE_SIZE - _PAGE_HEADER_STRUCT.size) // (slot_size + SLOT_ENTRY_SIZE))
    payload = bytearray(PAGE_SIZE)
    # Initialize the page header.
    _PAGE_HEADER_STRUCT.pack_into(
        payload, 0,
        _PAGE_TYPE_DATA, 0, table_id, NO_NEXT_PAGE,
        0,
        _PAGE_HEADER_STRUCT.size,  # free_space_offset = first byte of data area
        0,
    )
    slots: List[_Slot] = []
    for index in range(slots_per_page):
        slot_offset = _PAGE_HEADER_STRUCT.size + index * slot_size
        slots.append(
            _Slot(offset=slot_offset, length=slot_size, free=True, rowid=None)
        )
    _write_slot_directory(payload, _PAGE_HEADER_STRUCT.size, slots)
    return payload, slots


def _allocate_slot(
    slots: List[_Slot], free_space_offset: int, slot_size: int
) -> Optional[int]:
    """Return the index of the first free slot, or ``None`` if full."""
    for index, slot in enumerate(slots):
        if slot.free:
            slot.free = False
            return index
    return None


# ---------------------------------------------------------------------------
# File-level primitives
# ---------------------------------------------------------------------------


def _build_file_header(
    page_count: int,
    catalog_root_page_id: int,
    free_list_head_page_id: int,
    row_id_counter: int,
) -> bytes:
    return _FILE_HEADER_STRUCT.pack(
        FILE_MAGIC,
        FILE_VERSION,
        PAGE_SIZE,
        page_count,
        catalog_root_page_id,
        free_list_head_page_id,
        row_id_counter,
    )


def _parse_file_header(payload: bytes) -> Dict[str, int]:
    if len(payload) != PAGE_SIZE:
        raise CorruptDatabaseError(
            f"file header page is {len(payload)} bytes, expected {PAGE_SIZE}"
        )
    (
        magic,
        version,
        page_size,
        page_count,
        catalog_root_page_id,
        free_list_head_page_id,
        row_id_counter,
    ) = _FILE_HEADER_STRUCT.unpack_from(payload, 0)
    if magic[: len(FILE_MAGIC)] != FILE_MAGIC:
        raise CorruptDatabaseError(
            f"file magic mismatch: got {magic!r}, expected {FILE_MAGIC!r}"
        )
    if version != FILE_VERSION:
        raise CorruptDatabaseError(
            f"file version mismatch: got {version}, expected {FILE_VERSION}"
        )
    if page_size != PAGE_SIZE:
        raise CorruptDatabaseError(
            f"file page_size mismatch: got {page_size}, expected {PAGE_SIZE}"
        )
    return {
        "page_count": page_count,
        "catalog_root_page_id": catalog_root_page_id,
        "free_list_head_page_id": free_list_head_page_id,
        "row_id_counter": row_id_counter,
    }


# ---------------------------------------------------------------------------
# Catalog snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _CatalogEntry:
    table_name: str
    schema_specs: Tuple[Tuple[str, str], ...]
    first_data_page_id: int
    row_count: int
    next_rowid: int
    slot_size: int
    max_text_bytes: int


def _encode_schema_specs(
    specs: Tuple[Tuple[str, str], ...],
) -> bytes:
    """Stable binary encoding: u32 count, then [u8 type_id, u16 name_len, bytes]."""
    type_ids = {"INT": 0, "FLOAT": 1, "BOOL": 2, "TEXT": 3}
    out = bytearray()
    out.extend(struct.pack("<I", len(specs)))
    for name, type_name in specs:
        if type_name not in type_ids:
            raise ValueError(f"unsupported type_name: {type_name!r}")
        encoded_name = name.encode("utf-8")
        if len(encoded_name) > 0xFFFF:
            raise ValueError(f"column name too long: {name!r}")
        out.append(type_ids[type_name])
        out.extend(struct.pack("<H", len(encoded_name)))
        out.extend(encoded_name)
    return bytes(out)


def _decode_schema_specs(payload: bytes) -> Tuple[Tuple[str, str], ...]:
    type_ids = {0: "INT", 1: "FLOAT", 2: "BOOL", 3: "TEXT"}
    (count,) = struct.unpack_from("<I", payload, 0)
    cursor = 4
    specs: List[Tuple[str, str]] = []
    for _ in range(count):
        type_id = payload[cursor]
        cursor += 1
        (name_len,) = struct.unpack_from("<H", payload, cursor)
        cursor += 2
        name = payload[cursor : cursor + name_len].decode("utf-8")
        cursor += name_len
        specs.append((name, type_ids[type_id]))
    return tuple(specs)


def _encode_catalog_entries(entries: Tuple[_CatalogEntry, ...]) -> bytes:
    out = bytearray()
    out.extend(struct.pack("<I", len(entries)))
    for entry in entries:
        encoded_name = entry.table_name.encode("utf-8")
        if len(encoded_name) > 0xFFFF:
            raise ValueError(f"table name too long: {entry.table_name!r}")
        out.extend(struct.pack("<H", len(encoded_name)))
        out.extend(encoded_name)
        schema_bytes = _encode_schema_specs(entry.schema_specs)
        out.extend(struct.pack("<I", len(schema_bytes)))
        out.extend(schema_bytes)
        out.extend(struct.pack("<I", entry.first_data_page_id))
        out.extend(struct.pack("<I", entry.row_count))
        out.extend(struct.pack("<I", entry.next_rowid))
        out.extend(struct.pack("<I", entry.slot_size))
        out.extend(struct.pack("<I", entry.max_text_bytes))
    return bytes(out)


# ---------------------------------------------------------------------------
# Index registry (persisted inside the catalog snapshot)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _IndexRegistryEntry:
    name: str
    table_name: str
    column_name: str
    column_type_token: int  # 0=INT, 1=FLOAT, 2=BOOL, 3=TEXT
    root_index_metadata_page_id: int


def _encode_index_registry(entries: Tuple[_IndexRegistryEntry, ...]) -> bytes:
    """Encode the index-registry section that follows the catalog section."""
    out = bytearray()
    out.extend(_INDEX_REGISTRY_MAGIC)
    out.extend(struct.pack("<I", len(entries)))
    for entry in entries:
        for value in (entry.name, entry.table_name, entry.column_name):
            encoded = value.encode("utf-8")
            if len(encoded) > 0xFFFF:
                raise ValueError(
                    f"index/table/column name too long for registry: {value!r}"
                )
            out.extend(struct.pack("<H", len(encoded)))
            out.extend(encoded)
        out.append(entry.column_type_token & 0xFF)
        out.extend(struct.pack("<I", entry.root_index_metadata_page_id))
    return bytes(out)


def _decode_index_registry(payload: bytes) -> Tuple[_IndexRegistryEntry, ...]:
    """Decode the index-registry section beginning with the IRID magic."""
    if len(payload) < 8 or payload[:4] != _INDEX_REGISTRY_MAGIC:
        return ()
    (count,) = struct.unpack_from("<I", payload, 4)
    cursor = 8
    entries: List[_IndexRegistryEntry] = []
    for _ in range(count):
        (name_len,) = struct.unpack_from("<H", payload, cursor)
        cursor += 2
        name = payload[cursor : cursor + name_len].decode("utf-8")
        cursor += name_len
        (table_len,) = struct.unpack_from("<H", payload, cursor)
        cursor += 2
        table_name = payload[cursor : cursor + table_len].decode("utf-8")
        cursor += table_len
        (col_len,) = struct.unpack_from("<H", payload, cursor)
        cursor += 2
        column_name = payload[cursor : cursor + col_len].decode("utf-8")
        cursor += col_len
        type_token = payload[cursor]
        cursor += 1
        (root_page_id,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        entries.append(
            _IndexRegistryEntry(
                name=name,
                table_name=table_name,
                column_name=column_name,
                column_type_token=type_token,
                root_index_metadata_page_id=root_page_id,
            )
        )
    return tuple(entries)


# ---------------------------------------------------------------------------
# Index metadata page (per-index bookkeeping)
# ---------------------------------------------------------------------------


def _encode_index_metadata_page(
    *,
    index_name: bytes,
    table_name: bytes,
    column_name: bytes,
    column_type_token: int,
    tree_height: int,
    first_leaf_page_id: int,
    root_leaf_or_internal_page_id: int,
    next_metadata_page_id: int,
    metadata_entry_count: int,
) -> bytes:
    """Encode one INDEX_METADATA_PAGE per design Decision 3."""
    if len(index_name) > _INDEX_METADATA_NAME_LIMIT:
        raise ValueError("index_name exceeds 32 bytes")
    if len(table_name) > _INDEX_METADATA_NAME_LIMIT:
        raise ValueError("table_name exceeds 32 bytes")
    if len(column_name) > _INDEX_METADATA_NAME_LIMIT:
        raise ValueError("column_name exceeds 32 bytes")
    payload = bytearray(PAGE_SIZE)
    _PAGE_HEADER_STRUCT.pack_into(
        payload, 0,
        _PAGE_TYPE_INDEX_METADATA,  # type
        0,  # flags
        0,  # reserved
        0,  # reserved
        0,  # slot_count
        _INDEX_METADATA_AREA_END,  # free_space_offset
        0,  # page_lsn
    )
    payload[19:51] = (index_name + b"\x00" * _INDEX_METADATA_NAME_LIMIT)[
        :_INDEX_METADATA_NAME_LIMIT
    ]
    payload[51:83] = (table_name + b"\x00" * _INDEX_METADATA_NAME_LIMIT)[
        :_INDEX_METADATA_NAME_LIMIT
    ]
    payload[83:115] = (column_name + b"\x00" * _INDEX_METADATA_NAME_LIMIT)[
        :_INDEX_METADATA_NAME_LIMIT
    ]
    payload[115] = column_type_token & 0xFF
    struct.pack_into("<H", payload, 116, tree_height)
    struct.pack_into("<I", payload, 118, first_leaf_page_id)
    struct.pack_into("<I", payload, 122, root_leaf_or_internal_page_id)
    struct.pack_into("<I", payload, 126, next_metadata_page_id)
    struct.pack_into("<H", payload, 130, metadata_entry_count)
    return bytes(payload)


def _decode_index_metadata_page(payload: bytes) -> Dict[str, Any]:
    """Reverse of ``_encode_index_metadata_page``."""
    if len(payload) != PAGE_SIZE:
        raise ValueError(
            f"index metadata page is {len(payload)} bytes, expected {PAGE_SIZE}"
        )
    page_type = payload[0]
    if page_type != _PAGE_TYPE_INDEX_METADATA:
        raise ValueError(
            f"index metadata page has wrong page_type byte: {page_type}"
        )
    index_name = payload[19:51].rstrip(b"\x00")
    table_name = payload[51:83].rstrip(b"\x00")
    column_name = payload[83:115].rstrip(b"\x00")
    column_type_token = payload[115]
    (tree_height,) = struct.unpack_from("<H", payload, 116)
    (first_leaf_page_id,) = struct.unpack_from("<I", payload, 118)
    (root_leaf_or_internal_page_id,) = struct.unpack_from("<I", payload, 122)
    (next_metadata_page_id,) = struct.unpack_from("<I", payload, 126)
    (metadata_entry_count,) = struct.unpack_from("<H", payload, 130)
    return {
        "index_name": index_name,
        "table_name": table_name,
        "column_name": column_name,
        "column_type_token": column_type_token,
        "tree_height": tree_height,
        "first_leaf_page_id": first_leaf_page_id,
        "root_leaf_or_internal_page_id": root_leaf_or_internal_page_id,
        "next_metadata_page_id": next_metadata_page_id,
        "metadata_entry_count": metadata_entry_count,
    }


def _decode_catalog_entries(
    payload: bytes,
) -> Tuple[_CatalogEntry, ...]:
    (count,) = struct.unpack_from("<I", payload, 0)
    cursor = 4
    entries: List[_CatalogEntry] = []
    for _ in range(count):
        (name_len,) = struct.unpack_from("<H", payload, cursor)
        cursor += 2
        name = payload[cursor : cursor + name_len].decode("utf-8")
        cursor += name_len
        (schema_len,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        schema_specs = _decode_schema_specs(payload[cursor : cursor + schema_len])
        cursor += schema_len
        (first_data_page_id,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        (row_count,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        (next_rowid,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        (slot_size,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        (max_text_bytes,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4
        entries.append(
            _CatalogEntry(
                table_name=name,
                schema_specs=schema_specs,
                first_data_page_id=first_data_page_id,
                row_count=row_count,
                next_rowid=next_rowid,
                slot_size=slot_size,
                max_text_bytes=max_text_bytes,
            )
        )
    return tuple(entries)


def _catalog_section_length(payload: bytes) -> int:
    """Return how many bytes of ``payload`` the catalog section consumes.

    Used to locate the optional index-registry section that follows.
    """
    (count,) = struct.unpack_from("<I", payload, 0)
    cursor = 4
    for _ in range(count):
        (name_len,) = struct.unpack_from("<H", payload, cursor)
        cursor += 2 + name_len
        (schema_len,) = struct.unpack_from("<I", payload, cursor)
        cursor += 4 + schema_len
        # first_data_page_id, row_count, next_rowid, slot_size,
        # max_text_bytes are each u32 -> 20 bytes total.
        cursor += 20
    return cursor


# ---------------------------------------------------------------------------
# Storage facade
# ---------------------------------------------------------------------------


class Storage:
    """Single-file page-based persistence for tinydb.

    The class is the storage layer's only public entry point. It is
    created with ``Storage.open(path)`` and torn down with ``close()``.
    It is not exported from the ``tinydb`` package root; callers reach
    it through the internal ``tinydb.storage`` module.
    """

    # Layout tuning: reserve a TEXT budget per row, sized so that the
    # row header + a single ``TEXT`` column of up to 3 KiB fits in one
    # slot on a 4 KiB page. Rows that exceed this budget are rejected
    # with ``RowTooLargeError``.
    DEFAULT_MAX_TEXT_BYTES: int = 3072

    def __init__(self, path: str, _create: bool) -> None:
        if not isinstance(path, str):
            raise InvalidStoragePathError("path must be a str")
        if path == "":
            raise InvalidStoragePathError("path must be non-empty")
        self._path = path
        self._file = open(path, "r+b", buffering=0)  # noqa: SIM115
        # Page cache (FIFO with dirty-page flush-on-evict).
        self._pool: _BufferPool = _BufferPool(
            BUFFER_POOL_CAPACITY,
            on_evict=self._evict_page_to_disk,
        )
        self._closed = False
        # Catalog state: { table_name: _CatalogEntry }
        self._catalog: Dict[str, _CatalogEntry] = {}
        # Index registry state: { index_name: _IndexRegistryEntry }.
        # Persisted inside the catalog snapshot's index-registry section.
        self._index_registry: Dict[str, _IndexRegistryEntry] = {}
        self._page_count: int = 0
        self._catalog_root_page_id: int = 0
        self._free_list_head: int = 0
        self._next_rowid: int = 1
        # Transaction state (WP06 Section 2): the in-memory dirty buffer
        # that holds the latest 4 KB page bytes for pages modified by an
        # in-progress transaction. ``_active_tx`` is set by
        # ``TransactionManager.begin`` and cleared by commit / rollback;
        # ``mark_dirty`` / ``read_through_pending`` / ``clear_pending_writes``
        # route the storage read & write paths through this buffer only
        # while ``_active_tx`` is not ``None``.
        self._pending_writes: Dict[int, bytes] = {}
        self._active_tx: Optional[object] = None
        # In-memory cache of the last (tail) data page id per table, so
        # ``append_row`` does not re-walk the whole page chain on every
        # insert (which makes bulk inserts quadratic). Data pages are
        # append-only in this engine, so the tail only moves forward
        # within a transaction; the cache is dropped whenever pending
        # writes are cleared (commit / rollback / recovery) or the
        # catalog is reloaded, which is the only way the tail can move
        # backward.
        self._tail_page_cache: Dict[str, int] = {}
        if _create:
            self._create_new_file()
        else:
            self._load_existing_file()

    # -- file-level lifecycle ---------------------------------------------

    @classmethod
    def open(cls, path: str) -> "Storage":
        if not isinstance(path, str):
            raise InvalidStoragePathError("path must be a str")
        if path == "":
            raise InvalidStoragePathError("path must be non-empty")
        p = pathlib.Path(path)
        if p.exists() and p.is_dir():
            raise InvalidStoragePathError(
                f"path resolves to an existing directory: {path!r}"
            )
        if p.exists():
            return cls(path, _create=False)
        # Create a fresh file.
        # Write file-header + empty catalog page (2 pages).
        storage = cls.__new__(cls)
        storage._path = path
        storage._file = open(path, "w+b", buffering=0)  # noqa: SIM115
        storage._pool = _BufferPool(
            BUFFER_POOL_CAPACITY,
            # Bind the eviction callback to the freshly constructed
            # ``storage`` instance so it sees ``self`` (and therefore
            # ``self._file`` / ``self._closed``) when the buffer pool
            # invokes it later. Using ``cls._evict_page_to_disk`` here
            # would leave the callback unbound, causing the buffer
            # pool's ``self._on_evict(page_id, payload)`` call to fail
            # with a missing positional argument the first time the
            # pool evicts a dirty page past ``BUFFER_POOL_CAPACITY``.
            on_evict=storage._evict_page_to_disk,
        )
        storage._closed = False
        storage._catalog = {}
        storage._index_registry = {}
        storage._page_count = 0
        storage._catalog_root_page_id = 0
        storage._free_list_head = 0
        storage._next_rowid = 1
        storage._pending_writes = {}
        storage._active_tx = None
        storage._tail_page_cache = {}
        storage._create_new_file()
        return storage

    def close(self) -> None:
        if self._closed:
            return
        try:
            self.flush()
        finally:
            self._file.close()
            self._closed = True

    def flush(self) -> None:
        """Write all dirty pages via a temporary file + fsync + rename."""
        if self._closed:
            raise StorageIOError("storage is closed")
        # The snapshot must include every page the header declares
        # exists, not just the pages currently held in the buffer
        # pool. The pool evicts cold (clean) pages once it exceeds
        # its capacity — those pages still live on disk in
        # ``self._file`` and must be carried into the snapshot,
        # otherwise the temp file's size would be smaller than
        # ``_page_count * PAGE_SIZE`` and the next ``open()`` would
        # refuse the file as corrupt.
        #
        # NOTE: ``_page_count`` is intentionally preserved verbatim.
        # It is the high-water mark of allocated page IDs and may
        # include pages that have been allocated by the index layer
        # but not yet written to. Such pages are NOT iterated below
        # (the ``_get_page`` call would raise because the page has
        # never been persisted); the temp file is therefore sized to
        # match the on-disk + in-memory content, and the next
        # allocation will reuse one of the unwritten page IDs
        # (correctly pointing at a known page slot rather than
        # silently overwriting committed state).
        # Update the file header page with current metadata.
        self._refresh_file_header()
        # Snapshot the file body to a temporary file, then atomically rename.
        directory = os.path.dirname(os.path.abspath(self._path)) or "."
        fd, tmp_path = tempfile.mkstemp(
            prefix=".tinydb-", suffix=".tmp", dir=directory
        )
        try:
            with os.fdopen(fd, "wb", buffering=0) as tmp:
                # Walk every page that has been written somewhere
                # (on disk, in the buffer pool, or in the transaction
                # dirty buffer), in monotonically increasing page_id
                # order. ``_get_page`` transparently pulls evicted
                # pages back from ``self._file`` (which still holds
                # them, because the eviction callback writes dirty
                # pages out before dropping them from the pool) and
                # routes through the transaction dirty buffer first
                # so uncommitted writes land in the snapshot.
                try:
                    self._file.seek(0, os.SEEK_END)
                    on_disk_pages = self._file.tell() // PAGE_SIZE
                except OSError as error:
                    raise StorageIOError(
                        f"flush: failed to size source file: {error}"
                    ) from error
                pool_pages = set(self._pool.page_ids_in_order())
                # ``_pending_writes`` is only reachable through
                # ``_get_page`` while a transaction is active; outside a
                # transaction those bytes are unretrievable (and would
                # be uncommitted anyway), so they must not enter the
                # durable snapshot.
                if self._active_tx is not None:
                    pending_pages = set(self._pending_writes.keys())
                else:
                    pending_pages = set()
                # Pages 0..on_disk_pages - 1 are guaranteed to live on
                # disk (either via prior flushes or via eviction).
                # Pages >= on_disk_pages only exist if they live in
                # the pool or in pending_writes. The snapshot must
                # include both.
                snapshot_page_ids = (
                    set(range(on_disk_pages)) | pool_pages | pending_pages
                )
                for page_id in sorted(snapshot_page_ids):
                    tmp.write(bytes(self._get_page(page_id)))
                # ``_page_count`` is a high-water mark of allocated
                # page IDs and may include pages that were allocated
                # by an in-flight transaction and then rolled back
                # before any write hit the pool or pending buffer.
                # Pad the snapshot with zero-filled pages so the
                # resulting file size matches the file-header's
                # declared page count and reopen does not refuse the
                # file as corrupt.
                target_pages = max(
                    len(snapshot_page_ids), self._page_count,
                )
                gap_pages = target_pages - len(snapshot_page_ids)
                if gap_pages > 0:
                    tmp.write(b"\x00" * (gap_pages * PAGE_SIZE))
            # fsync the temp file via the OS helper.
            self._fsync_path(tmp_path)
            os.replace(tmp_path, self._path)
        except OSError as error:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise StorageIOError(
                f"atomic flush failed: {error}"
            ) from error
        # ``os.replace`` unlinks the previous inode at ``self._path`` and
        # renames the new temp file into its place; the existing
        # ``self._file`` handle still references the unlinked inode and
        # would read stale (empty) bytes on subsequent reads/writes.
        # Reopen the file handle so subsequent reads see the new file
        # and the eviction callback writes land at the right offset in
        # the post-rename file.
        try:
            self._file.close()
        except OSError:
            pass
        self._file = open(self._path, "r+b", buffering=0)  # noqa: SIM115
        # Clear dirty markers.
        self._pool.clear_dirty()

    @staticmethod
    def _fsync_path(path: str) -> None:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _evict_page_to_disk(self, page_id: int, payload: bytearray) -> None:
        """Write a single dirty page directly to the file on buffer eviction.

        The atomic full-file flush still happens in ``flush()``; this
        callback exists only so a dirty page survives eviction without
        waiting for the next full flush. Clean pages are skipped.
        """
        if self._closed:
            return
        if not self._pool.is_dirty(page_id):
            return
        try:
            self._file.seek(page_id * PAGE_SIZE)
            self._file.write(bytes(payload))
            self._file.flush()
            os.fsync(self._file.fileno())
        except OSError as error:
            raise StorageIOError(
                f"eviction flush of page {page_id} failed: {error}"
            ) from error

    # -- index registry operations (storage-level persistence) ------------

    def list_indexes(self) -> Tuple[_IndexRegistryEntry, ...]:
        return tuple(self._index_registry.values())

    def get_index(self, name: str) -> _IndexRegistryEntry:
        if name not in self._index_registry:
            raise UnknownIndexError(f"unknown index {name!r}")
        return self._index_registry[name]

    def register_index(
        self,
        *,
        name: str,
        table_name: str,
        column_name: str,
        column_type_token: int,
        root_index_metadata_page_id: int,
    ) -> _IndexRegistryEntry:
        if name in self._index_registry:
            raise DuplicateIndexError(
                f"register_index: index {name!r} already exists"
            )
        if table_name not in self._catalog:
            raise UnknownTableError(
                f"register_index: table {table_name!r} is not registered"
            )
        entry = _IndexRegistryEntry(
            name=name,
            table_name=table_name,
            column_name=column_name,
            column_type_token=column_type_token,
            root_index_metadata_page_id=root_index_metadata_page_id,
        )
        self._index_registry[name] = entry
        self._write_catalog_snapshot()
        return entry

    def drop_index(self, name: str) -> None:
        if name not in self._index_registry:
            raise UnknownIndexError(f"unknown index {name!r}")
        del self._index_registry[name]
        self._write_catalog_snapshot()

    # -- index page IO primitives -----------------------------------------

    def allocate_index_pages(self, n: int) -> Tuple[int, ...]:
        """Allocate ``n`` fresh pages and return their identifiers.

        Storage does NOT mark these pages as belonging to any index;
        the caller is responsible for setting the page-type byte when
        writing payloads via ``write_index_page``.
        """
        if n < 0:
            raise ValueError("n must be non-negative")
        return tuple(self._allocate_page() for _ in range(n))

    def release_index_pages(self, page_ids: Tuple[int, ...]) -> None:
        """Return ``page_ids`` to the storage free list."""
        for page_id in page_ids:
            self._release_page(page_id)

    def read_index_page(self, page_id: int) -> bytes:
        """Return an opaque copy of a single page's 4096-byte payload.

        When an active transaction is in progress, ``_pending_writes`` is
        consulted first so that pages modified by the transaction are
        read back to callers (read-your-own-writes) before any commit
        flush has happened.
        """
        pending = self.read_through_pending(page_id)
        if pending is not None:
            return bytes(pending)
        payload = self._get_page(page_id)
        return bytes(payload)

    def write_index_page(self, page_id: int, payload: bytes) -> None:
        """Persist an opaque 4096-byte payload to ``page_id``.

        When an active transaction is in progress, the write is routed
        through ``mark_dirty`` so that the page's bytes land in the
        transaction dirty buffer instead of mutating the on-disk cache.
        """
        if len(payload) != PAGE_SIZE:
            raise StorageIOError(
                f"index page payload is {len(payload)} bytes, "
                f"expected {PAGE_SIZE}"
            )
        if self._active_tx is not None:
            self.mark_dirty(page_id, payload)
            return
        self._pool.put(page_id, bytearray(payload), dirty=True)

    # -- transaction dirty buffer (WP06 Section 2) -----------------------

    def mark_dirty(self, page_id: int, page_bytes: bytes) -> None:
        """Record the latest 4 KB page bytes for ``page_id``.

        Inside an active transaction, the bytes are stored in
        ``_pending_writes``. The active transaction's
        ``page_dirtied`` set is a frozen snapshot, so callers that
        need the set of dirty pages must read
        ``set(self._pending_writes.keys())``. Outside an active
        transaction, the write goes straight to the page cache
        (the WP03 path) and ``_pending_writes`` is left untouched.
        """
        if not isinstance(page_bytes, (bytes, bytearray)):
            raise TypeError("page_bytes must be bytes")
        if len(page_bytes) != PAGE_SIZE:
            raise StorageIOError(
                f"mark_dirty: page_bytes is {len(page_bytes)} bytes, "
                f"expected {PAGE_SIZE}"
            )
        if self._active_tx is None:
            self._pool.put(page_id, bytearray(page_bytes), dirty=True)
            return
        self._pending_writes[page_id] = bytes(page_bytes)

    def read_through_pending(self, page_id: int) -> Optional[bytes]:
        """Return ``_pending_writes[page_id]`` if a tx is active, else ``None``.

        The caller is expected to fall back to ``self._get_page`` (the
        on-disk page cache) when this method returns ``None``.
        """
        if self._active_tx is None:
            return None
        return self._pending_writes.get(page_id)

    def clear_pending_writes(self, page_ids) -> None:
        """Remove the listed ``page_ids`` from ``_pending_writes``.

        The on-disk page cache is left untouched: this is used by
        ``TransactionManager.rollback`` to discard the transaction's
        in-memory writes without affecting the page cache, which will
        be re-populated by subsequent reads.
        """
        for page_id in page_ids:
            self._pending_writes.pop(page_id, None)
        # A rollback may move a table's tail page backward (an
        # aborted insert can leave an orphaned, just-allocated page),
        # so the cached tail is no longer trustworthy.
        self._tail_page_cache.clear()

    def clear_all_pending_writes(self) -> None:
        """Drop every entry from ``_pending_writes`` (used by recovery)."""
        self._pending_writes.clear()
        self._tail_page_cache.clear()

    # -- WAL (write-ahead log) primitives (WP06) --------------------------

    def _wal_path(self) -> str:
        """Return the on-disk path of the WAL companion file.

        The WAL lives alongside the database file as ``<path>.wal``.
        """
        return self._path + ".wal"

    def wal_exists(self) -> bool:
        """Return ``True`` when ``<db_path>.wal`` exists on disk.

        Used by ``TransactionManager.recover`` to skip the recovery
        pass when no WAL has ever been written (the common case for a
        fresh database or a database that has committed and truncated
        the WAL to zero bytes).
        """
        return os.path.exists(self._wal_path())

    def _next_lsn(self) -> int:
        """Return the LSN that the next ``wal_append`` will assign."""
        wal_path = self._wal_path()
        if not os.path.exists(wal_path):
            return 0
        size = os.path.getsize(wal_path)
        if size % PAGE_SIZE != 0:
            # Partial trailing frame; ``wal_iter_from`` already handles
            # truncation tolerance, so a fresh ``wal_append`` may be
            # unsafe. Treat this as a corrupt file: refuse to append.
            raise StorageIOError(
                f"WAL file {wal_path!r} has partial trailing frame "
                f"({size} bytes); cannot append safely"
            )
        return size // PAGE_SIZE

    def wal_append(self, record_bytes: bytes) -> int:
        """Append one WAL frame to ``<db_path>.wal`` and return its LSN.

        The method encodes ``record_bytes`` as a 4 KB frame (64-byte
        header + body + zero-padding), writes the frame to the WAL
        companion file, ``fsync``s the file, and returns the LSN. The
        first LSN returned for an empty WAL is ``0``; subsequent LSNs
        increase by exactly one per appended frame.

        Raises ``StorageIOError`` if the body exceeds 4032 bytes or the
        underlying write / fsync fails.
        """
        if self._closed:
            raise StorageIOError("storage is closed")
        if not isinstance(record_bytes, (bytes, bytearray)):
            raise TypeError("record_bytes must be bytes")
        body = bytes(record_bytes)
        if len(body) > WAL_FRAME_BODY_CAPACITY:
            raise StorageIOError(
                f"WAL record body is {len(body)} bytes, exceeds "
                f"frame capacity {WAL_FRAME_BODY_CAPACITY}"
            )
        lsn = self._next_lsn()
        prev_lsn = lsn - 1 if lsn > 0 else 0
        crc = zlib.crc32(body) & 0xFFFFFFFF
        header = _WAL_HEADER_STRUCT.pack(
            WAL_MAGIC,
            PAGE_SIZE,
            lsn,
            0,  # tx_id; the transaction manager sets this when it builds
                # the surrounding WALFrame. We record 0 because the
                # storage layer does not participate in transaction
                # state. The transaction manager can correlate records
                # to its own ``tx_id`` bookkeeping.
            prev_lsn,
            len(body),
            crc,
        )
        assert len(header) == WAL_FRAME_HEADER_SIZE, (
            f"WAL header is {len(header)} bytes, expected "
            f"{WAL_FRAME_HEADER_SIZE}"
        )
        padding = PAGE_SIZE - WAL_FRAME_HEADER_SIZE - len(body)
        frame = header + body + (b"\x00" * padding)
        assert len(frame) == PAGE_SIZE
        wal_path = self._wal_path()
        try:
            with open(wal_path, "ab") as fp:
                fp.write(frame)
                fp.flush()
                os.fsync(fp.fileno())
        except OSError as error:
            raise StorageIOError(
                f"wal_append failed: {error}"
            ) from error
        return lsn

    def wal_truncate(self, lsn: int) -> None:
        """Truncate ``<db_path>.wal`` to ``lsn * 4096`` bytes.

        After ``wal_truncate(0)`` the file is empty (0 bytes); after
        ``wal_truncate(n)`` for ``n > 0`` the file is exactly ``n * 4096``
        bytes long. The truncate is preceded by an ``fsync`` of the
        current length to ensure the file's prior state is durable
        before its size shrinks. If the WAL file does not exist, this
        is a no-op.
        """
        if self._closed:
            raise StorageIOError("storage is closed")
        if not isinstance(lsn, int) or isinstance(lsn, bool) or lsn < 0:
            raise ValueError("lsn must be a non-negative int")
        wal_path = self._wal_path()
        if not os.path.exists(wal_path):
            return
        target_size = lsn * PAGE_SIZE
        try:
            # fsync the existing file's current contents before truncate
            # so any prior append is durable.
            with open(wal_path, "r+b", buffering=0) as fp:
                fp.flush()
                os.fsync(fp.fileno())
        except OSError as error:
            raise StorageIOError(
                f"wal_truncate fsync failed: {error}"
            ) from error
        try:
            with open(wal_path, "r+b", buffering=0) as fp:
                fp.truncate(target_size)
                fp.flush()
                os.fsync(fp.fileno())
        except OSError as error:
            raise StorageIOError(
                f"wal_truncate failed: {error}"
            ) from error

    def wal_iter_from(self, lsn: int) -> Iterator[bytes]:
        """Yield every WAL frame's body bytes from LSN ``lsn`` onward.

        Frames are decoded in order; each yielded value is the body's
        raw bytes exactly as written via ``wal_append``. A truncated
        trailing partial frame is treated as end-of-file and does not
        raise. CRC-32 mismatches, bad magic bytes, or non-4096-aligned
        file lengths raise ``WALCorruptError``.
        """
        if self._closed:
            raise StorageIOError("storage is closed")
        if not isinstance(lsn, int) or isinstance(lsn, bool) or lsn < 0:
            raise ValueError("lsn must be a non-negative int")
        wal_path = self._wal_path()
        if not os.path.exists(wal_path):
            return
        file_size = os.path.getsize(wal_path)
        if file_size == 0:
            return
        if file_size % PAGE_SIZE != 0:
            # A truncated partial trailing frame is silently treated as
            # end-of-file (per spec §WAL iter persistence primitive).
            file_size -= file_size % PAGE_SIZE
        if file_size == 0:
            return
        start_offset = lsn * PAGE_SIZE
        if start_offset >= file_size:
            return
        try:
            with open(wal_path, "rb") as fp:
                fp.seek(start_offset)
                for _offset in range(start_offset, file_size, PAGE_SIZE):
                    frame = fp.read(PAGE_SIZE)
                    if len(frame) < PAGE_SIZE:
                        # Truncated trailing partial frame; stop cleanly.
                        return
                    header = frame[:WAL_FRAME_HEADER_SIZE]
                    body = frame[WAL_FRAME_HEADER_SIZE:]
                    magic, _page_size, _frame_lsn, _tx_id, _prev_lsn, body_length, body_crc32 = (
                        _WAL_HEADER_STRUCT.unpack(header)
                    )
                    if magic != WAL_MAGIC:
                        raise WALCorruptError(
                            f"WAL frame at offset {_offset} has bad magic "
                            f"{magic!r}; expected {WAL_MAGIC!r}"
                        )
                    if body_length > WAL_FRAME_BODY_CAPACITY:
                        raise WALCorruptError(
                            f"WAL frame at offset {_offset} declares "
                            f"body_length={body_length}, exceeds "
                            f"capacity {WAL_FRAME_BODY_CAPACITY}"
                        )
                    actual_crc = zlib.crc32(body[:body_length]) & 0xFFFFFFFF
                    if actual_crc != body_crc32:
                        raise WALCorruptError(
                            f"WAL frame at offset {_offset} CRC32 mismatch: "
                            f"got {body_crc32:#010x}, computed {actual_crc:#010x}"
                        )
                    yield bytes(body[:body_length])
        except OSError as error:
            raise StorageIOError(
                f"wal_iter_from read failed: {error}"
            ) from error

    # -- internal: page cache primitives ----------------------------------

    def _create_new_file(self) -> None:
        # Two pages: file header (page 0) + empty catalog root (page 1).
        # page 0: file header
        self._pool.put(FILE_HEADER_PAGE_ID, bytearray(PAGE_SIZE), dirty=True)
        # page 1: empty catalog root page
        catalog_root = bytearray(PAGE_SIZE)
        self._set_page_type(catalog_root, _PAGE_TYPE_CATALOG)
        self._pool.put(1, catalog_root, dirty=True)
        self._catalog_root_page_id = 1
        self._free_list_head = 0
        self._page_count = 2
        self._next_rowid = 1
        self._refresh_file_header()
        # Persist the initial file synchronously so the new file is
        # immediately usable.
        self.flush()

    def _load_existing_file(self) -> None:
        self._file.seek(0, os.SEEK_END)
        file_size = self._file.tell()
        if file_size < PAGE_SIZE:
            raise CorruptDatabaseError(
                f"file is {file_size} bytes, less than one page ({PAGE_SIZE})"
            )
        if file_size % PAGE_SIZE != 0:
            raise CorruptDatabaseError(
                f"file length {file_size} is not a multiple of page_size {PAGE_SIZE}"
            )
        self._file.seek(0)
        header_bytes = self._file.read(PAGE_SIZE)
        metadata = _parse_file_header(header_bytes)
        declared_count = metadata["page_count"]
        if file_size != declared_count * PAGE_SIZE:
            raise CorruptDatabaseError(
                f"file header declares {declared_count} pages, "
                f"but file holds {file_size // PAGE_SIZE} pages"
            )
        self._page_count = declared_count
        self._catalog_root_page_id = metadata["catalog_root_page_id"]
        self._free_list_head = metadata["free_list_head_page_id"]
        self._next_rowid = metadata["row_id_counter"]
        # Load all pages into the pool (FIFO eviction may drop some if the
        # file exceeds the buffer pool capacity).
        for page_id in range(self._page_count):
            self._file.seek(page_id * PAGE_SIZE)
            self._pool.put(
                page_id, bytearray(self._file.read(PAGE_SIZE)), dirty=False,
            )
        # Load catalog snapshot.
        if self._catalog_root_page_id == 0:
            self._catalog = {}
            self._index_registry = {}
        else:
            catalog_page = self._get_page(self._catalog_root_page_id)
            # Skip byte 0 (page-type tag); catalog snapshot follows.
            catalog_payload = bytes(catalog_page[1:PAGE_SIZE])
            entries = _decode_catalog_entries(catalog_payload)
            self._catalog = {entry.table_name: entry for entry in entries}
            self._tail_page_cache.clear()
            # Catalog section consumes 4 bytes (count) plus each entry;
            # the index-registry section (if present) immediately follows.
            # Older WP03/WP04 files have no IRID marker; treat them as
            # having an empty index registry (no migration, no version
            # bump).
            consumed = _catalog_section_length(catalog_payload)
            self._index_registry = {
                entry.name: entry
                for entry in _decode_index_registry(catalog_payload[consumed:])
            }

    def _refresh_file_header(self) -> None:
        header = bytearray(PAGE_SIZE)
        header[: _FILE_HEADER_STRUCT.size] = _build_file_header(
            self._page_count,
            self._catalog_root_page_id,
            self._free_list_head,
            self._next_rowid,
        )
        self._pool.put(FILE_HEADER_PAGE_ID, header, dirty=True)

    def _get_page(self, page_id: int) -> bytearray:
        # Transaction dirty buffer takes precedence: callers inside an
        # active transaction observe the latest in-memory bytes for any
        # page that has been marked dirty by ``mark_dirty``.
        pending = self.read_through_pending(page_id)
        if pending is not None:
            return bytearray(pending)
        payload = self._pool.get(page_id)
        if payload is not None:
            # Inside an active transaction, return a defensive copy so
            # mutations performed by ``append_row`` / ``update_row`` /
            # ``delete_row`` do not leak into the page cache. This
            # ensures rollback can leave ``_pool`` untouched and the
            # on-disk state stays authoritative for post-rollback reads.
            if self._active_tx is not None:
                return bytearray(payload)
            return payload
        # Cache miss: fetch from disk.
        try:
            self._file.seek(page_id * PAGE_SIZE)
            raw = self._file.read(PAGE_SIZE)
        except OSError as error:
            raise StorageIOError(
                f"failed to read page {page_id}: {error}"
            ) from error
        if len(raw) != PAGE_SIZE:
            raise StorageIOError(
                f"page {page_id} read returned {len(raw)} bytes, "
                f"expected {PAGE_SIZE}"
            )
        payload = bytearray(raw)
        self._pool.put(page_id, payload, dirty=False)
        return payload

    def _set_page_type(self, payload: bytearray, page_type: int) -> None:
        struct.pack_into("<B", payload, 0, page_type)

    # -- catalog operations -----------------------------------------------

    def list_tables(self) -> Tuple[str, ...]:
        return tuple(self._catalog)

    def has_table(self, name: str) -> bool:
        return name in self._catalog

    def get_table_specs(self, name: str) -> Tuple[Tuple[str, str], ...]:
        if name not in self._catalog:
            raise UnknownTableError(f"unknown table {name!r}")
        return self._catalog[name].schema_specs

    def get_table_row_count(self, name: str) -> int:
        if name not in self._catalog:
            raise UnknownTableError(f"unknown table {name!r}")
        return self._catalog[name].row_count

    def register_table(
        self,
        name: str,
        schema_specs: Tuple[Tuple[str, str], ...],
        max_text_bytes: Optional[int] = None,
    ) -> _CatalogEntry:
        """Allocate a first data page and add a catalog entry."""
        if name in self._catalog:
            raise UnknownTableError(
                f"register_table: table {name!r} already exists"
            )
        max_text = (
            max_text_bytes
            if max_text_bytes is not None
            else self.DEFAULT_MAX_TEXT_BYTES
        )
        if max_text < 0:
            raise ValueError("max_text_bytes must be non-negative")
        slot_size = _compute_slot_size(
            tuple(_ColumnSpec(name=n, type_name=t) for n, t in schema_specs),
            max_text,
        )
        # Allocate a fresh page id (1 if no other page beyond header + catalog root).
        new_page_id = self._allocate_page()
        payload, _slots = _new_data_page(
            new_page_id, table_id=self._stable_table_id(name), slot_size=slot_size,
        )
        self._pool.put(new_page_id, payload, dirty=True)
        entry = _CatalogEntry(
            table_name=name,
            schema_specs=schema_specs,
            first_data_page_id=new_page_id,
            row_count=0,
            next_rowid=1,
            slot_size=slot_size,
            max_text_bytes=max_text,
        )
        self._catalog[name] = entry
        self._write_catalog_snapshot()
        return entry

    def unregister_table(self, name: str) -> None:
        if name not in self._catalog:
            raise UnknownTableError(f"unknown table {name!r}")
        entry = self._catalog[name]
        page_id = entry.first_data_page_id
        while page_id != NO_NEXT_PAGE:
            current = self._get_page(page_id)
            # Mark all slots as free (they will be released as a single
            # contiguous run). We release the whole chain to the free list.
            next_id = _PAGE_HEADER_STRUCT.unpack_from(current, 0)[3]
            self._release_page(page_id)
            page_id = next_id
        del self._catalog[name]
        self._tail_page_cache.pop(name, None)
        self._write_catalog_snapshot()

    def _stable_table_id(self, name: str) -> int:
        # Use a stable, non-zero 32-bit hash for the table id stored in
        # the page header. The id is purely advisory in the page header
        # and never used as a uniqueness key.
        return (hash(name) & 0x7FFFFFFF) or 1

    def _write_catalog_snapshot(self) -> None:
        entries = tuple(
            sorted(self._catalog.values(), key=lambda e: e.table_name)
        )
        encoded_catalog = _encode_catalog_entries(entries)
        registry_entries = tuple(
            sorted(self._index_registry.values(), key=lambda e: e.name)
        )
        encoded_registry = _encode_index_registry(registry_entries)
        # Section layout: page-type byte | catalog section | index-registry section.
        total = 1 + len(encoded_catalog) + len(encoded_registry)
        if total > PAGE_SIZE:
            raise StorageIOError(
                f"catalog snapshot is {total} bytes (catalog "
                f"{len(encoded_catalog)} + registry {len(encoded_registry)}), "
                f"exceeds {PAGE_SIZE}"
            )
        page = bytearray(PAGE_SIZE)
        page[0] = _PAGE_TYPE_CATALOG
        page[1 : 1 + len(encoded_catalog)] = encoded_catalog
        page[
            1 + len(encoded_catalog) : 1 + len(encoded_catalog) + len(encoded_registry)
        ] = encoded_registry
        # Reuse catalog root page id (1 by default); if that page's
        # contents grew, allocate a new page and update the header.
        if self._catalog_root_page_id == 0:
            self._catalog_root_page_id = self._allocate_page()
        self._pool.put(self._catalog_root_page_id, page, dirty=True)
        self._refresh_file_header()

    def _allocate_page(self) -> int:
        # Pop from free list if available, otherwise extend the file.
        if self._free_list_head != 0:
            page_id = self._free_list_head
            payload = self._pool.get(page_id)
            if payload is None:
                # Re-read from disk; for now this branch is unused.
                raise StorageIOError(
                    f"free list head {page_id} not in cache"
                )
            self._pool.unmark_dirty(page_id)
            next_free = struct.unpack_from("<I", payload, 7)[0]
            self._free_list_head = next_free
            self._page_count = max(self._page_count, page_id + 1)
            return page_id
        new_id = self._page_count
        self._page_count += 1
        return new_id

    def _release_page(self, page_id: int) -> None:
        pending = self.read_through_pending(page_id)
        if pending is not None:
            payload = bytearray(pending)
        else:
            payload = self._pool.get(page_id)
            if payload is None:
                payload = bytearray(PAGE_SIZE)
        # Convert the page into a free page and link it.
        self._set_page_type(payload, _PAGE_TYPE_FREE)
        struct.pack_into("<I", payload, 7, self._free_list_head)
        self.mark_dirty(page_id, bytes(payload))
        self._free_list_head = page_id

    # -- row operations ---------------------------------------------------

    def append_row(
        self,
        table_name: str,
        row_bytes: bytes,
    ) -> int:
        if table_name not in self._catalog:
            raise UnknownTableError(f"unknown table {table_name!r}")
        entry = self._catalog[table_name]
        if len(row_bytes) > entry.slot_size:
            raise RowTooLargeError(
                f"row is {len(row_bytes)} bytes, slot capacity is "
                f"{entry.slot_size} bytes for table {table_name!r}"
            )
        # Walk the data-page chain to the last page; if it has a free
        # slot, use it; otherwise allocate a new page and link it. A
        # cached tail page lets us skip the walk on the hot bulk-insert
        # path; we still follow any ``next`` pointers past the cached
        # page defensively so a stale-but-not-yet-tail entry self-heals.
        cached_tail = self._tail_page_cache.get(table_name)
        if cached_tail is not None:
            last_id = cached_tail
            current_id = _PAGE_HEADER_STRUCT.unpack_from(
                self._get_page(last_id), 0
            )[3]
            while current_id != NO_NEXT_PAGE:
                last_id = current_id
                current_id = _PAGE_HEADER_STRUCT.unpack_from(
                    self._get_page(current_id), 0
                )[3]
        else:
            current_id = entry.first_data_page_id
            last_id = current_id
            while current_id != NO_NEXT_PAGE:
                current_id = _PAGE_HEADER_STRUCT.unpack_from(
                    self._get_page(current_id), 0
                )[3]
                if current_id != NO_NEXT_PAGE:
                    last_id = current_id
        # ``last_id`` is the last page in the chain.
        if last_id == NO_NEXT_PAGE:
            raise StorageIOError(
                f"table {table_name!r} has no data pages"
            )
        payload = self._get_page(last_id)
        free_offset, slots = _read_slot_directory(payload)
        slot_index = _allocate_slot(slots, free_offset, entry.slot_size)
        if slot_index is None:
            new_id = self._allocate_page()
            new_payload, new_slots = _new_data_page(
                new_id, table_id=self._stable_table_id(table_name),
                slot_size=entry.slot_size,
            )
            _set_page_next(payload, new_id)
            self.mark_dirty(last_id, bytes(payload))
            payload = new_payload
            slots = new_slots
            last_id = new_id
            slot_index = _allocate_slot(slots, free_offset, entry.slot_size)
        slot = slots[slot_index]
        assigned_rowid = entry.next_rowid
        # Write the row bytes into the slot. The row payload's rowid
        # field is left as the caller's placeholder; the assigned rowid
        # is tracked in the slot directory instead.
        row_bytes_mutable = bytes(row_bytes)
        payload[slot.offset : slot.offset + len(row_bytes_mutable)] = (
            row_bytes_mutable
        )
        slot.length = len(row_bytes_mutable)
        slot.rowid = assigned_rowid
        _write_slot_directory(payload, free_offset, slots)
        self.mark_dirty(last_id, bytes(payload))
        # Remember the tail page so the next append skips the chain walk.
        self._tail_page_cache[table_name] = last_id
        # Update catalog entry: row_count += 1, next_rowid += 1
        new_entry = _CatalogEntry(
            table_name=entry.table_name,
            schema_specs=entry.schema_specs,
            first_data_page_id=entry.first_data_page_id,
            row_count=entry.row_count + 1,
            next_rowid=entry.next_rowid + 1,
            slot_size=entry.slot_size,
            max_text_bytes=entry.max_text_bytes,
        )
        self._catalog[table_name] = new_entry
        self._write_catalog_snapshot()
        return assigned_rowid

    def update_row(
        self,
        table_name: str,
        rowid: int,
        row_bytes: bytes,
    ) -> None:
        if table_name not in self._catalog:
            raise UnknownTableError(f"unknown table {table_name!r}")
        entry = self._catalog[table_name]
        if len(row_bytes) > entry.slot_size:
            raise RowTooLargeError(
                f"row is {len(row_bytes)} bytes, slot capacity is "
                f"{entry.slot_size} bytes for table {table_name!r}"
            )
        page_id = self._find_row_page(table_name, rowid)
        payload = self._get_page(page_id)
        free_offset, slots = _read_slot_directory(payload)
        for slot in slots:
            if (not slot.free) and slot.rowid == rowid:
                payload[slot.offset : slot.offset + len(row_bytes)] = row_bytes
                slot.length = len(row_bytes)
                _write_slot_directory(payload, free_offset, slots)
                self.mark_dirty(page_id, bytes(payload))
                return
        raise UnknownRowError(
            f"row id {rowid} not found in table {table_name!r}"
        )

    def delete_row(self, table_name: str, rowid: int) -> None:
        if table_name not in self._catalog:
            raise UnknownTableError(f"unknown table {table_name!r}")
        page_id = self._find_row_page(table_name, rowid)
        payload = self._get_page(page_id)
        free_offset, slots = _read_slot_directory(payload)
        for slot in slots:
            if (not slot.free) and slot.rowid == rowid:
                slot.free = True
                slot.rowid = None
                _write_slot_directory(payload, free_offset, slots)
                self.mark_dirty(page_id, bytes(payload))
                entry = self._catalog[table_name]
                new_entry = _CatalogEntry(
                    table_name=entry.table_name,
                    schema_specs=entry.schema_specs,
                    first_data_page_id=entry.first_data_page_id,
                    row_count=max(0, entry.row_count - 1),
                    next_rowid=entry.next_rowid,
                    slot_size=entry.slot_size,
                    max_text_bytes=entry.max_text_bytes,
                )
                self._catalog[table_name] = new_entry
                self._write_catalog_snapshot()
                return
        raise UnknownRowError(
            f"row id {rowid} not found in table {table_name!r}"
        )

    def read_row(self, table_name: str, rowid: int) -> bytes:
        """Return the row bytes for a single ``rowid`` (single-point path).

        Used by the executor's index-accelerated access path after a
        B-tree lookup yields candidate rowids. Raises
        ``UnknownRowError`` when the rowid is absent from the table.
        """
        if table_name not in self._catalog:
            raise UnknownTableError(f"unknown table {table_name!r}")
        page_id = self._find_row_page(table_name, rowid)
        payload = self._get_page(page_id)
        _, slots = _read_slot_directory(payload)
        for slot in slots:
            if (not slot.free) and slot.rowid == rowid:
                return bytes(
                    payload[slot.offset : slot.offset + slot.length]
                )
        raise UnknownRowError(
            f"row id {rowid} not found in table {table_name!r}"
        )

    def iter_rows(self, table_name: str) -> Iterator[Tuple[int, bytes]]:
        if table_name not in self._catalog:
            raise UnknownTableError(f"unknown table {table_name!r}")
        entry = self._catalog[table_name]
        page_id = entry.first_data_page_id
        while page_id != NO_NEXT_PAGE:
            payload = self._get_page(page_id)
            _, slots = _read_slot_directory(payload)
            for slot in slots:
                if slot.free:
                    continue
                if slot.rowid is None:
                    continue
                yield (
                    slot.rowid,
                    bytes(payload[slot.offset : slot.offset + slot.length]),
                )
            next_id = _PAGE_HEADER_STRUCT.unpack_from(payload, 0)[3]
            page_id = next_id

    def _find_row_page(self, table_name: str, rowid: int) -> int:
        entry = self._catalog[table_name]
        page_id = entry.first_data_page_id
        while page_id != NO_NEXT_PAGE:
            payload = self._get_page(page_id)
            _, slots = _read_slot_directory(payload)
            for slot in slots:
                if (not slot.free) and slot.rowid == rowid:
                    return page_id
            next_id = _PAGE_HEADER_STRUCT.unpack_from(payload, 0)[3]
            page_id = next_id
        raise UnknownRowError(
            f"row id {rowid} not found in table {table_name!r}"
        )
