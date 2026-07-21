"""End-to-end scale and structural pressure tests (WP08 task group 7).

The end-to-end scale capability requires that the composed system
remains correct when the working set substantially exceeds the
64-page buffer pool and forces B-tree page splits on indexed
columns. The tests in this module drive the *public*
``tinydb.Database`` surface only — no internal modules are
imported — and assert correctness through the public
``QueryResult`` API.

The row count is derived from the documented buffer pool capacity
(``Storage.BUFFER_POOL_CAPACITY = 64``) plus a generous margin.
The point is to force eviction + page splits, not to assert a
specific page count, so the absolute number is not pinned to a
critical value.
"""

from __future__ import annotations

import os
import sys
import time
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import make_temp_db_path  # noqa: E402

from tinydb import Database, QueryResult  # noqa: E402


# Documented buffer-pool capacity (Storage.BUFFER_POOL_CAPACITY).
# This is the architectural anchor: the row count must be large
# enough that the working set exceeds 64 pages of state.
_BUFFER_POOL_PAGES: int = 64
_PAGE_SIZE_BYTES: int = 4096
# Roughly how many ``(id INT, score INT, name TEXT)`` rows fit on
# a single data page. The estimate is intentionally conservative
# (header + slot directory leaves room for ~30 typical rows).
_ESTIMATED_ROWS_PER_PAGE: int = 30
# We deliberately exceed the buffer pool by a wide margin (≈10×)
# so that the test does not depend on exact per-row sizing. The
# absolute row count is therefore robust to small changes in
# schema or page layout.
_ROWS_PER_PAGE_MARGIN: int = 10
_SCALE_ROW_COUNT: int = (
    _BUFFER_POOL_PAGES * _ESTIMATED_ROWS_PER_PAGE * _ROWS_PER_PAGE_MARGIN
)


class _E2EScaleHarness:
    """Disposable ``.db`` path holder, plus a helper to build the
    baseline large data set inside a single explicit
    ``BEGIN…COMMIT`` so we don't pay WAL cost per row."""

    def __init__(self, test_case: unittest.TestCase) -> None:
        self._tmp = make_temp_db_path()
        test_case.addCleanup(self._tmp.cleanup)
        self.path = self._tmp.db_path

    def open(self) -> Database:
        return Database.open(self.path)


def _build_scale_data(db: Database, row_count: int) -> None:
    """Seed ``row_count`` rows into ``scores`` and build the index.

    The data set uses a single explicit transaction so we don't
    pay WAL cost per row. Each row has a deterministic ``score``
    in ``[0, row_count)`` which gives every equality and range
    query a known, non-vacuous answer.
    """

    db.execute(
        "CREATE TABLE scores ("
        "id INT PRIMARY KEY, score INT NOT NULL, name TEXT NOT NULL"
        ")"
    )
    db.execute("CREATE INDEX scores_score_idx ON scores (score)")
    db.execute("BEGIN")
    # Insert in batches so the SQL text stays compact and the
    # parser's input buffer is not stressed.
    BATCH = 500
    next_id = 1
    while next_id <= row_count:
        end_id = min(next_id + BATCH - 1, row_count)
        # Build one INSERT per row (the parser supports only a
        # single VALUES tuple per INSERT, see parser._parse_insert)
        # but wrap them in a single transaction so the WAL flush
        # is amortised across the batch.
        for row_id in range(next_id, end_id + 1):
            db.execute(
                "INSERT INTO scores (id, score, name) "
                f"VALUES ({row_id}, {row_id - 1}, 'row-{row_id}')"
            )
        next_id = end_id + 1
    db.execute("COMMIT")


class EndToEndScaleTests(unittest.TestCase):
    """WP08 §7: reads and writes remain correct beyond the
    64-page buffer-pool capacity."""

    def test_large_dataset_forces_eviction_and_splits(self) -> None:
        """Insert enough rows to substantially exceed the
        buffer-pool capacity and force B-tree page splits on the
        indexed column. Assert:

        * A full-table ``SELECT`` returns the inserted row count.
        * Equality lookups return the right single row.
        * Range lookups return the right multi-row sets.
        * ``UPDATE`` with a ``WHERE`` clause reports the correct
          affected row count.
        * ``DELETE`` with a ``WHERE`` clause reports the correct
          affected row count.
        """

        harness = _E2EScaleHarness(self)

        writer = harness.open()
        self.addCleanup(writer.close)
        started = time.monotonic()
        _build_scale_data(writer, _SCALE_ROW_COUNT)
        # The seed must finish quickly; the design commits to
        # "seconds" runtime. If it creeps past that, the test
        # surfaces a real perf regression rather than silently
        # bloating the suite.
        seed_seconds = time.monotonic() - started
        self.assertLess(
            seed_seconds,
            30.0,
            f"scale seed took {seed_seconds:.1f}s — exceeds seconds-scale budget",
        )

        # A full-table ``SELECT`` reports the full inserted row count
        # even though the data set lives across many buffer-pool
        # evictions and page splits. The engine intentionally rejects a
        # bare ``COUNT(*)`` without ``GROUP BY`` (see the archived
        # sql-parsing / query-execution contracts), so the total row
        # count is observed as ``len(result.rows)``.
        count = writer.execute("SELECT id FROM scores")
        self.assertIsInstance(count, QueryResult)
        self.assertEqual(len(count.rows), _SCALE_ROW_COUNT)

        # Equality lookup on the indexed ``score`` column. Pick a
        # deterministic key inside the seeded range so the
        # expected row is known a priori.
        target_score = _SCALE_ROW_COUNT // 2  # corresponds to id = target + 1
        equality = writer.execute(
            "SELECT id, score FROM scores WHERE score = "
            f"{target_score}"
        )
        self.assertEqual(len(equality.rows), 1)
        self.assertEqual(equality.rows[0], (target_score + 1, target_score))

        # Range lookup: scores in [0, 10). On a uniform seed this
        # returns exactly ten rows (the first ten ids), which is
        # distinct from the equality result above so a
        # degenerate "all lookups return the same rows" bug is
        # visible.
        range_query = writer.execute(
            "SELECT id, score FROM scores "
            "WHERE score >= 0 AND score < 10 ORDER BY score"
        )
        self.assertEqual(len(range_query.rows), 10)
        for index, row in enumerate(range_query.rows):
            self.assertEqual(row, (index + 1, index))

        # ``UPDATE`` with a ``WHERE`` clause. Rewrite the five lowest
        # rows to a sentinel score that is outside the seeded range
        # (``[0, row_count)``), so the follow-up equality DELETE has a
        # known target. A negative literal is avoided because the
        # engine parses ``-1`` as a unary expression, which is not
        # supported in a WHERE value position.
        sentinel = _SCALE_ROW_COUNT
        update = writer.execute(
            f"UPDATE scores SET score = {sentinel} WHERE score < 5"
        )
        self.assertEqual(update.affected_rows, 5)

        # ``DELETE`` with a ``WHERE`` clause. Remove the same
        # five rows we just updated and check the affected count.
        delete = writer.execute(
            f"DELETE FROM scores WHERE score = {sentinel}"
        )
        self.assertEqual(delete.affected_rows, 5)

        # Final row count: original minus the five we deleted.
        final_count = writer.execute("SELECT id FROM scores")
        self.assertEqual(
            len(final_count.rows),
            _SCALE_ROW_COUNT - 5,
        )

    def test_large_dataset_survives_reopen(self) -> None:
        """Write the large data set, ``close()``, reopen; a full-table
        ``SELECT`` must still return the inserted count. This proves
        that the eviction + split cycle wrote dirty pages back to disk
        correctly."""

        harness = _E2EScaleHarness(self)

        writer = harness.open()
        self.addCleanup(writer.close)
        _build_scale_data(writer, _SCALE_ROW_COUNT)
        writer.close()

        reader = harness.open()
        try:
            reopened = reader.execute("SELECT id FROM scores")
        finally:
            reader.close()

        self.assertEqual(
            len(reopened.rows),
            _SCALE_ROW_COUNT,
        )


if __name__ == "__main__":
    unittest.main()