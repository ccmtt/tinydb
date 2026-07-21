"""Tests for ``tinydb.cli._split_statements`` and ``tinydb.cli.run_batch``.

The batch entry point splits a SQL text on ``;`` boundaries, skips whole-line
``--`` / ``#`` comments, executes each statement via ``Database.execute``, and
returns the exit code of the first failure (or ``0`` on full success). The
tests cover the splitter, the exit-code mapping, blank-line insertion, and
``--continue-on-error`` semantics.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from typing import List

from tinydb import (
    Database,
    InputError,
    QueryResult,
    StateError,
    TinyDBError,
)
from tinydb.cli import _split_statements, run_batch


class _FakeDatabase:
    """Records every ``execute`` call; configurable responses / exceptions."""

    def __init__(
        self,
        responses: "List[object] | None" = None,
        raise_on: "dict[str, BaseException] | None" = None,
    ) -> None:
        self.calls: List[str] = []
        self._responses = list(responses or [])
        self._raise_on = dict(raise_on or {})
        self._index = 0
        self.closed = False

    def execute(self, sql: str) -> QueryResult:
        self.calls.append(sql)
        if sql in self._raise_on:
            raise self._raise_on[sql]
        if self._index < len(self._responses):
            value = self._responses[self._index]
            self._index += 1
            if isinstance(value, BaseException):
                raise value
            return value
        return QueryResult((), (), 0)

    def close(self) -> None:
        self.closed = True


class SplitStatementsTests(unittest.TestCase):
    def test_split_statements_terminator_and_comments(self) -> None:
        sql = (
            "-- a comment\n"
            "SELECT 1;\n"
            "# another comment\n"
            "INSERT INTO t (id) VALUES (1);\n"
        )
        self.assertEqual(
            _split_statements(sql),
            ["SELECT 1", "INSERT INTO t (id) VALUES (1)"],
        )

    def test_split_statements_multiline_statement_without_trailing_semicolon(
        self,
    ) -> None:
        sql = (
            "INSERT INTO t (\n"
            "  id,\n"
            "  name\n"
            ") VALUES (1, 'alice')\n"
        )
        self.assertEqual(
            _split_statements(sql),
            ["INSERT INTO t (\n  id,\n  name\n) VALUES (1, 'alice')"],
        )

    def test_split_statements_skips_blank_and_whitespace_lines(self) -> None:
        sql = "\n\n   \nSELECT 1;\n\n   \nSELECT 2;\n"
        self.assertEqual(_split_statements(sql), ["SELECT 1", "SELECT 2"])

    def test_split_statements_returns_empty_list_for_blank_input(self) -> None:
        self.assertEqual(_split_statements(""), [])
        self.assertEqual(_split_statements("\n\n   \n"), [])

    def test_split_statements_returns_empty_list_for_only_comments(self) -> None:
        self.assertEqual(_split_statements("-- c1\n# c2\n-- c3\n"), [])


class RunBatchExitCodeTests(unittest.TestCase):
    def test_run_batch_executes_sequence_writes_query_results_to_output_stream(
        self,
    ) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # CREATE TABLE
                QueryResult((), (), 1),  # INSERT
                QueryResult(("id",), ((1,),), 0),  # SELECT
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        rc = run_batch(
            db,
            "CREATE TABLE t (id INT);\nINSERT INTO t (id) VALUES (1);\nSELECT id FROM t;\n",
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            db.calls,
            ["CREATE TABLE t (id INT)", "INSERT INTO t (id) VALUES (1)", "SELECT id FROM t"],
        )
        # Three rendered result blocks in output_stream.
        # CREATE TABLE → empty rows + 0 affected → "(empty result)".
        # INSERT → empty rows + 1 affected → "(1 rows affected)".
        # SELECT → 1 row → "(1 rows affected)".
        output = out.getvalue()
        self.assertEqual(output.count("(empty result)"), 1)
        self.assertEqual(output.count("1 rows affected"), 2)
        # No errors written.
        self.assertEqual(err.getvalue(), "")

    def test_run_batch_terminates_on_first_error_by_default(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # CREATE TABLE
                StateError("missing table"),  # SELECT fails
                QueryResult((), (), 1),  # third statement (must NOT run)
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        rc = run_batch(
            db,
            "CREATE TABLE t (id INT);\nSELECT * FROM missing;\nINSERT INTO t (id) VALUES (1);\n",
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        # Exit code for StateError is 2.
        self.assertEqual(rc, 2)
        # The third statement was NOT executed.
        self.assertEqual(db.calls, ["CREATE TABLE t (id INT)", "SELECT * FROM missing"])
        # The error reached error_stream.
        self.assertIn("StateError: missing table", err.getvalue())

    def test_run_batch_continues_on_error_when_continue_on_error_true(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # CREATE TABLE
                StateError("missing table"),  # SELECT fails
                QueryResult((), (), 1),  # INSERT still runs
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        rc = run_batch(
            db,
            "CREATE TABLE t (id INT);\nSELECT * FROM missing;\nINSERT INTO t (id) VALUES (1);\n",
            continue_on_error=True,
            output_stream=out,
            error_stream=err,
        )
        # Exit code = exit_code_for_error(StateError) = 2.
        self.assertEqual(rc, 2)
        # All three statements executed.
        self.assertEqual(
            db.calls,
            [
                "CREATE TABLE t (id INT)",
                "SELECT * FROM missing",
                "INSERT INTO t (id) VALUES (1)",
            ],
        )
        # The error reached error_stream; the third statement's success
        # result also reached output_stream.
        self.assertIn("StateError: missing table", err.getvalue())
        self.assertIn("(1 rows affected)", out.getvalue())

    def test_run_batch_skips_whole_line_comments(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),
                QueryResult((), (), 1),
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        rc = run_batch(
            db,
            "-- header comment\n"
            "# another comment\n"
            "CREATE TABLE t (id INT);\n"
            "INSERT INTO t (id) VALUES (1);\n",
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            db.calls,
            ["CREATE TABLE t (id INT)", "INSERT INTO t (id) VALUES (1)"],
        )

    def test_run_batch_exit_code_matches_error_class(self) -> None:
        # InputError → exit code 2.
        db = _FakeDatabase(raise_on={"BAD SQL": InputError("bad SQL")})
        out, err = io.StringIO(), io.StringIO()
        rc = run_batch(
            db,
            "BAD SQL;\n",
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 2)
        self.assertIn("InputError: bad SQL", err.getvalue())

    def test_run_batch_appends_blank_line_after_each_result(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),
                QueryResult((), (), 1),
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        run_batch(
            db,
            "CREATE TABLE t (id INT);\nINSERT INTO t (id) VALUES (1);\n",
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        # Each rendered result is followed by a blank line: format_query_result
        # already ends with "\n", and run_batch appends another "\n".
        output = out.getvalue()
        self.assertIn("\n\n", output)

    def test_run_batch_returns_zero_when_no_statements(self) -> None:
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        rc = run_batch(
            db,
            "-- only comments\n# nothing else\n",
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(db.calls, [])


class RunBatchEndToEndTests(unittest.TestCase):
    """End-to-end tests against a real ``Database`` against a temp .db file."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")

    def _open_db(self) -> Database:
        db = Database.open(self.path)
        self.addCleanup(db.close)
        return db

    def test_run_batch_full_lifecycle_against_real_database(self) -> None:
        db = self._open_db()
        out, err = io.StringIO(), io.StringIO()
        sql = (
            "CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL);\n"
            "INSERT INTO t (id, name) VALUES (1, 'alice');\n"
            "INSERT INTO t (id, name) VALUES (2, 'bob');\n"
            "SELECT id, name FROM t;\n"
        )
        rc = run_batch(
            db,
            sql,
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        self.assertIn("alice", out.getvalue())
        self.assertIn("bob", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_run_batch_transaction_block_persists(self) -> None:
        db = self._open_db()
        out, err = io.StringIO(), io.StringIO()
        sql = (
            "CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL);\n"
            "BEGIN;\n"
            "INSERT INTO t (id, name) VALUES (1, 'alice');\n"
            "INSERT INTO t (id, name) VALUES (2, 'bob');\n"
            "COMMIT;\n"
        )
        rc = run_batch(
            db,
            sql,
            continue_on_error=False,
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        # Rows are visible after COMMIT.
        result = db.execute("SELECT id, name FROM t")
        self.assertEqual(result.rows, ((1, "alice"), (2, "bob")))


if __name__ == "__main__":
    unittest.main()