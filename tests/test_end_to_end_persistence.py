"""End-to-end persistence round-trip tests (WP08 task group 3).

The end-to-end persistence capability requires that data, schema,
and indexes survive a clean ``Database.close()`` followed by a
fresh ``Database.open()`` on the same ``.db`` file. The tests in
this module drive the *public* ``tinydb.Database`` API only — no
internal modules are imported — and they assert on the public
``tinydb.QueryResult`` shape.

The Scenario under test:

* ``test_rows_and_schema_survive_reopen`` — create a table,
  insert rows, close, reopen; ``SELECT *`` returns the same
  columns and rows in the same order.

* ``test_index_usable_after_reopen`` — create an index, insert
  rows, close, reopen; equality and range ``WHERE`` clauses on
  the indexed column return the correct rows.

These tests are *intentionally* end-to-end: they cover the same
boundary invariants as the WP03/WP05 unit tests, but they do so
through the public API so a regression that disables one boundary
but pretends to satisfy another is caught here, too.
"""

from __future__ import annotations

import os
import sys
import unittest

# The shared end-to-end harness lives alongside the test modules.
# ``unittest discover -s tests`` runs with the test directory as
# the working directory, so a plain import resolves the sibling
# module. The ``sys.path`` insertion makes the same code work when
# a single test module is invoked directly via
# ``python -m unittest tests.<module>``.
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import make_temp_db_path  # noqa: E402

import tinydb  # noqa: E402
from tinydb import Database, QueryResult  # noqa: E402


class _E2EPersistenceHarness:
    """Thin helper that creates a fresh ``Database`` bound to a
    disposable file path and registers cleanup on the test case.

    The helper is local to this module so the boundary test only
    sees the public root + stdlib; it never reaches into internal
    modules.
    """

    def __init__(self, test_case: unittest.TestCase) -> None:
        self._tmp = make_temp_db_path()
        test_case.addCleanup(self._tmp.cleanup)
        self.path = self._tmp.db_path

    def open(self) -> Database:
        return Database.open(self.path)

    def open_fresh(self) -> Database:
        """Open a new ``Database`` against the same file path.

        Used after a previous handle has been closed and dropped
        to prove that the on-disk state is read back independently
        of the in-memory state.
        """
        return Database.open(self.path)


class EndToEndPersistenceRoundTripTests(unittest.TestCase):
    """WP08 §3: data, schema, and indexes survive a reopen."""

    def test_rows_and_schema_survive_reopen(self) -> None:
        harness = _E2EPersistenceHarness(self)

        # Write phase: create table, insert three rows.
        writer = harness.open()
        self.addCleanup(writer.close)
        writer.execute(
            "CREATE TABLE users (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        writer.execute(
            "INSERT INTO users (id, name) VALUES (1, 'alice')"
        )
        writer.execute(
            "INSERT INTO users (id, name) VALUES (2, 'bob')"
        )
        writer.execute(
            "INSERT INTO users (id, name) VALUES (3, 'carol')"
        )
        before = writer.execute("SELECT id, name FROM users ORDER BY id")
        writer.close()

        # Reopen the same file path with a brand-new Database
        # instance. The schema, the rows, and the projection order
        # must all survive.
        reader = harness.open_fresh()
        try:
            after = reader.execute(
                "SELECT id, name FROM users ORDER BY id"
            )
        finally:
            reader.close()

        self.assertIsInstance(after, QueryResult)
        # Column order must be identical.
        self.assertEqual(after.columns, ("id", "name"))
        # Row content must be identical, row order must be
        # identical (the SELECT requested ORDER BY id).
        self.assertEqual(after.rows, before.rows)
        self.assertEqual(
            after.rows,
            (
                (1, "alice"),
                (2, "bob"),
                (3, "carol"),
            ),
        )
        # SELECT statements do not change row counts so the
        # ``affected_rows`` field stays at the documented zero,
        # but the public contract never lets it go negative.
        self.assertEqual(after.affected_rows, 0)

    def test_index_usable_after_reopen(self) -> None:
        harness = _E2EPersistenceHarness(self)

        # Write phase: create table, create index on the ``score``
        # column, insert a representative distribution of values.
        writer = harness.open()
        self.addCleanup(writer.close)
        writer.execute(
            "CREATE TABLE scores (id INT PRIMARY KEY, score INT NOT NULL)"
        )
        writer.execute("CREATE INDEX scores_score_idx ON scores (score)")
        # Insert values clustered around boundaries so equality
        # and range ``WHERE``s all return distinct, non-empty sets.
        for pair in (
            (1, 10),
            (2, 20),
            (3, 30),
            (4, 40),
            (5, 50),
            (6, 60),
        ):
            writer.execute(
                "INSERT INTO scores (id, score) "
                f"VALUES ({pair[0]}, {pair[1]})"
            )
        writer.close()

        # Reopen and verify the index path is still usable for
        # both equality and range lookups.
        reader = harness.open_fresh()
        try:
            equality = reader.execute(
                "SELECT id, score FROM scores WHERE score = 30"
            )
            inclusive_range = reader.execute(
                "SELECT id, score FROM scores "
                "WHERE score >= 20 AND score <= 40 "
                "ORDER BY score"
            )
            half_open_range = reader.execute(
                "SELECT id, score FROM scores "
                "WHERE score > 20 AND score <= 40 "
                "ORDER BY score"
            )
            open_range = reader.execute(
                "SELECT id, score FROM scores "
                "WHERE score > 20 AND score < 50 "
                "ORDER BY score"
            )
        finally:
            reader.close()

        # Equality: the index lookup must return exactly the row
        # whose score equals 30.
        self.assertEqual(
            equality.rows,
            ((3, 30),),
        )
        # Inclusive range: scores in [20, 40].
        self.assertEqual(
            inclusive_range.rows,
            ((2, 20), (3, 30), (4, 40)),
        )
        # Half-open range: scores in (20, 40] — excludes 20,
        # includes 40.
        self.assertEqual(
            half_open_range.rows,
            ((3, 30), (4, 40)),
        )
        # Open range: scores in (20, 50) — excludes both bounds.
        self.assertEqual(
            open_range.rows,
            ((3, 30), (4, 40)),
        )

    def test_reopen_preserves_query_result_shape(self) -> None:
        """Sanity check that the public ``QueryResult`` attributes
        we depend on (columns / rows / affected_rows) are
        populated identically across a close/reopen boundary."""
        harness = _E2EPersistenceHarness(self)
        writer = harness.open()
        self.addCleanup(writer.close)
        writer.execute(
            "CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL)"
        )
        writer.execute("INSERT INTO t (id, name) VALUES (1, 'x')")
        writer.close()

        reader = harness.open_fresh()
        try:
            result = reader.execute(
                "SELECT id, name FROM t ORDER BY id"
            )
        finally:
            reader.close()

        # ``QueryResult`` is the public surface here; this is the
        # type the executor returns and the only type the CLI
        # knows how to format.
        self.assertIsInstance(result, tinydb.QueryResult)
        self.assertEqual(set(result.columns), {"id", "name"})
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(len(result.rows[0]), 2)
        self.assertGreaterEqual(result.affected_rows, 0)


if __name__ == "__main__":
    unittest.main()