"""End-to-end CLI tests via subprocess (WP08 task group 10).

The CLI end-to-end capability requires that ``python -m tinydb``
drives the composed stack end-to-end — rendering successful results
and mapping public error categories to the documented exit codes
(``0`` for success; ``2`` for ``InputError`` / ``StateError`` /
``ConstraintError`` / ``UnsupportedOperationError``; ``3`` for
``StorageError``; ``4`` for ``InternalError``) — without the test
process importing any internal module.

These tests route every assertion through ``run_cli_subprocess``
(``tests/e2e_support.py``), which launches ``sys.executable -m
tinydb`` against a fresh ``.db`` file in a per-test temporary
directory and returns the captured ``(stdout, stderr, returncode)``
triple.
"""

from __future__ import annotations

import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from e2e_support import make_temp_db_path, run_cli_subprocess  # noqa: E402


class CLIEndToEndTests(unittest.TestCase):
    """WP08 §10: the CLI subprocess drives the full stack."""

    def test_batch_over_stdin_renders_results_and_exits_zero(self) -> None:
        """A multi-statement batch fed over ``--sql -`` exits ``0``
        and renders the ``QueryResult`` (header, rows, affected-row
        summaries) on stdout for each statement."""

        harness = make_temp_db_path()
        try:
            sql = (
                "CREATE TABLE notes ("
                "id INT PRIMARY KEY, body TEXT NOT NULL"
                ");\n"
                "INSERT INTO notes (id, body) VALUES (1, 'hello');\n"
                "INSERT INTO notes (id, body) VALUES (2, 'world');\n"
                "SELECT id, body FROM notes ORDER BY id;\n"
            )
            result = run_cli_subprocess(harness.db_path, sql)
            self.assertEqual(
                result.returncode, 0,
                f"expected exit 0, got {result.returncode}; "
                f"stderr={result.stderr!r}",
            )
            # ``SELECT id, body FROM notes ORDER BY id`` must render a
            # two-row header+body. The renderer emits the column names
            # and the row tuples.
            self.assertIn("id", result.stdout)
            self.assertIn("body", result.stdout)
            self.assertIn("hello", result.stdout)
            self.assertIn("world", result.stdout)
            # The two ``INSERT`` statements should each report
            # ``(1 rows affected)``.
            self.assertEqual(result.stdout.count("(1 rows affected)"), 2)
            # No public error category on stderr for a successful run.
            self.assertNotIn("Error", result.stderr)
        finally:
            harness.cleanup()

    def test_error_category_maps_to_documented_exit_code(self) -> None:
        """A script whose second statement violates a typed-column
        constraint exits with code ``2`` and renders the public
        ``ConstraintError`` on stderr. The first (successful)
        statement proves the CLI reaches the executor before the
        failure is mapped to the documented exit code."""

        harness = make_temp_db_path()
        try:
            sql = (
                "CREATE TABLE notes ("
                "id INT PRIMARY KEY, body TEXT NOT NULL"
                ");\n"
                "INSERT INTO notes (id, body) VALUES (1, 42);\n"
            )
            result = run_cli_subprocess(harness.db_path, sql)
            self.assertEqual(
                result.returncode, 2,
                f"expected exit 2 for constraint violation, got "
                f"{result.returncode}; stderr={result.stderr!r}",
            )
            # The rendered public error category must appear on stderr.
            self.assertIn(
                "ConstraintError", result.stderr,
                "stderr must contain the public ConstraintError class",
            )
        finally:
            harness.cleanup()


if __name__ == "__main__":
    unittest.main()