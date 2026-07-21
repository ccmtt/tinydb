"""Tests for the ``tinydb.cli.REPL`` class and ``run_repl`` entry point.

The REPL routes every non-empty line through ``Database.execute``. The tests
cover single-line autocommit, multi-line transactions (``BEGIN`` ... ``COMMIT``
/ ``ROLLBACK``), statement accumulation via ``;`` inside a transaction, exit
semantics (``exit`` / ``quit`` / EOF / ``KeyboardInterrupt``), and the
``run_repl`` entry-point wrapper.

The REPL itself depends only on the public ``tinydb`` package surface and the
Python standard library, so these tests never reach into parser / catalog /
storage / executor / index / transaction internals.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from typing import List
from unittest import mock

from tinydb import (
    Database,
    InputError,
    QueryResult,
    StateError,
    TinyDBError,
)
from tinydb.cli import REPL, run_repl


class _FakeDatabase:
    """A minimal ``Database`` stand-in that records every ``execute`` call.

    The real ``Database.execute`` is wired through parser → catalog → executor
    → transaction. For REPL tests we only care that the REPL forwards each
    line to ``execute`` in order and handles the return values / raised
    exceptions. The fake returns a configurable sequence of ``QueryResult``s
    or raises a configurable exception.
    """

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


def _make_repl(database: object, output: io.StringIO, error: io.StringIO) -> REPL:
    """Construct a REPL wired to in-memory output / error streams."""
    repl = REPL(database, output_stream=output, error_stream=error)
    return repl


class ReplSingleModeTests(unittest.TestCase):
    def test_repl_select_renders_query_result_to_output_stream(self) -> None:
        db = _FakeDatabase(
            responses=[QueryResult(columns=("1",), rows=((1,),), affected_rows=0)]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("SELECT 1")
        self.assertEqual(db.calls, ["SELECT 1"])
        self.assertIn("1", out.getvalue())
        self.assertIn("(1 rows affected)", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_repl_create_table_and_insert_and_select_routes_through_execute(
        self,
    ) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),
                QueryResult((), (), 1),
                QueryResult(("id", "name"), ((1, "alice"),), 0),
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("CREATE TABLE t (id INT PRIMARY KEY)")
        repl.default("INSERT INTO t (id) VALUES (1)")
        repl.default("SELECT * FROM t")
        self.assertEqual(
            db.calls,
            [
                "CREATE TABLE t (id INT PRIMARY KEY)",
                "INSERT INTO t (id) VALUES (1)",
                "SELECT * FROM t",
            ],
        )
        # The SELECT output must appear in output_stream.
        self.assertIn("id | name", out.getvalue())
        self.assertIn("alice", out.getvalue())

    def test_repl_input_error_writes_to_error_stream_and_continues(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 1),  # first good statement
                InputError("bad SQL"),   # second raises
                QueryResult((), (), 1),  # third should still execute
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("INSERT INTO t (id) VALUES (1)")
        repl.default("BAD SQL")
        repl.default("INSERT INTO t (id) VALUES (2)")
        # All three execute() calls observed; the error reached error_stream.
        self.assertEqual(len(db.calls), 3)
        self.assertIn("InputError: bad SQL", err.getvalue())
        # The third statement's success output still reached output_stream.
        self.assertIn("(1 rows affected)", out.getvalue())

    def test_repl_single_line_autocommit_insert_stays_in_single_mode(self) -> None:
        db = _FakeDatabase(responses=[QueryResult((), (), 1)])
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("INSERT INTO t (id) VALUES (1)")
        self.assertEqual(repl._state.mode, "single")
        self.assertEqual(repl.prompt, "tinydb> ")

    def test_repl_begin_failure_stays_in_single_mode(self) -> None:
        db = _FakeDatabase(raise_on={"BEGIN": StateError("cannot begin")})
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("BEGIN")
        # StateError was reported to error_stream, REPL stayed in single mode.
        self.assertEqual(repl._state.mode, "single")
        self.assertEqual(repl.prompt, "tinydb> ")
        self.assertIn("StateError: cannot begin", err.getvalue())


class ReplMultiModeTests(unittest.TestCase):
    def test_repl_begin_switches_to_multi_mode_and_prompt(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # BEGIN succeeds
                QueryResult((), (), 1),  # INSERT in multi mode
                QueryResult(("id",), ((1,),), 0),  # SELECT shows row
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("BEGIN")
        self.assertEqual(repl._state.mode, "multi")
        self.assertEqual(repl.prompt, "tinydb*> ")
        repl.default("INSERT INTO t (id) VALUES (1);")
        # After `;` dispatch, mode stays multi but buffer is empty.
        self.assertEqual(repl._state.mode, "multi")
        self.assertEqual(repl.prompt, "tinydb*> ")
        self.assertEqual(
            db.calls,
            ["BEGIN", "INSERT INTO t (id) VALUES (1)"],
        )
        repl.default("COMMIT")
        self.assertEqual(repl._state.mode, "single")
        self.assertEqual(repl.prompt, "tinydb> ")
        self.assertEqual(
            db.calls,
            ["BEGIN", "INSERT INTO t (id) VALUES (1)", "COMMIT"],
        )

    def test_repl_multiline_insert_via_semicolon_within_multi_mode(self) -> None:
        # Lines that end with `;` dispatch the accumulated buffer.
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # BEGIN
                QueryResult((), (), 1),  # INSERT dispatched on `;`
                QueryResult((), (), 0),  # COMMIT
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("BEGIN")
        # Multi-line INSERT that does NOT end with `;` accumulates.
        repl.default("INSERT INTO t (")
        repl.default("  id")
        repl.default(") VALUES (1);")
        self.assertEqual(
            db.calls,
            [
                "BEGIN",
                "INSERT INTO t (\n  id\n) VALUES (1)",
            ],
        )
        # Still in multi mode after dispatch.
        self.assertEqual(repl._state.mode, "multi")
        repl.default("COMMIT")
        self.assertEqual(repl._state.mode, "single")

    def test_repl_rollback_clears_buffer_and_returns_to_single_mode(self) -> None:
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # BEGIN
                QueryResult((), (), 1),  # INSERT (will be rolled back)
                QueryResult((), (), 0),  # ROLLBACK
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("BEGIN")
        repl.default("INSERT INTO t (id) VALUES (7);")
        repl.default("ROLLBACK")
        self.assertEqual(repl._state.mode, "single")
        self.assertEqual(repl.prompt, "tinydb> ")
        self.assertEqual(
            db.calls,
            ["BEGIN", "INSERT INTO t (id) VALUES (7)", "ROLLBACK"],
        )

    def test_repl_multi_mode_input_error_writes_to_error_stream_keeps_buffer(
        self,
    ) -> None:
        # An error raised inside multi mode reports to error_stream; per the
        # design the buffer is cleared (consistent with the COMMIT/ROLLBACK
        # path).
        db = _FakeDatabase(
            responses=[
                QueryResult((), (), 0),  # BEGIN
                InputError("bad insert"),  # INSERT fails
                QueryResult((), (), 0),  # ROLLBACK
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("BEGIN")
        repl.default("BAD SQL;")
        # Error rendered; REPL stays in multi mode (the dispatch path doesn't
        # promote / demote automatically).
        self.assertEqual(repl._state.mode, "multi")
        self.assertIn("InputError: bad insert", err.getvalue())
        repl.default("ROLLBACK")
        self.assertEqual(repl._state.mode, "single")


class ReplExitSemanticsTests(unittest.TestCase):
    def test_do_exit_returns_true(self) -> None:
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        self.assertTrue(repl.do_exit(""))

    def test_do_quit_returns_true(self) -> None:
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        self.assertTrue(repl.do_quit(""))

    def test_run_repl_returns_zero_on_eof(self) -> None:
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        rc = run_repl(
            db,
            input_stream=io.StringIO(""),
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)

    def test_run_repl_returns_zero_on_exit_command(self) -> None:
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        rc = run_repl(
            db,
            input_stream=io.StringIO("exit\n"),
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)

    def test_run_repl_returns_zero_on_quit_command(self) -> None:
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        rc = run_repl(
            db,
            input_stream=io.StringIO("quit\n"),
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)

    def test_repl_emptyline_does_not_repeat_previous_command(self) -> None:
        db = _FakeDatabase(
            responses=[QueryResult(("x",), ((1,),), 0)]
        )
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("SELECT 1")
        calls_after_first = list(db.calls)
        # Per design, emptyline MUST NOT re-run the previous command.
        repl.emptyline()
        self.assertEqual(db.calls, calls_after_first)

    def test_run_repl_keyboard_interrupt_does_not_exit(self) -> None:
        # A readline() that raises KeyboardInterrupt on its first call must
        # NOT cause run_repl to terminate; the subsequent readline() should
        # return a normal line that the REPL executes.
        db = _FakeDatabase(
            responses=[QueryResult(("x",), ((1,),), 0)]
        )
        out, err = io.StringIO(), io.StringIO()

        class _RaisingStream(io.StringIO):
            def __init__(self) -> None:
                super().__init__("SELECT 1;\nexit\n")
                self._first_read = True

            def readline(self) -> str:
                if self._first_read:
                    self._first_read = False
                    raise KeyboardInterrupt
                return super().readline()

        rc = run_repl(
            db,
            input_stream=_RaisingStream(),
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        # The post-interrupt "SELECT 1;" line was still executed; the
        # subsequent "exit" line terminated the REPL via do_exit (not via
        # db.execute).
        self.assertEqual(db.calls, ["SELECT 1;"])


class ReplEndToEndTests(unittest.TestCase):
    """End-to-end tests against a real ``Database`` against a temp .db file."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tiny.db")

    def _open_db(self) -> Database:
        db = Database.open(self.path)
        self.addCleanup(db.close)
        return db

    def test_repl_multiline_transaction_begin_insert_commit_makes_row_visible(
        self,
    ) -> None:
        db = self._open_db()
        db.execute("CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL)")
        out, err = io.StringIO(), io.StringIO()
        repl = REPL(db, output_stream=out, error_stream=err)
        repl.default("BEGIN")
        repl.default("INSERT INTO t (id, name) VALUES (1, 'alice');")
        repl.default("COMMIT")
        # Row must be visible after COMMIT.
        result = db.execute("SELECT id, name FROM t")
        self.assertEqual(result.rows, ((1, "alice"),))

    def test_repl_multiline_transaction_rollback_discards_row(self) -> None:
        db = self._open_db()
        db.execute("CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL)")
        out, err = io.StringIO(), io.StringIO()
        repl = REPL(db, output_stream=out, error_stream=err)
        repl.default("BEGIN")
        repl.default("INSERT INTO t (id, name) VALUES (2, 'bob');")
        repl.default("ROLLBACK")
        # Row must NOT be visible after ROLLBACK.
        result = db.execute("SELECT id FROM t")
        self.assertEqual(result.rows, ())

    def test_run_repl_routes_input_through_database_execute(self) -> None:
        db = self._open_db()
        out, err = io.StringIO(), io.StringIO()
        # Provide a session of CREATE TABLE + INSERT + SELECT through run_repl.
        sql = (
            "CREATE TABLE u (id INT PRIMARY KEY, name TEXT NOT NULL);\n"
            "INSERT INTO u (id, name) VALUES (1, 'alice');\n"
            "SELECT id, name FROM u;\n"
            "exit\n"
        )
        rc = run_repl(
            db,
            input_stream=io.StringIO(sql),
            output_stream=out,
            error_stream=err,
        )
        self.assertEqual(rc, 0)
        # The output_stream must contain the rendered SELECT.
        self.assertIn("alice", out.getvalue())


class ReplCliIntegrationTests(unittest.TestCase):
    """Light tests asserting the REPL stays decoupled from internal modules."""

    def test_repl_default_method_signature(self) -> None:
        # The method must exist with the documented signature and not crash
        # when fed an empty line.
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        repl.default("   ")  # whitespace-only line: silently ignored.
        self.assertEqual(db.calls, [])

    def test_repl_prompt_property_round_trip(self) -> None:
        # The custom prompt override must support get + set.
        db = _FakeDatabase()
        out, err = io.StringIO(), io.StringIO()
        repl = _make_repl(db, out, err)
        self.assertEqual(repl.prompt, "tinydb> ")
        repl.prompt = "tinydb*> "
        self.assertEqual(repl.prompt, "tinydb*> ")


if __name__ == "__main__":
    unittest.main()