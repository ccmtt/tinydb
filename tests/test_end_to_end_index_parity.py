"""End-to-end index parity tests (WP08 task group 6).

The end-to-end index parity capability requires that, on the same
data set, a ``WHERE`` query routed through an index returns a
``QueryResult`` byte-for-byte identical to the same query
evaluated by a full-table scan. Predicate shapes that are not
index-eligible (top-level ``OR`` or ``<>``) must fall back to the
full-table scan while still returning the same results.

The tests below use only the public ``tinydb`` package root — no
internal module is imported — and the parity is asserted through
the ``QueryResult`` value equality, which is the only contract the
public surface knows about.
"""

from __future__ import annotations

import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import make_temp_db_path  # noqa: E402

from tinydb import Database  # noqa: E402


class _E2EParityHarness:
    """Holds a disposable ``.db`` path and a fresh ``Database``
    handle for a single test method."""

    def __init__(self, test_case: unittest.TestCase) -> None:
        self._tmp = make_temp_db_path()
        test_case.addCleanup(self._tmp.cleanup)
        self.path = self._tmp.db_path

    def open(self) -> Database:
        return Database.open(self.path)


class _SeedData:
    """A reusable value distribution designed to exercise equality
    and range boundaries distinctly.

    Six ``(id, score)`` pairs around the thresholds 20, 30, 40, 50
    so every closed / half-open / open range in the parity tests
    returns a non-empty, non-vacuous set.
    """

    rows = (
        (1, 10),
        (2, 20),
        (3, 30),
        (4, 40),
        (5, 50),
        (6, 60),
    )


class IndexScanParityTests(unittest.TestCase):
    """WP08 §6: indexed and full-scan paths return identical results."""

    def _seed(self, db: Database) -> None:
        db.execute(
            "CREATE TABLE scores (id INT PRIMARY KEY, score INT NOT NULL)"
        )
        for row_id, score in _SeedData.rows:
            db.execute(
                "INSERT INTO scores (id, score) "
                f"VALUES ({row_id}, {score})"
            )

    def test_equality_and_range_parity_before_and_after_index(self) -> None:
        """Capture the full-table-scan result set for each query,
        then ``CREATE INDEX`` and capture the index-path result
        set; assert byte-for-byte equality of columns and rows.

        The four queries exercise every supported range shape that
        could be plausibly reached in user code:
          * equality:           score = 30
          * closed range:       20 <= score <= 40
          * half-open range:    20 <  score <= 40
          * open range:         20 <  score <  50
        """

        harness = _E2EParityHarness(self)

        # Phase 1: full-table-scan baseline. No index, so the
        # executor must use the full-scan path.
        baseline = harness.open()
        self.addCleanup(baseline.close)
        self._seed(baseline)

        baseline_equality = baseline.execute(
            "SELECT id, score FROM scores WHERE score = 30"
        )
        baseline_closed = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score >= 20 AND score <= 40 ORDER BY score"
        )
        baseline_half_open = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score > 20 AND score <= 40 ORDER BY score"
        )
        # Open range uses a different upper bound (50) than the
        # closed range (40) so the three range shapes produce
        # genuinely distinct row sets on this data distribution.
        baseline_open = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score > 30 AND score < 50 ORDER BY score"
        )

        # Phase 2: build the index and re-run the *same* queries.
        # The post-index results must equal the pre-index results
        # byte-for-byte (same columns, same rows, same order).
        baseline.execute(
            "CREATE INDEX scores_score_idx ON scores (score)"
        )

        indexed_equality = baseline.execute(
            "SELECT id, score FROM scores WHERE score = 30"
        )
        indexed_closed = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score >= 20 AND score <= 40 ORDER BY score"
        )
        indexed_half_open = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score > 20 AND score <= 40 ORDER BY score"
        )
        indexed_open = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score > 30 AND score < 50 ORDER BY score"
        )

        # Equality result: the executor returns rows in id order
        # for equality lookups (no ORDER BY in the query).
        self.assertEqual(indexed_equality.columns, baseline_equality.columns)
        self.assertEqual(indexed_equality.rows, baseline_equality.rows)
        self.assertEqual(indexed_equality.rows, ((3, 30),))

        # Range results: the rows are returned in score order
        # because the queries carry ``ORDER BY score``.
        for labelled, indexed, baseline_result in (
            ("closed", indexed_closed, baseline_closed),
            ("half-open", indexed_half_open, baseline_half_open),
            ("open", indexed_open, baseline_open),
        ):
            with self.subTest(range_shape=labelled):
                self.assertEqual(indexed.columns, baseline_result.columns)
                self.assertEqual(indexed.rows, baseline_result.rows)

        # Sanity: the four distinct result sets are themselves
        # distinct, so a hypothetical "every range returns the
        # same rows" bug would be caught here.
        self.assertNotEqual(
            baseline_closed.rows,
            baseline_half_open.rows,
        )
        self.assertNotEqual(
            baseline_half_open.rows,
            baseline_open.rows,
        )

    def test_non_eligible_predicate_falls_back_identically(self) -> None:
        """Predicate shapes that are not index-eligible (top-level
        ``OR`` and ``<>``) must still produce correct results
        because the planner falls back to the full-table scan.

        The seeded table has an index on ``score``. The two
        queries below MUST NOT use the index path, yet they MUST
        return results identical to what they would return if
        the index did not exist.
        """

        harness = _E2EParityHarness(self)

        # Phase 1: full-table-scan baseline for the non-eligible
        # shapes, captured before the index is created.
        baseline = harness.open()
        self.addCleanup(baseline.close)
        self._seed(baseline)

        baseline_or = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score > 50 OR score < 20 ORDER BY score"
        )
        baseline_ne = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score <> 30 ORDER BY score"
        )

        # Phase 2: create the index, re-run the same queries; the
        # executor must fall back to the full-table scan because
        # ``OR`` and ``<>`` are documented as non-eligible.
        baseline.execute(
            "CREATE INDEX scores_score_idx ON scores (score)"
        )

        indexed_or = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score > 50 OR score < 20 ORDER BY score"
        )
        indexed_ne = baseline.execute(
            "SELECT id, score FROM scores "
            "WHERE score <> 30 ORDER BY score"
        )

        for label, indexed, baseline_result in (
            ("top-level OR", indexed_or, baseline_or),
            ("<> comparison", indexed_ne, baseline_ne),
        ):
            with self.subTest(predicate_shape=label):
                self.assertEqual(indexed.columns, baseline_result.columns)
                self.assertEqual(indexed.rows, baseline_result.rows)

        # Sanity: the two predicates return different results on
        # this data, so a "both queries return the same thing"
        # bug would be visible.
        self.assertNotEqual(indexed_or.rows, indexed_ne.rows)


if __name__ == "__main__":
    unittest.main()