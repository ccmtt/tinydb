"""Tests for the storage buffer pool (FIFO eviction, dirty flush).

Covers task 6.3 of the wp03 change.
"""

from __future__ import annotations

import unittest

from tinydb.storage import PAGE_SIZE, _BufferPool


def _page(marker: int = 0) -> bytearray:
    payload = bytearray(PAGE_SIZE)
    if marker:
        for index in range(0, PAGE_SIZE, 8):
            payload[index] = marker
    return payload


class BufferPoolCacheHitMissTests(unittest.TestCase):
    def test_get_returns_none_on_cache_miss(self) -> None:
        pool: _BufferPool = _BufferPool(capacity=4, on_evict=lambda pid, p: None)
        self.assertIsNone(pool.get(42))

    def test_put_then_get_returns_same_payload(self) -> None:
        pool: _BufferPool = _BufferPool(capacity=4, on_evict=lambda pid, p: None)
        payload = _page(marker=0xAB)
        pool.put(7, payload, dirty=False)
        self.assertIs(pool.get(7), payload)
        self.assertIn(7, pool)

    def test_replacing_existing_page_does_not_grow_cache(self) -> None:
        pool: _BufferPool = _BufferPool(capacity=4, on_evict=lambda pid, p: None)
        pool.put(1, _page(marker=1), dirty=False)
        pool.put(2, _page(marker=2), dirty=False)
        replacement = _page(marker=0xFF)
        pool.put(1, replacement, dirty=True)
        self.assertEqual(len(pool), 2)
        self.assertIs(pool.get(1), replacement)


class BufferPoolEvictionOrderTests(unittest.TestCase):
    def test_eviction_drops_oldest_page_first(self) -> None:
        evicted: list = []
        pool: _BufferPool = _BufferPool(
            capacity=2, on_evict=lambda pid, p: evicted.append(pid),
        )
        pool.put(1, _page(marker=1), dirty=False)
        pool.put(2, _page(marker=2), dirty=False)
        pool.put(3, _page(marker=3), dirty=False)
        self.assertEqual(evicted, [1])
        self.assertNotIn(1, pool)
        self.assertIn(2, pool)
        self.assertIn(3, pool)

    def test_eviction_follows_fifo_over_multiple_inserts(self) -> None:
        evicted: list = []
        pool: _BufferPool = _BufferPool(
            capacity=2, on_evict=lambda pid, p: evicted.append(pid),
        )
        pool.put(1, _page(), dirty=False)
        pool.put(2, _page(), dirty=False)
        pool.put(3, _page(), dirty=False)
        pool.put(4, _page(), dirty=False)
        pool.put(5, _page(), dirty=False)
        self.assertEqual(evicted, [1, 2, 3])
        self.assertEqual(pool.page_ids_in_order(), [4, 5])

    def test_replace_existing_page_keeps_insertion_position(self) -> None:
        evicted: list = []
        pool: _BufferPool = _BufferPool(
            capacity=2, on_evict=lambda pid, p: evicted.append(pid),
        )
        pool.put(1, _page(), dirty=False)
        pool.put(2, _page(), dirty=False)
        # Replace page 1 with new payload — its insertion position is
        # preserved so eviction order remains [1, 2].
        pool.put(1, _page(marker=9), dirty=False)
        pool.put(3, _page(), dirty=False)
        self.assertEqual(evicted, [1])


class BufferPoolDirtyFlushTests(unittest.TestCase):
    def test_dirty_page_is_flushed_on_eviction(self) -> None:
        flushed: list = []
        pool: _BufferPool = _BufferPool(
            capacity=2, on_evict=lambda pid, p: flushed.append(pid),
        )
        pool.put(1, _page(marker=1), dirty=True)
        pool.put(2, _page(), dirty=False)
        pool.put(3, _page(), dirty=False)
        self.assertEqual(flushed, [1])

    def test_clean_page_is_not_flushed_on_eviction(self) -> None:
        # The buffer pool notifies the callback on every eviction; the
        # callback itself must inspect dirty status and skip the flush
        # for clean pages.
        flushed: list = []
        def callback(page_id: int, payload: bytearray) -> None:
            if pool.is_dirty(page_id):
                flushed.append(page_id)

        pool = _BufferPool(capacity=2, on_evict=callback)
        pool.put(1, _page(marker=1), dirty=False)
        pool.put(2, _page(), dirty=False)
        pool.put(3, _page(), dirty=False)
        self.assertEqual(flushed, [])

    def test_evicted_dirty_page_payload_is_passed_to_callback(self) -> None:
        captured: list = []
        def capture(page_id: int, payload: bytearray) -> None:
            captured.append((page_id, bytes(payload[:8])))

        pool: _BufferPool = _BufferPool(capacity=1, on_evict=capture)
        pool.put(1, _page(marker=0xAB), dirty=True)
        pool.put(2, _page(marker=0xCD), dirty=False)
        self.assertEqual(len(captured), 1)
        evicted_id, evicted_head = captured[0]
        self.assertEqual(evicted_id, 1)
        self.assertEqual(evicted_head[0], 0xAB)

    def test_clear_dirty_does_not_evict(self) -> None:
        evicted: list = []
        pool: _BufferPool = _BufferPool(
            capacity=2, on_evict=lambda pid, p: evicted.append(pid),
        )
        pool.put(1, _page(), dirty=True)
        pool.put(2, _page(), dirty=True)
        pool.clear_dirty()
        pool.put(3, _page(), dirty=False)
        # Eviction runs only because of capacity, not dirty state.
        self.assertEqual(evicted, [1])


class BufferPoolCapacityTests(unittest.TestCase):
    def test_capacity_is_reported(self) -> None:
        pool: _BufferPool = _BufferPool(capacity=8, on_evict=lambda pid, p: None)
        self.assertEqual(pool.capacity, 8)

    def test_reject_zero_capacity(self) -> None:
        with self.assertRaises(ValueError):
            _BufferPool(capacity=0, on_evict=lambda pid, p: None)


class StorageEvictionIntegrationTests(unittest.TestCase):
    """Smoke test that Storage plugs _BufferPool eviction into disk I/O."""

    def test_storage_pool_capacity_is_buffer_pool_capacity(self) -> None:
        import os
        import tempfile
        from tinydb.storage import BUFFER_POOL_CAPACITY, Storage
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tiny.db")
            storage = Storage.open(path)
            try:
                self.assertEqual(
                    storage._pool.capacity, BUFFER_POOL_CAPACITY
                )
            finally:
                storage.close()


if __name__ == "__main__":
    unittest.main()