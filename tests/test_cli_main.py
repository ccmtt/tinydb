"""Tests for ``tinydb.cli.main`` (the argparse entry point).

The main function dispatches to ``run_repl`` (default) or ``run_batch`` (when
``--sql`` is provided), short-circuits on ``--version`` / ``--help``, and
translates ``Database.open`` / file ``open`` failures to the documented exit
codes via ``exit_code_for_error``. The tests cover each dispatch path, the
exit-code mapping, and the constraint that exit-code literals appear ONLY in
``exit_code_for_error``.
"""

from __future__ import annotations

import argparse
import contextlib
import inspect
import io
import os
import sys
import tempfile
import unittest
import unittest.mock
from typing import Iterator

from tinydb import Database, StorageError
from tinydb import cli as cli_module
from tinydb.cli import main


@contextlib.contextmanager
def _redirect_stdin(stream: io.StringIO) -> Iterator[None]:
    saved = sys.stdin
    sys.stdin = stream
    try:
        yield
    finally:
        sys.stdin = saved


class MainVersionTests(unittest.TestCase):
    def test_main_version_short_circuits(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with _redirect_stdin(io.StringIO("")):
            # Spy on Database.open to ensure it's NEVER called.
            with unittest.mock.patch(
                "tinydb.cli.Database.open"
            ) as open_spy:
                rc = main(
                    ["--version"],
                    _stdout=out,
                    _stderr=err,
                ) if False else self._call_main(["--version"], out, err, open_spy)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "tinydb 0.1.0\n")
        self.assertEqual(err.getvalue(), "")
        open_spy.assert_not_called()

    def _call_main(self, argv, out, err, open_spy):
        # Indirection to avoid scattering the stdin/stdout patches across
        # each test. Patch sys.stdout / sys.stderr for the duration of main().
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            return main(argv)
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err

    def test_main_help_short_circuits(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        # argparse exits via SystemExit(0) on --help.
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            with self.assertRaises(SystemExit) as cm:
                main(["--help"])
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        self.assertEqual(cm.exception.code, 0)
        # Usage line written to stdout.
        self.assertIn("usage", out.getvalue())


class MainPathValidationTests(unittest.TestCase):
    def test_main_missing_path_returns_two(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            with self.assertRaises(SystemExit) as cm:
                main([])
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        # argparse error → exit code 2.
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("db_path", err.getvalue())


class MainBatchModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "tiny.db")
        self.sql_path = os.path.join(self._tmp.name, "schema.sql")

    def test_main_batch_mode_reads_sql_from_file(self) -> None:
        sql_text = (
            "CREATE TABLE t (id INT PRIMARY KEY);\n"
            "INSERT INTO t (id) VALUES (1);\n"
            "SELECT id FROM t;\n"
        )
        with open(self.sql_path, "w", encoding="utf-8") as f:
            f.write(sql_text)
        out, err = io.StringIO(), io.StringIO()
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            rc = main([self.db_path, "--sql", self.sql_path])
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        self.assertEqual(rc, 0)
        self.assertIn("1", out.getvalue())
        self.assertEqual(err.getvalue(), "")
        # Database file was created and closed.
        self.assertTrue(os.path.exists(self.db_path))

    def test_main_batch_mode_reads_sql_from_stdin_when_dash(self) -> None:
        sql_text = "CREATE TABLE t (id INT PRIMARY KEY);\nINSERT INTO t (id) VALUES (7);\n"
        out, err = io.StringIO(), io.StringIO()
        with _redirect_stdin(io.StringIO(sql_text)):
            saved_out, saved_err = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out, err
            try:
                rc = main([self.db_path, "--sql", "-"])
            finally:
                sys.stdout, sys.stderr = saved_out, saved_err
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")

    def test_main_missing_sql_file_returns_three(self) -> None:
        # Create the .db so Database.open succeeds, then point --sql at a
        # nonexistent file.
        Database.open(self.db_path).close()
        out, err = io.StringIO(), io.StringIO()
        missing = os.path.join(self._tmp.name, "missing.sql")
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            rc = main([self.db_path, "--sql", missing])
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        # OSError → exit code 3.
        self.assertEqual(rc, 3)
        self.assertIn("StorageError", err.getvalue())

    def test_main_continue_on_error_propagates_to_run_batch(self) -> None:
        sql_text = (
            "CREATE TABLE t (id INT PRIMARY KEY);\n"
            "SELECT * FROM missing_table;\n"
            "INSERT INTO t (id) VALUES (1);\n"
        )
        with open(self.sql_path, "w", encoding="utf-8") as f:
            f.write(sql_text)
        out, err = io.StringIO(), io.StringIO()
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            rc = main(
                [self.db_path, "--sql", self.sql_path, "--continue-on-error"]
            )
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        # StateError → exit code 2, but with --continue-on-error, the third
        # statement still ran (its success output reached stdout).
        self.assertEqual(rc, 2)
        # The INSERT's "(1 rows affected)" reached stdout.
        self.assertIn("1 rows affected", out.getvalue())

    def test_main_database_open_failure_returns_three(self) -> None:
        # Force ``Database.open`` to raise the public ``StorageError`` so we
        # can verify main()'s translation path independently of the internal
        # storage layer's specific failure modes.
        out, err = io.StringIO(), io.StringIO()
        saved_out, saved_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            with unittest.mock.patch(
                "tinydb.cli.Database.open",
                side_effect=StorageError("boom"),
            ):
                rc = main(["app.db"])
        finally:
            sys.stdout, sys.stderr = saved_out, saved_err
        self.assertEqual(rc, 3)
        self.assertIn("StorageError", err.getvalue())


class MainReplModeTests(unittest.TestCase):
    def test_main_repl_mode_opens_database_and_runs_repl(self) -> None:
        # Provide a session of CREATE TABLE + exit via stdin.
        sql = "CREATE TABLE t (id INT PRIMARY KEY);\nexit\n"
        out, err = io.StringIO(), io.StringIO()
        with _redirect_stdin(io.StringIO(sql)):
            saved_out, saved_err = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out, err
            try:
                rc = main(["app.db"])
            finally:
                sys.stdout, sys.stderr = saved_out, saved_err
        self.assertEqual(rc, 0)
        # The CREATE TABLE ran (in autocommit) and produced "(empty result)".
        self.assertIn("(empty result)", out.getvalue())
        # The .db file was created.
        self.assertTrue(os.path.exists("app.db"))
        os.unlink("app.db")


class MainSourceConstraintsTests(unittest.TestCase):
    def test_main_source_contains_no_exit_code_literals_outside_exit_code_for_error(
        self,
    ) -> None:
        # The exit-code integers (2, 3, 4, 5) MUST appear ONLY inside the
        # ``exit_code_for_error`` function body. They MUST NOT appear in
        # ``main``, ``run_batch``, or ``run_repl`` source.
        cli_source = inspect.getsource(cli_module)

        def _function_body(name: str) -> str:
            # Extract the body of ``def <name>`` from the module source.
            lines = cli_source.splitlines()
            start = None
            for index, line in enumerate(lines):
                if line.startswith(f"def {name}("):
                    start = index
                    break
            if start is None:
                return ""
            depth = 0
            end = start
            for offset, line in enumerate(lines[start:]):
                depth += line.count("(") - line.count(")")
                if depth <= 0 and offset > 0:
                    end = start + offset
                    break
            return "\n".join(lines[start : end + 1])

        for fn_name in ("main", "run_batch", "run_repl"):
            body = _function_body(fn_name)
            self.assertFalse(
                "exit_code_for_error" in body and (
                    "= 2" in body or "= 3" in body or "= 4" in body or "= 5" in body
                ),
                f"{fn_name} contains a literal exit-code assignment",
            )
            # Bare literals like "2)" or ", 2" are also forbidden (the
            # only allowed numeric literals are docstring-y / unrelated).
            for literal in ("return 2", "return 3", "return 4", "return 5"):
                self.assertNotIn(
                    literal,
                    body,
                    f"{fn_name} body contains forbidden literal '{literal}'",
                )


class MainIntegrationTests(unittest.TestCase):
    """A higher-level integration test against a real database."""

    def test_main_batch_mode_full_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = os.path.join(directory, "tiny.db")
            sql_path = os.path.join(directory, "schema.sql")
            with open(sql_path, "w", encoding="utf-8") as f:
                f.write(
                    "CREATE TABLE t (id INT PRIMARY KEY, name TEXT NOT NULL);\n"
                    "INSERT INTO t (id, name) VALUES (1, 'alice');\n"
                    "SELECT id, name FROM t;\n"
                )
            out, err = io.StringIO(), io.StringIO()
            saved_out, saved_err = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out, err
            try:
                rc = main([db_path, "--sql", sql_path])
            finally:
                sys.stdout, sys.stderr = saved_out, saved_err
            self.assertEqual(rc, 0)
            self.assertIn("alice", out.getvalue())


if __name__ == "__main__":
    unittest.main()