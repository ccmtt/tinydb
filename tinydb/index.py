"""index: index structures and access boundary.

The index boundary owns a single-column B-tree data structure plus the
runtime-injected ``_IndexPageIO`` protocol that abstracts over storage
page reads and writes. It implements ``search`` / ``range`` / ``insert``
/ ``delete`` / ``build`` / ``drop`` against opaque page bytes, exposed
to the executor through the ``Index`` class.

The boundary does not parse SQL, does not consult the parser, catalog,
executor, transaction, cli, database, or the package root. The only
allowed module-level imports are from ``__future__``, ``dataclasses``,
``enum``, ``struct``, ``typing``, and the Python standard library.

The internal exceptions ``IndexMaintenanceError`` and
``IndexNotFoundError`` are reachable only through this module; they
inherit from ``Exception`` only (never from any public ``TinyDBError``
subclass) and are translated to the public ``ConstraintError`` category
by the ``Database`` composition root.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Protocol, Tuple


# ---------------------------------------------------------------------------
# Internal exceptions (not part of the public tinydb API surface)
# ---------------------------------------------------------------------------


class IndexMaintenanceError(Exception):
    """Raised when a B-tree operation cannot complete due to page IO
    failure, partial-write recovery, or other structural error.

    Inherits from ``Exception`` only; never from any public
    ``TinyDBError`` subclass. Translated to ``ConstraintError`` by the
    ``Database`` composition root.
    """


class IndexNotFoundError(Exception):
    """Raised when an operation references a missing index metadata
    page or root page identifier.

    Inherits from ``Exception`` only. Translated to ``ConstraintError``
    by the ``Database`` composition root.
    """


# ---------------------------------------------------------------------------
# Immutable value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexKey:
    """A single-column index key.

    Holds one of: ``int``, ``float``, ``str``, ``bool``. ``None`` keys
    are silently skipped at insertion time and never compared.
    """

    value: Any  # int | float | str | bool (None is out-of-band)


@dataclass(frozen=True)
class IndexEntry:
    """A (key, rowid) pair stored in the B-tree."""

    key: IndexKey
    rowid: int


# ---------------------------------------------------------------------------
# Page IO Protocol (duck-typed contract; runtime-injected)
# ---------------------------------------------------------------------------


class _IndexPageIO(Protocol):
    """The contract that ``tinydb.storage.Storage`` satisfies.

    Storage reads and writes opaque 4096-byte pages without parsing
    index slots, key bytes, or child pointers. The ``Index`` class
    holds a reference to an object that provides these four methods;
    it never imports ``tinydb.storage`` directly.
    """

    def read_index_page(self, page_id: int) -> bytes: ...

    def write_index_page(
        self, page_id: int, payload: bytes,
    ) -> None: ...

    def allocate_index_pages(self, n: int) -> Tuple[int, ...]: ...

    def release_index_pages(self, page_ids: Tuple[int, ...]) -> None: ...


# ---------------------------------------------------------------------------
# Key sort encoding and comparison (per design Decision 2)
# ---------------------------------------------------------------------------


_KEY_BYTES_INT = 8
_KEY_BYTES_FLOAT = 8
_KEY_BYTES_BOOL = 8
_KEY_BYTES_TEXT = 32

_STRUCT_BE_I64 = struct.Struct(">q")
_STRUCT_BE_F64 = struct.Struct(">d")


def _encode_key(value: Any, column_type: str) -> bytes:
    """Encode one index key per design Decision 2.

    ``column_type`` is one of the strings ``"INT"``, ``"FLOAT"``,
    ``"BOOL"``, ``"TEXT"``. ``None`` keys are out-of-band; this helper
    does NOT validate the value's Python type — the caller is
    responsible for type compatibility (the executor's row evaluation
    already enforces it).
    """
    if column_type == "INT":
        return _STRUCT_BE_I64.pack(int(value))
    if column_type == "FLOAT":
        return _STRUCT_BE_F64.pack(float(value))
    if column_type == "BOOL":
        flag = b"\x01" if bool(value) else b"\x00"
        return flag + b"\x00" * (_KEY_BYTES_BOOL - 1)
    if column_type == "TEXT":
        encoded = str(value).encode("utf-8")
        if len(encoded) >= _KEY_BYTES_TEXT:
            return encoded[:_KEY_BYTES_TEXT]
        return encoded + b"\x00" * (_KEY_BYTES_TEXT - len(encoded))
    raise ValueError(
        f"unsupported column_type for _encode_key: {column_type!r}"
    )


def _compare_bytes(left: bytes, right: bytes, key_type: str) -> int:
    """Compare two encoded keys; return ``-1`` / ``0`` / ``+1``.

    ``left`` and ``right`` MUST be the same length and use the same
    encoding scheme. ``None`` keys are out-of-band and never reach
    this helper.

    IEEE 754 double bit patterns require special handling because
    sign-extended unsigned byte comparison flips negative numbers to
    be greater than positive ones — we must inspect the sign bit and
    invert the order whenever the signs differ.
    """
    if key_type == "FLOAT":
        left_negative = bool(left[0] & 0x80)
        right_negative = bool(right[0] & 0x80)
        if left_negative and not right_negative:
            return -1
        if not left_negative and right_negative:
            return 1
        # Same sign: unsigned compare works for positives, but for
        # negatives the order is inverted (because the byte pattern
        # grows as the magnitude grows while the actual value shrinks).
        if left_negative:
            if left == right:
                return 0
            return -1 if left > right else 1
        if left == right:
            return 0
        return -1 if left < right else 1
    if left == right:
        return 0
    if left < right:
        return -1
    return 1


# ---------------------------------------------------------------------------
# B-tree constants and page types (per design Decision 1)
# ---------------------------------------------------------------------------


PAGE_SIZE: int = 4096
BTREE_ORDER: int = 32
MAX_KEYS_PER_NODE: int = BTREE_ORDER - 1   # 31
MIN_KEYS_PER_NODE: int = (MAX_KEYS_PER_NODE + 1) // 2  # 16
MAX_CHILDREN_PER_NODE: int = BTREE_ORDER   # 32

NO_NEXT_PAGE: int = 0xFFFFFFFF  # sentinel for "no next leaf / no child"

# Page-type ids must match ``tinydb.storage`` constants.
_PAGE_TYPE_INDEX_LEAF = 5
_PAGE_TYPE_INDEX_INTERNAL = 4
_PAGE_TYPE_INDEX_METADATA = 6

# Leaf slot layout: key (key_size bytes) | rowid (u64) | deleted_flag (u8)
_LEAF_SLOT_OVERHEAD = 9  # 8 rowid + 1 deleted flag

# Internal layout: keys at byte 32, children at byte 32 + MAX_KEYS_PER_NODE * key_size.
_INTERNAL_KEYS_OFFSET = 32
_INTERNAL_CHILDREN_OFFSET = (
    _INTERNAL_KEYS_OFFSET + MAX_KEYS_PER_NODE * _KEY_BYTES_TEXT  # worst case
)


_COLUMN_TYPE_KEY_SIZE = {
    "INT": _KEY_BYTES_INT,
    "FLOAT": _KEY_BYTES_FLOAT,
    "BOOL": _KEY_BYTES_BOOL,
    "TEXT": _KEY_BYTES_TEXT,
}

_COLUMN_TYPE_TOKEN = {
    "INT": 0,
    "FLOAT": 1,
    "BOOL": 2,
    "TEXT": 3,
}

_TOKEN_TO_COLUMN_TYPE = {token: name for name, token in _COLUMN_TYPE_TOKEN.items()}


# ---------------------------------------------------------------------------
# Index metadata page encoding (mirrors storage layout per design Decision 3)
# ---------------------------------------------------------------------------
#
# The index module owns the metadata page layout internally so it does
# not need to import ``tinydb.storage``. The layout mirrors storage's
# INDEX_METADATA_PAGE: index_name (32B) + table_name (32B) + column_name
# (32B) + column_type_token (1B) + tree_height (u16) + first_leaf_page_id
# (u32) + root_leaf_or_internal_page_id (u32) + next_metadata_page_id
# (u32) + metadata_entry_count (u16) = 113 bytes after the standard
# 19-byte page header. Standard storage page header: type (u8) +
# flags (u16) + reserved (u32 + u32) + slot_count (u16) +
# free_space_offset (u16) + page_lsn (u32) = 19 bytes.

_INDEX_METADATA_NAME_LIMIT = 32
_INDEX_METADATA_HEADER_BYTES = 19
_INDEX_METADATA_AREA_END = _INDEX_METADATA_HEADER_BYTES + (
    3 * _INDEX_METADATA_NAME_LIMIT
    + 1
    + 2
    + 4
    + 4
    + 4
    + 2
)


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
    if len(index_name) > _INDEX_METADATA_NAME_LIMIT:
        raise ValueError("index_name exceeds 32 bytes")
    if len(table_name) > _INDEX_METADATA_NAME_LIMIT:
        raise ValueError("table_name exceeds 32 bytes")
    if len(column_name) > _INDEX_METADATA_NAME_LIMIT:
        raise ValueError("column_name exceeds 32 bytes")
    payload = bytearray(PAGE_SIZE)
    struct.pack_into(
        "<BHIIHHI", payload, 0,
        _PAGE_TYPE_INDEX_METADATA,
        0, 0, 0,
        0,
        _INDEX_METADATA_AREA_END,
        0,
    )
    payload[_INDEX_METADATA_HEADER_BYTES:_INDEX_METADATA_HEADER_BYTES + 32] = (
        (index_name + b"\x00" * 32)[:32]
    )
    payload[_INDEX_METADATA_HEADER_BYTES + 32:_INDEX_METADATA_HEADER_BYTES + 64] = (
        (table_name + b"\x00" * 32)[:32]
    )
    payload[_INDEX_METADATA_HEADER_BYTES + 64:_INDEX_METADATA_HEADER_BYTES + 96] = (
        (column_name + b"\x00" * 32)[:32]
    )
    base = _INDEX_METADATA_HEADER_BYTES + 96
    payload[base] = column_type_token & 0xFF
    struct.pack_into("<H", payload, base + 1, tree_height)
    struct.pack_into("<I", payload, base + 3, first_leaf_page_id)
    struct.pack_into(
        "<I", payload, base + 7, root_leaf_or_internal_page_id,
    )
    struct.pack_into(
        "<I", payload, base + 11, next_metadata_page_id,
    )
    struct.pack_into("<H", payload, base + 15, metadata_entry_count)
    return bytes(payload)


def _decode_index_metadata_page(payload: bytes):
    if len(payload) != PAGE_SIZE:
        raise ValueError(
            f"index metadata page is {len(payload)} bytes, expected {PAGE_SIZE}"
        )
    page_type = payload[0]
    if page_type != _PAGE_TYPE_INDEX_METADATA:
        raise ValueError(
            f"index metadata page has wrong page_type byte: {page_type}"
        )
    base = _INDEX_METADATA_HEADER_BYTES
    index_name = payload[base:base + 32].rstrip(b"\x00")
    table_name = payload[base + 32:base + 64].rstrip(b"\x00")
    column_name = payload[base + 64:base + 96].rstrip(b"\x00")
    column_type_token = payload[base + 96]
    (tree_height,) = struct.unpack_from("<H", payload, base + 97)
    (first_leaf_page_id,) = struct.unpack_from("<I", payload, base + 99)
    (root_leaf_or_internal_page_id,) = struct.unpack_from(
        "<I", payload, base + 103,
    )
    (next_metadata_page_id,) = struct.unpack_from(
        "<I", payload, base + 107,
    )
    (metadata_entry_count,) = struct.unpack_from(
        "<H", payload, base + 111,
    )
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


# ---------------------------------------------------------------------------
# In-memory node representations
# ---------------------------------------------------------------------------


@dataclass
class _LeafNode:
    """In-memory representation of an INDEX_LEAF page."""

    next_leaf_page_id: int = NO_NEXT_PAGE
    key_count: int = 0
    column_type_token: int = 0
    key_size: int = 8
    # slots is a list of (key_bytes, rowid, deleted_flag) tuples, sorted
    # ascending by key_bytes. ``deleted_flag`` is True when the slot
    # has been logically removed (and may be physically reclaimed by
    # rebalance/merge).
    slots: List[Tuple[bytes, int, bool]] = field(default_factory=list)


@dataclass
class _InternalNode:
    """In-memory representation of an INDEX_INTERNAL page.

    ``keys[i]`` is the separator between ``children[i]`` and
    ``children[i + 1]``. ``len(children) == key_count + 1``.
    """

    key_count: int = 0
    column_type_token: int = 0
    key_size: int = 8
    keys: List[bytes] = field(default_factory=list)
    children: List[int] = field(default_factory=list)  # page ids


# ---------------------------------------------------------------------------
# Page encode / decode helpers
# ---------------------------------------------------------------------------


def _encode_leaf_page(node: _LeafNode) -> bytes:
    payload = bytearray(PAGE_SIZE)
    # Standard 19-byte header.
    struct.pack_into(
        "<BHIIHHI", payload, 0,
        _PAGE_TYPE_INDEX_LEAF,  # type
        0,  # flags
        0,  # reserved
        node.next_leaf_page_id & 0xFFFFFFFF,
        node.key_count & 0xFFFF,
        PAGE_SIZE,
        0,  # page_lsn
    )
    # Extended header at byte 19.
    payload[19] = node.column_type_token & 0xFF
    payload[20] = node.key_size & 0xFF
    # Slot array at byte 32.
    slot_stride = node.key_size + _LEAF_SLOT_OVERHEAD
    for index, (key_bytes, rowid, deleted) in enumerate(node.slots[:MAX_KEYS_PER_NODE]):
        slot_offset = 32 + index * slot_stride
        payload[slot_offset:slot_offset + node.key_size] = key_bytes
        struct.pack_into("<Q", payload, slot_offset + node.key_size, rowid)
        payload[slot_offset + node.key_size + 8] = 1 if deleted else 0
    return bytes(payload)


def _decode_leaf_page(payload: bytes) -> _LeafNode:
    _, _, _, next_leaf, key_count, _, _ = struct.unpack_from(
        "<BHIIHHI", payload, 0,
    )
    column_type_token = payload[19]
    key_size = payload[20]
    slots: List[Tuple[bytes, int, bool]] = []
    slot_stride = key_size + _LEAF_SLOT_OVERHEAD
    for index in range(key_count):
        slot_offset = 32 + index * slot_stride
        key_bytes = bytes(payload[slot_offset:slot_offset + key_size])
        rowid = struct.unpack_from("<Q", payload, slot_offset + key_size)[0]
        deleted = payload[slot_offset + key_size + 8] != 0
        slots.append((key_bytes, rowid, deleted))
    return _LeafNode(
        next_leaf_page_id=next_leaf,
        key_count=key_count,
        column_type_token=column_type_token,
        key_size=key_size,
        slots=slots,
    )


def _encode_internal_page(node: _InternalNode) -> bytes:
    payload = bytearray(PAGE_SIZE)
    struct.pack_into(
        "<BHIIHHI", payload, 0,
        _PAGE_TYPE_INDEX_INTERNAL,
        0, 0, 0,
        node.key_count & 0xFFFF,
        PAGE_SIZE,
        0,
    )
    payload[19] = node.column_type_token & 0xFF
    payload[20] = node.key_size & 0xFF
    # Keys at byte 32 (each entry is exactly ``key_size`` bytes).
    keys_offset = 32
    for index, key_bytes in enumerate(node.keys[:MAX_KEYS_PER_NODE]):
        payload[
            keys_offset + index * node.key_size :
            keys_offset + (index + 1) * node.key_size
        ] = key_bytes
    # Children at byte 32 + MAX_KEYS_PER_NODE * key_size. For non-TEXT
    # indexes the children area is at a higher offset, but the worst-
    # case (TEXT) offset is reserved here for layout stability.
    children_offset = 32 + MAX_KEYS_PER_NODE * node.key_size
    for index, child_page_id in enumerate(node.children[:MAX_CHILDREN_PER_NODE]):
        struct.pack_into(
            "<I", payload, children_offset + index * 4, child_page_id & 0xFFFFFFFF,
        )
    return bytes(payload)


def _decode_internal_page(payload: bytes) -> _InternalNode:
    _, _, _, _, key_count, _, _ = struct.unpack_from(
        "<BHIIHHI", payload, 0,
    )
    column_type_token = payload[19]
    key_size = payload[20]
    keys: List[bytes] = []
    keys_offset = 32
    for index in range(key_count):
        key_bytes = bytes(
            payload[
                keys_offset + index * key_size :
                keys_offset + (index + 1) * key_size
            ]
        )
        keys.append(key_bytes)
    children_offset = 32 + MAX_KEYS_PER_NODE * key_size
    children: List[int] = []
    for index in range(key_count + 1):
        child_page_id = struct.unpack_from(
            "<I", payload, children_offset + index * 4,
        )[0]
        children.append(child_page_id)
    return _InternalNode(
        key_count=key_count,
        column_type_token=column_type_token,
        key_size=key_size,
        keys=keys,
        children=children,
    )


# ---------------------------------------------------------------------------
# Index class: B-tree algorithms over _IndexPageIO
# ---------------------------------------------------------------------------


@dataclass
class _SplitResult:
    """Result of splitting one node: a (left, right, separator_key) triple."""

    left_page_id: int
    right_page_id: int
    separator_key: bytes


@dataclass
class _MetadataSnapshot:
    column_name: str
    table_name: str
    index_name: str
    column_type_token: int
    tree_height: int
    first_leaf_page_id: int
    root_leaf_or_internal_page_id: int
    next_metadata_page_id: int
    metadata_entry_count: int


class Index:
    """A single-column B-tree index backed by an ``_IndexPageIO`` page source.

    The index holds a metadata page identifier plus a reference to a
    duck-typed page IO implementation. All page reads and writes go
    through ``self._page_io``; the index never imports
    ``tinydb.storage`` directly.
    """

    _REBALANCE_THRESHOLD_RATIO = 0.5  # delete-side threshold

    def __init__(
        self,
        *,
        index_definition: Any,  # catalog.IndexDefinition (duck-typed)
        metadata_page_id: int,
        page_io: _IndexPageIO,
    ) -> None:
        self._index_definition = index_definition
        self._metadata_page_id = metadata_page_id
        self._page_io = page_io
        # Resolve column_type + token from whichever attribute is set.
        if hasattr(index_definition, "column_type_token"):
            token = index_definition.column_type_token
            self._column_type = _TOKEN_TO_COLUMN_TYPE[token]
        else:
            column_type = index_definition.column_type
            self._column_type = column_type.name
            token = _COLUMN_TYPE_TOKEN[self._column_type]
        self._column_type_token = token
        self._key_size = _COLUMN_TYPE_KEY_SIZE[self._column_type]

    # -- metadata ----------------------------------------------------------

    def _read_metadata(self) -> _MetadataSnapshot:
        payload = self._page_io.read_index_page(self._metadata_page_id)
        decoded = _decode_index_metadata_page(payload)
        return _MetadataSnapshot(
            column_name=decoded["column_name"].decode("utf-8"),
            table_name=decoded["table_name"].decode("utf-8"),
            index_name=decoded["index_name"].decode("utf-8"),
            column_type_token=decoded["column_type_token"],
            tree_height=decoded["tree_height"],
            first_leaf_page_id=decoded["first_leaf_page_id"],
            root_leaf_or_internal_page_id=decoded[
                "root_leaf_or_internal_page_id"
            ],
            next_metadata_page_id=decoded["next_metadata_page_id"],
            metadata_entry_count=decoded["metadata_entry_count"],
        )

    def _write_metadata(
        self,
        *,
        tree_height: int,
        first_leaf_page_id: int,
        root_page_id: int,
    ) -> None:
        meta = self._read_metadata()
        payload = _encode_index_metadata_page(
            index_name=meta.index_name.encode("utf-8"),
            table_name=meta.table_name.encode("utf-8"),
            column_name=meta.column_name.encode("utf-8"),
            column_type_token=meta.column_type_token,
            tree_height=tree_height,
            first_leaf_page_id=first_leaf_page_id,
            root_leaf_or_internal_page_id=root_page_id,
            next_metadata_page_id=meta.next_metadata_page_id,
            metadata_entry_count=meta.metadata_entry_count,
        )
        self._page_io.write_index_page(self._metadata_page_id, payload)

    # -- low-level node IO -------------------------------------------------

    def _read_leaf(self, page_id: int) -> _LeafNode:
        payload = self._page_io.read_index_page(page_id)
        return _decode_leaf_page(payload)

    def _write_leaf(self, page_id: int, node: _LeafNode) -> None:
        self._page_io.write_index_page(page_id, _encode_leaf_page(node))

    def _read_internal(self, page_id: int) -> _InternalNode:
        payload = self._page_io.read_index_page(page_id)
        return _decode_internal_page(payload)

    def _write_internal(self, page_id: int, node: _InternalNode) -> None:
        self._page_io.write_index_page(page_id, _encode_internal_page(node))

    # -- public introspection ----------------------------------------------

    def root_page_id(self) -> int:
        return self._read_metadata().root_leaf_or_internal_page_id

    def tree_height(self) -> int:
        return self._read_metadata().tree_height

    def column_type(self) -> str:
        return self._column_type

    def metadata_page_id(self) -> int:
        """Return the INDEX_METADATA page identifier for this index.

        Useful for the executor, which needs to update the persisted
        ``IndexDefinition`` after ``Index.build`` writes its root.
        """
        return self._metadata_page_id

    # -- search -------------------------------------------------------------

    def search(self, key: Any) -> Tuple[int, ...]:
        """Return every live ``rowid`` whose encoded key equals ``key``."""
        if key is None:
            return ()
        encoded_key = _encode_key(key, self._column_type)
        metadata = self._read_metadata()
        if metadata.tree_height == 0 or metadata.root_leaf_or_internal_page_id == 0:
            return ()
        page_id = metadata.root_leaf_or_internal_page_id
        # Descend to the responsible leaf.
        for _ in range(metadata.tree_height - 1):
            try:
                internal = self._read_internal(page_id)
            except Exception as error:
                raise IndexMaintenanceError(
                    f"failed to read internal page {page_id}: {error}"
                ) from error
            page_id = self._descend(internal, encoded_key)
        # Page ``page_id`` is now a leaf.
        try:
            leaf = self._read_leaf(page_id)
        except Exception as error:
            raise IndexMaintenanceError(
                f"failed to read leaf page {page_id}: {error}"
            ) from error
        return self._collect_equals(leaf, encoded_key)

    @staticmethod
    def _descend(node: _InternalNode, encoded_key: bytes) -> int:
        # Find the rightmost child whose key < encoded_key.
        for index, key in enumerate(node.keys):
            if _compare_bytes(encoded_key, key, _TOKEN_TO_COLUMN_TYPE[node.column_type_token]) < 0:
                return node.children[index]
        return node.children[-1]

    @staticmethod
    def _collect_equals(leaf: _LeafNode, encoded_key: bytes) -> Tuple[int, ...]:
        result: List[int] = []
        for key_bytes, rowid, deleted in leaf.slots:
            if deleted:
                continue
            if key_bytes == encoded_key:
                result.append(rowid)
        return tuple(result)

    # -- range --------------------------------------------------------------

    def range(
        self,
        lo: Any,
        hi: Any,
        inclusive_lo: bool,
        inclusive_hi: bool,
    ) -> Tuple[int, ...]:
        """Return live rowids in the half-open / closed range ``[lo, hi]``."""
        if lo is None or hi is None:
            return ()
        metadata = self._read_metadata()
        if metadata.tree_height == 0 or metadata.first_leaf_page_id == 0:
            return ()
        encoded_lo = _encode_key(lo, self._column_type)
        encoded_hi = _encode_key(hi, self._column_type)
        # Find the first leaf that may contain ``encoded_lo``.
        try:
            page_id = self._find_first_leaf(metadata, encoded_lo)
        except Exception as error:
            raise IndexMaintenanceError(
                f"range descent failed: {error}"
            ) from error
        result: List[int] = []
        while page_id != NO_NEXT_PAGE:
            try:
                leaf = self._read_leaf(page_id)
            except Exception as error:
                raise IndexMaintenanceError(
                    f"failed to read leaf page {page_id}: {error}"
                ) from error
            for key_bytes, rowid, deleted in leaf.slots:
                if deleted:
                    continue
                cmp_lo = _compare_bytes(
                    key_bytes, encoded_lo, self._column_type,
                )
                cmp_hi = _compare_bytes(
                    key_bytes, encoded_hi, self._column_type,
                )
                if inclusive_lo:
                    if cmp_lo < 0:
                        continue
                else:
                    if cmp_lo <= 0:
                        continue
                if inclusive_hi:
                    if cmp_hi > 0:
                        return tuple(result)
                else:
                    if cmp_hi >= 0:
                        return tuple(result)
                result.append(rowid)
            page_id = leaf.next_leaf_page_id
        return tuple(result)

    def _find_first_leaf(
        self, metadata: _MetadataSnapshot, encoded_key: bytes,
    ) -> int:
        if metadata.tree_height <= 1:
            return metadata.first_leaf_page_id
        page_id = metadata.root_leaf_or_internal_page_id
        for _ in range(metadata.tree_height - 1):
            internal = self._read_internal(page_id)
            page_id = self._descend(internal, encoded_key)
        return page_id

    # -- insert -------------------------------------------------------------

    def insert(self, key: Any, rowid: int) -> None:
        """Insert ``(key, rowid)``; silently skips ``None`` and over-length TEXT."""
        if key is None:
            return
        if self._column_type == "TEXT":
            encoded_text = str(key).encode("utf-8")
            if len(encoded_text) > _KEY_BYTES_TEXT:
                # Per design Decision 2 + index-engine spec: silently skip.
                return
        encoded_key = _encode_key(key, self._column_type)
        metadata = self._read_metadata()
        if metadata.tree_height == 0:
            # Empty tree: allocate a fresh root leaf and place the entry.
            self._bootstrap_first_entry(encoded_key, rowid)
            return
        split = self._insert_recursive(
            metadata.root_leaf_or_internal_page_id,
            metadata.tree_height,
            encoded_key,
            rowid,
        )
        if split is not None:
            self._propagate_split(split)

    def _bootstrap_first_entry(
        self, encoded_key: bytes, rowid: int,
    ) -> None:
        # Reuse the root page pre-allocated by ``Index.build`` so we do
        # not leak a second page on the very first insert.
        metadata = self._read_metadata()
        leaf_page_id = metadata.root_leaf_or_internal_page_id
        leaf = _LeafNode(
            next_leaf_page_id=NO_NEXT_PAGE,
            key_count=1,
            column_type_token=self._column_type_token,
            key_size=self._key_size,
            slots=[(encoded_key, rowid, False)],
        )
        self._write_leaf(leaf_page_id, leaf)
        self._write_metadata(
            tree_height=1,
            first_leaf_page_id=leaf_page_id,
            root_page_id=leaf_page_id,
        )

    def _insert_recursive(
        self,
        page_id: int,
        height: int,
        encoded_key: bytes,
        rowid: int,
    ) -> Optional[_SplitResult]:
        if height == 1:
            leaf = self._read_leaf(page_id)
            inserted = self._insert_into_leaf(leaf, encoded_key, rowid)
            if not inserted:
                # Duplicate rowid under the same key — still written
                # because rowids may repeat across keys; we treat
                # duplicates as additional entries.
                pass
            if leaf.key_count > MAX_KEYS_PER_NODE:
                self._write_leaf(page_id, leaf)
                return self._split_leaf(page_id, leaf)
            self._write_leaf(page_id, leaf)
            return None
        internal = self._read_internal(page_id)
        # Find the child that owns the key.
        child_index = 0
        for index, key in enumerate(internal.keys):
            if _compare_bytes(
                encoded_key, key, self._column_type,
            ) < 0:
                child_index = index
                break
        else:
            child_index = len(internal.keys)
        child_page_id = internal.children[child_index]
        split = self._insert_recursive(
            child_page_id, height - 1, encoded_key, rowid,
        )
        if split is None:
            return None
        # The child has split: insert the new separator into this node.
        return self._absorb_split(
            internal, page_id, child_index, split,
        )

    def _insert_into_leaf(
        self, leaf: _LeafNode, encoded_key: bytes, rowid: int,
    ) -> bool:
        # If a slot with this exact key+rowid already exists, mark it
        # live (or skip if already live) — keeps deleted-during-reinsert
        # from accumulating phantom slots.
        for index, (existing_key, existing_rowid, existing_deleted) in enumerate(leaf.slots):
            if (
                existing_key == encoded_key
                and existing_rowid == rowid
            ):
                if existing_deleted:
                    leaf.slots[index] = (encoded_key, rowid, False)
                return True
        insert_index = 0
        while insert_index < len(leaf.slots):
            existing_key, _, _ = leaf.slots[insert_index]
            cmp = _compare_bytes(
                encoded_key, existing_key, self._column_type,
            )
            if cmp < 0:
                break
            insert_index += 1
        leaf.slots.insert(
            insert_index, (encoded_key, rowid, False),
        )
        leaf.key_count = len(leaf.slots)
        return True

    def _split_leaf(
        self, leaf_page_id: int, leaf: _LeafNode,
    ) -> _SplitResult:
        right_page_id, = self._page_io.allocate_index_pages(1)
        midpoint = len(leaf.slots) // 2
        right_slots = leaf.slots[midpoint:]
        left_slots = leaf.slots[:midpoint]
        leaf.slots = left_slots
        leaf.key_count = len(left_slots)
        right_node = _LeafNode(
            next_leaf_page_id=leaf.next_leaf_page_id,
            key_count=len(right_slots),
            column_type_token=leaf.column_type_token,
            key_size=leaf.key_size,
            slots=right_slots,
        )
        leaf.next_leaf_page_id = right_page_id
        self._write_leaf(leaf_page_id, leaf)
        self._write_leaf(right_page_id, right_node)
        # The separator key is the first key in the right node.
        separator_key = right_slots[0][0]
        return _SplitResult(
            left_page_id=leaf_page_id,
            right_page_id=right_page_id,
            separator_key=separator_key,
        )

    def _absorb_split(
        self,
        internal: _InternalNode,
        internal_page_id: int,
        child_index: int,
        split: _SplitResult,
    ) -> Optional[_SplitResult]:
        # The child at ``child_index`` (currently pointing at
        # ``split.left_page_id``) has just split. We replace that single
        # child with two children (``split.left_page_id`` and
        # ``split.right_page_id``) separated by ``split.separator_key``.
        internal.keys.insert(child_index, split.separator_key)
        internal.children.insert(child_index + 1, split.right_page_id)
        internal.key_count = len(internal.keys)
        if internal.key_count > MAX_KEYS_PER_NODE:
            self._write_internal(internal_page_id, internal)
            return self._split_internal(internal_page_id, internal)
        self._write_internal(internal_page_id, internal)
        return None

    def _propagate_split(self, split: _SplitResult) -> None:
        """Apply a root-level split: create a new root internal page."""
        metadata = self._read_metadata()
        new_root_page_id, = self._page_io.allocate_index_pages(1)
        new_root = _InternalNode(
            key_count=1,
            column_type_token=self._column_type_token,
            key_size=self._key_size,
            keys=[split.separator_key],
            children=[split.left_page_id, split.right_page_id],
        )
        self._write_internal(new_root_page_id, new_root)
        # The first-leaf page id is unchanged by a root split.
        self._write_metadata(
            tree_height=metadata.tree_height + 1,
            first_leaf_page_id=metadata.first_leaf_page_id,
            root_page_id=new_root_page_id,
        )

    def _split_internal(
        self, internal_page_id: int, internal: _InternalNode,
    ) -> _SplitResult:
        right_page_id, = self._page_io.allocate_index_pages(1)
        midpoint = len(internal.keys) // 2
        separator_key = internal.keys[midpoint]
        right_keys = internal.keys[midpoint + 1:]
        right_children = internal.children[midpoint + 1:]
        internal.keys = internal.keys[:midpoint]
        internal.children = internal.children[:midpoint + 1]
        internal.key_count = len(internal.keys)
        right_node = _InternalNode(
            key_count=len(right_keys),
            column_type_token=internal.column_type_token,
            key_size=internal.key_size,
            keys=right_keys,
            children=right_children,
        )
        self._write_internal(internal_page_id, internal)
        self._write_internal(right_page_id, right_node)
        return _SplitResult(
            left_page_id=internal_page_id,
            right_page_id=right_page_id,
            separator_key=separator_key,
        )

    # -- delete -------------------------------------------------------------

    def delete(self, key: Any, rowid: int) -> None:
        """Mark the slot for ``(key, rowid)`` deleted; rebalances/merges as needed."""
        if key is None:
            return
        encoded_key = _encode_key(key, self._column_type)
        metadata = self._read_metadata()
        if metadata.tree_height == 0:
            return
        # Descend to the responsible leaf and delete.
        page_id = metadata.root_leaf_or_internal_page_id
        for _ in range(metadata.tree_height - 1):
            internal = self._read_internal(page_id)
            page_id = self._descend(internal, encoded_key)
        leaf = self._read_leaf(page_id)
        if not self._delete_from_leaf(leaf, encoded_key, rowid):
            return
        self._write_leaf(page_id, leaf)
        # After delete, check rebalance threshold and propagate. A
        # rebalance may itself raise IndexMaintenanceError (e.g. parent
        # has been simplified underneath us); that is best-effort.
        try:
            self._rebalance_after_delete(page_id, metadata)
        except IndexMaintenanceError:
            return

    @staticmethod
    def _delete_from_leaf(
        leaf: _LeafNode, encoded_key: bytes, rowid: int,
    ) -> bool:
        for index, (key_bytes, slot_rowid, deleted) in enumerate(leaf.slots):
            if deleted:
                continue
            if key_bytes == encoded_key and slot_rowid == rowid:
                key_bytes_old, rowid_old, _ = leaf.slots[index]
                leaf.slots[index] = (key_bytes_old, rowid_old, True)
                return True
        return False

    def _rebalance_after_delete(
        self, leaf_page_id: int, metadata: _MetadataSnapshot,
    ) -> None:
        leaf = self._read_leaf(leaf_page_id)
        deleted_count = sum(1 for _, _, d in leaf.slots if d)
        live_count = leaf.key_count - deleted_count
        if (
            leaf.key_count == 0
            or live_count > self._REBALANCE_THRESHOLD_RATIO * leaf.key_count
        ):
            return
        # Walk up to find sibling via parent.
        if metadata.tree_height == 1:
            # Root leaf: nothing to rebalance against.
            return
        # Find parent internal page id by reading the leaf's first key
        # and walking down from root.
        if not leaf.slots:
            return
        first_live_key = next(
            (k for k, _, d in leaf.slots if not d), None,
        )
        if first_live_key is None:
            return
        parent_page_id, child_index = self._find_parent_child(
            metadata.root_leaf_or_internal_page_id,
            metadata.tree_height,
            leaf_page_id,
            first_live_key,
        )
        parent = self._read_internal(parent_page_id)
        # Try left sibling first, then right sibling.
        siblings_tried = 0
        if child_index > 0:
            left_sibling_id = parent.children[child_index - 1]
            try:
                left_sibling = self._read_leaf(left_sibling_id)
            except Exception:
                left_sibling = None
            if left_sibling is not None:
                siblings_tried += 1
                if self._try_rebalance_or_merge(
                    parent, parent_page_id,
                    child_index - 1, child_index,
                    left_sibling_id, leaf_page_id,
                    left_sibling, leaf,
                ):
                    return
        if child_index < len(parent.children) - 1:
            right_sibling_id = parent.children[child_index + 1]
            try:
                right_sibling = self._read_leaf(right_sibling_id)
            except Exception:
                right_sibling = None
            if right_sibling is not None:
                siblings_tried += 1
                if self._try_rebalance_or_merge(
                    parent, parent_page_id,
                    child_index, child_index + 1,
                    leaf_page_id, right_sibling_id,
                    leaf, right_sibling,
                ):
                    return

    def _find_parent_child(
        self,
        page_id: int,
        height: int,
        target_page_id: int,
        probe_key: bytes,
    ) -> Tuple[int, int]:
        """Walk down to find the (parent_page_id, child_index) of ``target_page_id``."""
        if height == 1:
            raise IndexMaintenanceError(
                "_find_parent_child called on a leaf root"
            )
        internal = self._read_internal(page_id)
        for index, key in enumerate(internal.keys):
            if _compare_bytes(
                probe_key, key, self._column_type,
            ) <= 0:
                child_page_id = internal.children[index]
                if child_page_id == target_page_id:
                    return page_id, index
                return self._find_parent_child(
                    child_page_id, height - 1,
                    target_page_id, probe_key,
                )
        # Last child.
        child_page_id = internal.children[-1]
        if child_page_id == target_page_id:
            return page_id, len(internal.keys)
        return self._find_parent_child(
            child_page_id, height - 1,
            target_page_id, probe_key,
        )

    def _try_rebalance_or_merge(
        self,
        parent: _InternalNode,
        parent_page_id: int,
        left_index: int,
        right_index: int,
        left_id: int,
        right_id: int,
        left_leaf: _LeafNode,
        right_leaf: _LeafNode,
    ) -> bool:
        """Try to rebalance; on failure, merge right into left and shrink parent.

        Decision rule: prefer rebalance (move one entry across) when
        the combined slot count would exceed ``MAX_KEYS_PER_NODE``.
        Otherwise merge.
        """
        # Compact deleted slots before deciding so the count is honest.
        self._compact_leaf(left_leaf)
        self._compact_leaf(right_leaf)
        combined_slots = left_leaf.key_count + right_leaf.key_count
        if combined_slots > MAX_KEYS_PER_NODE:
            return self._rebalance_leaves(
                parent, parent_page_id,
                left_index, right_index,
                left_id, right_id,
                left_leaf, right_leaf,
            )
        return self._merge_leaves(
            parent, parent_page_id,
            left_index, right_index,
            left_id, right_id,
            left_leaf, right_leaf,
        )

    def _compact_leaf(self, leaf: _LeafNode) -> None:
        """Physically remove deleted slots from a leaf in place."""
        leaf.slots = [s for s in leaf.slots if not s[2]]
        leaf.key_count = len(leaf.slots)

    def _rebalance_leaves(
        self,
        parent: _InternalNode,
        parent_page_id: int,
        left_index: int,
        right_index: int,
        left_id: int,
        right_id: int,
        left_leaf: _LeafNode,
        right_leaf: _LeafNode,
    ) -> bool:
        # Physically compact deleted slots first so the slot-count
        # check below reflects the on-page reality.
        self._compact_leaf(left_leaf)
        self._compact_leaf(right_leaf)
        # Move one entry from right_leaf to left_leaf via the separator
        # key in the parent. Convention: separator[i] is the smallest
        # live key in children[i+1]; we set it to the new smallest live
        # key in right_leaf after the move. When right_leaf has no live
        # entries left, fall through to a merge.
        moved = self._move_one_leaf_entry(
            right_leaf, left_leaf,
        )
        if moved is None:
            # Right sibling is fully drained: merge instead.
            return self._merge_leaves(
                parent, parent_page_id,
                left_index, right_index,
                left_id, right_id,
                left_leaf, right_leaf,
            )
        new_left_key, moved_slot = moved
        # Insert into left_leaf at the correct position.
        left_leaf.slots.append(moved_slot)
        left_leaf.slots.sort(key=lambda s: s[0])
        left_leaf.key_count = len(left_leaf.slots)
        first_right_key = next(
            (k for k, _, d in right_leaf.slots if not d), None,
        )
        if first_right_key is None:
            # No live entries remain in right: write both leaves and
            # collapse by merge.
            self._write_leaf(left_id, left_leaf)
            self._write_leaf(right_id, right_leaf)
            return self._merge_leaves(
                parent, parent_page_id,
                left_index, right_index,
                left_id, right_id,
                left_leaf, right_leaf,
            )
        parent.keys[left_index] = first_right_key
        self._write_leaf(left_id, left_leaf)
        self._write_leaf(right_id, right_leaf)
        self._write_internal(parent_page_id, parent)
        return True

    @staticmethod
    def _move_one_leaf_entry(
        source: _LeafNode, destination: _LeafNode,
    ) -> Optional[Tuple[bytes, Tuple[bytes, int, bool]]]:
        # Find the first live entry in source.
        for index, (key_bytes, rowid, deleted) in enumerate(source.slots):
            if deleted:
                continue
            new_slot = (key_bytes, rowid, False)
            # Physically remove from source by marking deleted; the
            # rebalance threshold will eventually reclaim it.
            source.slots[index] = (key_bytes, rowid, True)
            return (key_bytes, new_slot)
        return None

    def _merge_leaves(
        self,
        parent: _InternalNode,
        parent_page_id: int,
        left_index: int,
        right_index: int,
        left_id: int,
        right_id: int,
        left_leaf: _LeafNode,
        right_leaf: _LeafNode,
    ) -> bool:
        # Append right_leaf's slots to left_leaf; left_leaf's next_leaf
        # pointer adopts right_leaf's next_leaf.
        for slot in right_leaf.slots:
            left_leaf.slots.append(slot)
        left_leaf.slots.sort(key=lambda s: s[0])
        left_leaf.key_count = len(left_leaf.slots)
        left_leaf.next_leaf_page_id = right_leaf.next_leaf_page_id
        self._write_leaf(left_id, left_leaf)
        # Release the right leaf page back to the page pool.
        self._page_io.release_index_pages((right_id,))
        # Remove the right child + separator from the parent.
        del parent.keys[left_index]
        del parent.children[left_index + 1]
        parent.key_count = len(parent.keys)
        self._write_internal(parent_page_id, parent)
        # Propagate up if parent now underflows.
        if parent.key_count == 0:
            self._simplify_root_after_delete(parent_page_id)
        elif (
            parent.key_count
            < self._REBALANCE_THRESHOLD_RATIO * MAX_KEYS_PER_NODE
        ):
            # Recurse up: try rebalance at the parent level.
            self._rebalance_internal(parent_page_id)
        return True

    def _simplify_root_after_delete(self, root_page_id: int) -> None:
        # If the root internal has a single child, replace it with that
        # child.
        metadata = self._read_metadata()
        if metadata.tree_height <= 1:
            return
        if metadata.root_leaf_or_internal_page_id != root_page_id:
            return
        root = self._read_internal(root_page_id)
        if root.key_count != 0:
            return
        if len(root.children) != 1:
            return
        new_root_id = root.children[0]
        self._page_io.release_index_pages((root_page_id,))
        self._write_metadata(
            tree_height=metadata.tree_height - 1,
            first_leaf_page_id=metadata.first_leaf_page_id,
            root_page_id=new_root_id,
        )

    def _rebalance_internal(self, page_id: int) -> None:
        """Rebalance / merge an under-full internal node upward.

        WP05 implements a single-level rebalance: when an internal node
        has fallen below the 50% live-slot threshold, we read its parent
        (via the metadata root), try a sibling rebalance or merge, and
        simplify the root when its single child collapses the tree.
        Multi-level cascading is out of scope for WP05; call sites are
        expected to invoke ``_rebalance_after_delete`` from the leaf
        level and propagate up explicitly when needed.
        """
        metadata = self._read_metadata()
        if metadata.tree_height <= 1:
            return  # no parent; nothing to rebalance against
        if metadata.root_leaf_or_internal_page_id == page_id:
            return  # root: simplification handled elsewhere
        # Find parent and child index by walking down with a probe key:
        # the first separator in this internal node, or NO_NEXT_PAGE if
        # no separators.
        if self._read_internal(page_id).key_count == 0:
            return
        probe_key = self._read_internal(page_id).keys[0]
        try:
            parent_page_id, child_index = self._find_parent_child(
                metadata.root_leaf_or_internal_page_id,
                metadata.tree_height,
                page_id,
                probe_key,
            )
        except IndexMaintenanceError:
            return
        parent = self._read_internal(parent_page_id)
        # Try left sibling first, then right sibling.
        left_index = child_index - 1
        right_index = child_index + 1
        if left_index >= 0:
            self._try_rebalance_or_merge_internal(
                parent, parent_page_id,
                left_index, child_index,
            )
            return
        if right_index < len(parent.children):
            self._try_rebalance_or_merge_internal(
                parent, parent_page_id,
                child_index, right_index,
            )

    def _try_rebalance_or_merge_internal(
        self,
        parent: _InternalNode,
        parent_page_id: int,
        left_index: int,
        right_index: int,
    ) -> None:
        """Rebalance or merge two internal-node siblings."""
        left_id = parent.children[left_index]
        right_id = parent.children[right_index]
        left_node = self._read_internal(left_id)
        right_node = self._read_internal(right_id)
        left_keys = left_node.key_count
        right_keys = right_node.key_count
        if (
            left_keys > self._REBALANCE_THRESHOLD_RATIO * MAX_KEYS_PER_NODE
            or right_keys > self._REBALANCE_THRESHOLD_RATIO * MAX_KEYS_PER_NODE
        ):
            # Rebalance: move one separator down through the parent and
            # promote one up.
            separator = parent.keys[left_index]
            moving_key = right_node.keys.pop(0)
            right_node.children.pop(0)
            right_node.key_count = len(right_node.keys)
            left_node.keys.append(separator)
            left_node.children.append(right_node.children[0] if right_node.children else NO_NEXT_PAGE)
            parent.keys[left_index] = moving_key
            self._write_internal(left_id, left_node)
            self._write_internal(right_id, right_node)
            self._write_internal(parent_page_id, parent)
            return
        # Merge: left absorbs right via the parent separator.
        merge_separator = parent.keys[left_index]
        left_node.keys.append(merge_separator)
        left_node.keys.extend(right_node.keys)
        left_node.children.extend(right_node.children)
        left_node.key_count = len(left_node.keys)
        del parent.keys[left_index]
        del parent.children[right_index]
        parent.key_count = len(parent.keys)
        self._write_internal(left_id, left_node)
        self._page_io.release_index_pages((right_id,))
        self._write_internal(parent_page_id, parent)
        if parent.key_count == 0:
            self._simplify_root_after_delete(parent_page_id)
        elif parent.key_count < self._REBALANCE_THRESHOLD_RATIO * MAX_KEYS_PER_NODE:
            self._rebalance_internal(parent_page_id)

    # -- build --------------------------------------------------------------

    @classmethod
    def build(
        cls,
        *,
        index_definition: Any,
        page_io: _IndexPageIO,
        iter_rows: Callable[[], Iterable[Tuple[int, Any]]],
    ) -> "Index":
        """Construct a new index by iterating ``iter_rows`` and inserting every entry.

        ``iter_rows`` must yield ``(rowid, value)`` pairs where ``value``
        is the raw Python value of the indexed column (already
        type-checked against the column's declared type by the caller).
        ``None`` values and over-length TEXT keys are silently skipped.
        """
        metadata_page_id, root_page_id = page_io.allocate_index_pages(2)
        # Write an initial metadata page; the actual root may change
        # after the build inserts entries.
        if hasattr(index_definition, "column_type_token"):
            type_token = index_definition.column_type_token
        else:
            type_token = _COLUMN_TYPE_TOKEN[index_definition.column_type.name]
        meta_payload = _encode_index_metadata_page(
            index_name=index_definition.name.encode("utf-8"),
            table_name=index_definition.table_name.encode("utf-8"),
            column_name=index_definition.column_name.encode("utf-8"),
            column_type_token=type_token,
            tree_height=0,
            first_leaf_page_id=root_page_id,
            root_leaf_or_internal_page_id=root_page_id,
            next_metadata_page_id=0xFFFFFFFF,
            metadata_entry_count=0,
        )
        page_io.write_index_page(metadata_page_id, meta_payload)
        instance = cls(
            index_definition=index_definition,
            metadata_page_id=metadata_page_id,
            page_io=page_io,
        )
        allocated: set = {metadata_page_id, root_page_id}
        try:
            for rowid, value in iter_rows():
                if value is None:
                    continue
                # insert handles over-length TEXT silently.
                instance.insert(value, rowid)
        except IndexMaintenanceError:
            page_io.release_index_pages(tuple(allocated))
            raise
        return instance

    # -- drop ---------------------------------------------------------------

    def drop(self) -> None:
        """Release every page belonging to this index."""
        metadata = self._read_metadata()
        collected: List[int] = []
        enumerated: List[int] = []
        try:
            if metadata.tree_height == 0:
                # Empty index: only the metadata page exists, but the
                # pre-allocated root page is also part of this index
                # and must be released.
                root_id = metadata.root_leaf_or_internal_page_id
                if root_id != 0 and root_id != self._metadata_page_id:
                    self._page_io.release_index_pages((root_id,))
                self._page_io.release_index_pages((self._metadata_page_id,))
                return
            # Walk leaf chain.
            page_id = metadata.first_leaf_page_id
            visited: set = set()
            while page_id != NO_NEXT_PAGE and page_id not in visited:
                visited.add(page_id)
                enumerated.append(page_id)
                leaf = self._read_leaf(page_id)
                collected.append(page_id)
                page_id = leaf.next_leaf_page_id
            # Walk internal pages recursively.
            if metadata.tree_height > 1:
                self._walk_internals(
                    metadata.root_leaf_or_internal_page_id,
                    enumerated, collected,
                )
        except Exception as error:
            # Release everything we managed to enumerate.
            try:
                self._page_io.release_index_pages(tuple(enumerated))
            finally:
                self._page_io.release_index_pages((self._metadata_page_id,))
            raise IndexMaintenanceError(
                f"drop failed: {error}"
            ) from error
        # Release metadata last per design Decision 6.8.
        self._page_io.release_index_pages(tuple(collected))
        self._page_io.release_index_pages((self._metadata_page_id,))

    def _walk_internals(
        self,
        page_id: int,
        enumerated: List[int],
        collected: List[int],
    ) -> None:
        if page_id == NO_NEXT_PAGE or page_id in enumerated:
            return
        enumerated.append(page_id)
        node = self._read_internal(page_id)
        collected.append(page_id)
        for child in node.children:
            if child != NO_NEXT_PAGE and child not in enumerated:
                self._walk_internals(child, enumerated, collected)