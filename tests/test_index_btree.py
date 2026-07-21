"""Tests for the B-tree algorithms in ``tinydb.index.Index``.

Covers task group 6 of the wp05 change (B-tree engine: search, range,
insert with splits and root promotion, delete with rebalance / merge /
root simplification, build, drop).

These tests use an in-memory ``_MemoryPageIO`` stub so the B-tree
algorithms can be exercised without writing to disk.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from tinydb.catalog import ColumnType
from tinydb.index import (
    Index,
    IndexMaintenanceError,
    NO_NEXT_PAGE,
    PAGE_SIZE,
    _compare_bytes,
    _encode_key,
)


# ---------------------------------------------------------------------------
# In-memory PageIO stub
# ---------------------------------------------------------------------------


@dataclass
class _MemoryPageIO:
    """In-memory implementation of the ``_IndexPageIO`` protocol.

    Pages are stored in a dict keyed by page id. Allocation starts at
    page id 100 (to keep room for any future reserved ids) and grows
    monotonically. Released page ids are pushed onto a free list so the
    next allocation can reuse them.
    """

    pages: Dict[int, bytes] = field(default_factory=dict)
    next_id: int = 100
    free_list: List[int] = field(default_factory=list)
    allocate_count: int = 0
    release_count: int = 0

    def allocate_index_pages(self, n: int) -> Tuple[int, ...]:
        ids: List[int] = []
        for _ in range(n):
            if self.free_list:
                ids.append(self.free_list.pop())
            else:
                ids.append(self.next_id)
                self.next_id += 1
            self.allocate_count += 1
        for page_id in ids:
            # Initialize with zeroed page; the caller will overwrite.
            self.pages[page_id] = b"\x00" * PAGE_SIZE
        return tuple(ids)

    def release_index_pages(self, page_ids: Tuple[int, ...]) -> None:
        for page_id in page_ids:
            self.pages.pop(page_id, None)
            self.free_list.append(page_id)
            self.release_count += 1

    def read_index_page(self, page_id: int) -> bytes:
        if page_id not in self.pages:
            raise IndexMaintenanceError(
                f"page id {page_id} not present in memory PageIO",
            )
        return self.pages[page_id]

    def write_index_page(self, page_id: int, payload: bytes) -> None:
        if len(payload) != PAGE_SIZE:
            raise ValueError(
                f"payload must be {PAGE_SIZE} bytes, got {len(payload)}",
            )
        self.pages[page_id] = payload


@dataclass(frozen=True)
class _Definition:
    """Duck-typed stand-in for ``catalog.IndexDefinition``."""

    name: str = "idx"
    table_name: str = "t"
    column_name: str = "c"
    column_type: ColumnType = ColumnType.INT


def _new_index(column_type: ColumnType) -> Tuple[Index, _MemoryPageIO]:
    page_io = _MemoryPageIO()
    metadata_page_id, root_page_id = page_io.allocate_index_pages(2)
    from tinydb.storage import _encode_index_metadata_page
    type_token = {
        ColumnType.INT: 0,
        ColumnType.FLOAT: 1,
        ColumnType.BOOL: 2,
        ColumnType.TEXT: 3,
    }[column_type]
    page_io.write_index_page(
        metadata_page_id,
        _encode_index_metadata_page(
            index_name=b"idx",
            table_name=b"t",
            column_name=b"c",
            column_type_token=type_token,
            tree_height=0,
            first_leaf_page_id=root_page_id,
            root_leaf_or_internal_page_id=root_page_id,
            next_metadata_page_id=0xFFFFFFFF,
            metadata_entry_count=0,
        ),
    )
    index = Index(
        index_definition=_Definition(column_type=column_type),
        metadata_page_id=metadata_page_id,
        page_io=page_io,
    )
    return index, page_io


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


class IndexSearchTests(unittest.TestCase):
    def test_search_empty_tree_returns_empty(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        self.assertEqual(index.search(42), ())

    def test_search_single_match(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(5, 1)
        self.assertEqual(index.search(5), (1,))

    def test_search_multi_match_returns_rowids_sorted(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(5, 1)
        index.insert(5, 2)
        index.insert(5, 3)
        self.assertEqual(index.search(5), (1, 2, 3))

    def test_search_no_match(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(5, 1)
        index.insert(10, 2)
        self.assertEqual(index.search(7), ())

    def test_search_after_delete_returns_empty(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(5, 1)
        index.delete(5, 1)
        self.assertEqual(index.search(5), ())

    def test_search_none_key_returns_empty(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(5, 1)
        self.assertEqual(index.search(None), ())

    def test_search_float_cross_sign(self) -> None:
        index, _ = _new_index(ColumnType.FLOAT)
        index.insert(-1.5, 1)
        index.insert(0.0, 2)
        index.insert(1.5, 3)
        self.assertEqual(index.search(-1.5), (1,))
        self.assertEqual(index.search(0.0), (2,))
        self.assertEqual(index.search(1.5), (3,))

    def test_search_text(self) -> None:
        index, _ = _new_index(ColumnType.TEXT)
        index.insert("apple", 1)
        index.insert("banana", 2)
        self.assertEqual(index.search("apple"), (1,))
        self.assertEqual(index.search("banana"), (2,))
        self.assertEqual(index.search("cherry"), ())

    def test_search_bool(self) -> None:
        index, _ = _new_index(ColumnType.BOOL)
        index.insert(True, 1)
        index.insert(False, 2)
        self.assertEqual(index.search(True), (1,))
        self.assertEqual(index.search(False), (2,))


# ---------------------------------------------------------------------------
# Range
# ---------------------------------------------------------------------------


class IndexRangeTests(unittest.TestCase):
    def test_range_empty_tree(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        self.assertEqual(index.range(1, 10, True, True), ())

    def test_range_closed(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        for value, rowid in [(1, 10), (3, 30), (5, 50), (7, 70), (9, 90)]:
            index.insert(value, rowid)
        self.assertEqual(
            index.range(3, 7, inclusive_lo=True, inclusive_hi=True),
            (30, 50, 70),
        )

    def test_range_half_open(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        for value, rowid in [(1, 10), (3, 30), (5, 50), (7, 70), (9, 90)]:
            index.insert(value, rowid)
        self.assertEqual(
            index.range(3, 7, inclusive_lo=True, inclusive_hi=False),
            (30, 50),
        )
        self.assertEqual(
            index.range(3, 7, inclusive_lo=False, inclusive_hi=True),
            (50, 70),
        )

    def test_range_none_lo_or_hi_returns_empty(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(1, 10)
        self.assertEqual(index.range(None, 5, True, True), ())
        self.assertEqual(index.range(1, None, True, True), ())

    def test_range_walks_multiple_leaves(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        # Insert enough keys to force a leaf split.
        for n in range(200):
            index.insert(n, n + 1000)
        # Range covering all of them returns 200 rowids in key order.
        result = index.range(0, 199, True, True)
        self.assertEqual(len(result), 200)
        self.assertEqual(result, tuple(range(1000, 1200)))
        # Sub-range after the split
        result = index.range(50, 149, True, True)
        self.assertEqual(len(result), 100)
        self.assertEqual(result[0], 1050)
        self.assertEqual(result[-1], 1149)

    def test_range_float_cross_sign(self) -> None:
        index, _ = _new_index(ColumnType.FLOAT)
        for value, rowid in [(-3.0, 1), (-1.0, 2), (0.0, 3), (1.0, 4), (3.0, 5)]:
            index.insert(value, rowid)
        # Range [-2.0, 2.0] closed should include -1.0, 0.0, 1.0 in that order.
        self.assertEqual(
            index.range(-2.0, 2.0, True, True),
            (2, 3, 4),
        )


# ---------------------------------------------------------------------------
# Insert + splits + root promotion
# ---------------------------------------------------------------------------


class IndexInsertTests(unittest.TestCase):
    def test_insert_into_empty_tree(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        index.insert(1, 1)
        self.assertEqual(index.tree_height(), 1)
        self.assertEqual(index.search(1), (1,))
        # _new_index pre-allocates 2 pages (metadata + root slot); the
        # first insert reuses the pre-allocated root page.
        self.assertEqual(page_io.allocate_count, 2)

    def test_insert_into_non_full_leaf(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        for value in range(10):
            index.insert(value, value + 1)
        for value in range(10):
            self.assertEqual(index.search(value), (value + 1,))

    def test_insert_triggers_leaf_split(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        # MAX_KEYS_PER_NODE == 31, so 32 entries must split.
        for value in range(32):
            index.insert(value, value + 1)
        self.assertGreater(index.tree_height(), 1)
        # Search still finds every value.
        for value in range(32):
            self.assertEqual(index.search(value), (value + 1,))

    def test_insert_triggers_root_promotion(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        # Insert enough to force multiple splits AND a root promotion
        # (height > 1 → height > 2 requires cascading splits up to the
        # root).
        for value in range(1024):
            index.insert(value, value + 1)
        self.assertGreater(index.tree_height(), 2)
        for value in (0, 1, 17, 500, 1023):
            self.assertEqual(index.search(value), (value + 1,))

    def test_insert_none_silently_skipped(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(None, 999)
        self.assertEqual(index.tree_height(), 0)
        self.assertEqual(index.search(999), ())

    def test_insert_overlength_text_silently_skipped(self) -> None:
        index, _ = _new_index(ColumnType.TEXT)
        # 50 ASCII chars > 32-byte UTF-8 truncation point.
        index.insert("a" * 50, 1)
        # Tree stays empty.
        self.assertEqual(index.tree_height(), 0)
        # A short text inserts normally.
        index.insert("ok", 2)
        self.assertEqual(index.search("ok"), (2,))

    def test_insert_bool_key(self) -> None:
        index, _ = _new_index(ColumnType.BOOL)
        index.insert(True, 1)
        index.insert(False, 2)
        self.assertEqual(index.search(True), (1,))
        self.assertEqual(index.search(False), (2,))

    def test_insert_returns_no_exception(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        # Return type is None; just verify it doesn't raise.
        result = index.insert(1, 1)
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# Delete + rebalance + merge + root simplification
# ---------------------------------------------------------------------------


class IndexDeleteTests(unittest.TestCase):
    def test_delete_no_match(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(1, 100)
        index.delete(2, 100)
        self.assertEqual(index.search(1), (100,))

    def test_delete_single_match(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(1, 100)
        index.delete(1, 100)
        self.assertEqual(index.search(1), ())

    def test_delete_multi_match_removes_one(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(1, 100)
        index.insert(1, 200)
        index.delete(1, 100)
        self.assertEqual(index.search(1), (200,))

    def test_delete_none_silently_skipped(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        index.insert(1, 100)
        index.delete(None, 100)
        self.assertEqual(index.search(1), (100,))

    def test_delete_triggers_rebalance_or_merge(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        # Insert 32 entries (one leaf split, two leaves).
        for value in range(32):
            index.insert(value, value + 1)
        height_before = index.tree_height()
        # Delete enough entries from one leaf to push the live-slot
        # share below the 50% threshold.
        # The split puts 16 in the left leaf, 16 in the right leaf.
        # Delete all 16 from the left leaf.
        for value in range(16):
            index.delete(value, value + 1)
        # Surviving entries are still searchable.
        for value in range(16, 32):
            self.assertEqual(index.search(value), (value + 1,))
        for value in range(16):
            self.assertEqual(index.search(value), ())
        # Tree height has not regressed catastrophically.
        self.assertGreaterEqual(index.tree_height(), 1)

    def test_delete_root_simplification(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        # Force a root promotion first.
        for value in range(1024):
            index.insert(value, value + 1)
        height_before = index.tree_height()
        # Delete every entry — eventually the root should collapse.
        for value in range(1024):
            index.delete(value, value + 1)
        height_after = index.tree_height()
        self.assertLess(height_after, height_before)
        # All searches return empty.
        self.assertEqual(index.search(0), ())
        self.assertEqual(index.search(1023), ())

    def test_delete_then_reinsert(self) -> None:
        index, _ = _new_index(ColumnType.INT)
        for value in range(50):
            index.insert(value, value + 1)
        for value in range(50):
            index.delete(value, value + 1)
        for value in range(50):
            index.insert(value, value + 1)
        for value in range(50):
            self.assertEqual(index.search(value), (value + 1,))


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


class IndexBuildTests(unittest.TestCase):
    def test_build_from_empty_iterator(self) -> None:
        page_io = _MemoryPageIO()
        index = Index.build(
            index_definition=_Definition(column_type=ColumnType.INT),
            page_io=page_io,
            iter_rows=lambda: iter([]),
        )
        self.assertEqual(index.tree_height(), 0)
        self.assertEqual(index.search(1), ())

    def test_build_from_iterator_inserts_all(self) -> None:
        page_io = _MemoryPageIO()
        rows = [(rowid, value) for value, rowid in enumerate(range(50), start=1)]
        index = Index.build(
            index_definition=_Definition(column_type=ColumnType.INT),
            page_io=page_io,
            iter_rows=lambda: iter(rows),
        )
        for value, rowid in enumerate(range(50), start=1):
            self.assertEqual(index.search(value), (rowid,))

    def test_build_skips_none_values(self) -> None:
        page_io = _MemoryPageIO()
        rows = [
            (1, 10),
            (2, None),
            (3, 20),
            (4, None),
            (5, 30),
        ]
        index = Index.build(
            index_definition=_Definition(column_type=ColumnType.INT),
            page_io=page_io,
            iter_rows=lambda: iter(rows),
        )
        self.assertEqual(index.search(10), (1,))
        self.assertEqual(index.search(20), (3,))
        self.assertEqual(index.search(30), (5,))
        # The two None rows are not in the tree.
        self.assertEqual(index.search(None), ())

    def test_build_skips_overlength_text(self) -> None:
        page_io = _MemoryPageIO()
        rows = [
            (1, "a" * 50),  # skipped
            (2, "ok"),
            (3, "b" * 33),  # skipped (33 bytes > 32)
        ]
        index = Index.build(
            index_definition=_Definition(column_type=ColumnType.TEXT),
            page_io=page_io,
            iter_rows=lambda: iter(rows),
        )
        self.assertEqual(index.search("ok"), (2,))

    def test_build_large_iterator_triggers_splits(self) -> None:
        page_io = _MemoryPageIO()
        rows = [(value, value) for value in range(500)]
        index = Index.build(
            index_definition=_Definition(column_type=ColumnType.INT),
            page_io=page_io,
            iter_rows=lambda: iter(rows),
        )
        # Tree is multi-level.
        self.assertGreater(index.tree_height(), 1)
        # Spot-check several keys.
        for value in (0, 100, 250, 499):
            self.assertEqual(index.search(value), (value,))

    def test_build_returns_index_instance(self) -> None:
        page_io = _MemoryPageIO()
        index = Index.build(
            index_definition=_Definition(column_type=ColumnType.INT),
            page_io=page_io,
            iter_rows=lambda: iter([(1, 1)]),
        )
        self.assertIsInstance(index, Index)
        # After inserting one entry the tree has height 1; the root
        # page id is non-zero (allocated during build).
        self.assertEqual(index.tree_height(), 1)
        self.assertNotEqual(index.root_page_id(), 0)


# ---------------------------------------------------------------------------
# Drop
# ---------------------------------------------------------------------------


class IndexDropTests(unittest.TestCase):
    def test_drop_empty_index_releases_metadata_only(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        # Before drop: 2 pages allocated (metadata + root).
        self.assertEqual(len(page_io.pages), 2)
        index.drop()
        self.assertEqual(len(page_io.pages), 0)
        self.assertGreaterEqual(page_io.release_count, 1)

    def test_drop_single_leaf_index(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        for value in range(5):
            index.insert(value, value + 1)
        # 2 base pages + 0 new pages (still one leaf).
        self.assertEqual(len(page_io.pages), 2)
        index.drop()
        self.assertEqual(len(page_io.pages), 0)

    def test_drop_multi_leaf_index(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        for value in range(50):
            index.insert(value, value + 1)
        # Many pages allocated.
        before = len(page_io.pages)
        self.assertGreater(before, 2)
        index.drop()
        self.assertEqual(len(page_io.pages), 0)

    def test_drop_after_root_promotion(self) -> None:
        index, page_io = _new_index(ColumnType.INT)
        for value in range(1024):
            index.insert(value, value + 1)
        self.assertGreater(index.tree_height(), 2)
        before = len(page_io.pages)
        index.drop()
        self.assertEqual(len(page_io.pages), 0)


# ---------------------------------------------------------------------------
# Page encoding helpers (round-trip)
# ---------------------------------------------------------------------------


class PageEncodingRoundTripTests(unittest.TestCase):
    def test_leaf_page_round_trip(self) -> None:
        from tinydb.index import (
            _LeafNode,
            _decode_leaf_page,
            _encode_leaf_page,
        )
        node = _LeafNode(
            next_leaf_page_id=42,
            key_count=2,
            column_type_token=0,
            key_size=8,
            slots=[
                (_encode_key(1, "INT"), 100, False),
                (_encode_key(2, "INT"), 200, True),
            ],
        )
        encoded = _encode_leaf_page(node)
        self.assertEqual(len(encoded), PAGE_SIZE)
        decoded = _decode_leaf_page(encoded)
        self.assertEqual(decoded.next_leaf_page_id, 42)
        self.assertEqual(decoded.key_count, 2)
        self.assertEqual(len(decoded.slots), 2)
        self.assertEqual(decoded.slots[0][1], 100)
        self.assertFalse(decoded.slots[0][2])
        self.assertTrue(decoded.slots[1][2])

    def test_internal_page_round_trip(self) -> None:
        from tinydb.index import (
            _InternalNode,
            _decode_internal_page,
            _encode_internal_page,
        )
        node = _InternalNode(
            key_count=2,
            column_type_token=0,
            key_size=8,
            keys=[_encode_key(10, "INT"), _encode_key(20, "INT")],
            children=[100, 200, 300],
        )
        encoded = _encode_internal_page(node)
        self.assertEqual(len(encoded), PAGE_SIZE)
        decoded = _decode_internal_page(encoded)
        self.assertEqual(decoded.key_count, 2)
        self.assertEqual(decoded.keys, node.keys)
        self.assertEqual(decoded.children, [100, 200, 300])


# ---------------------------------------------------------------------------
# Module-level invariants
# ---------------------------------------------------------------------------


class ModuleInvariantsTests(unittest.TestCase):
    def test_no_next_page_sentinel(self) -> None:
        self.assertEqual(NO_NEXT_PAGE, 0xFFFFFFFF)

    def test_page_size_is_4kb(self) -> None:
        self.assertEqual(PAGE_SIZE, 4096)

    def test_max_keys_per_node_is_31(self) -> None:
        from tinydb.index import MAX_KEYS_PER_NODE, BTREE_ORDER
        self.assertEqual(BTREE_ORDER, 32)
        self.assertEqual(MAX_KEYS_PER_NODE, 31)


if __name__ == "__main__":
    unittest.main()