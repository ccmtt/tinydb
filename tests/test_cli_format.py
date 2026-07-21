"""Tests for the tinydb.cli module's pure rendering helpers.

Covers ``format_query_result``, ``format_tinydb_error``, and
``exit_code_for_error``. The helpers must not depend on parser, catalog,
storage, executor, index, transaction, or database internals; only the
public ``tinydb`` package surface plus the Python standard library.
"""

from __future__ import annotations

import argparse
import io
import unittest

from tinydb import (
    ConstraintError,
    Database,
    InputError,
    InternalError,
    QueryResult,
    StateError,
    StorageError,
    TinyDBError,
    UnsupportedOperationError,
)
from tinydb.cli import (
    exit_code_for_error,
    format_query_result,
    format_tinydb_error,
)


class FormatQueryResultTests(unittest.TestCase):
    def test_select_renders_header_separator_rows_and_summary(self) -> None:
        result = QueryResult(
            columns=("id", "name"),
            rows=((1, "alice"), (2, "bob")),
            affected_rows=0,
        )
        rendered = format_query_result(result)
        self.assertIn("id | name", rendered)
        # Separator: a line consisting solely of dashes and '+' characters,
        # one segment per column.
        separator_line = next(
            line for line in rendered.splitlines() if line and set(line) <= {"-", "+"}
        )
        self.assertEqual(separator_line.count("+"), 1)  # one joiner per column gap
        # Data rows are space-padded to column widths; assert the values are
        # present even if the exact spacing varies with column widths.
        self.assertIn("alice", rendered)
        self.assertIn("bob", rendered)
        self.assertIn("1", rendered)
        self.assertIn("2", rendered)
        self.assertIn("(2 rows affected)", rendered)

    def test_dml_renders_affected_rows_summary(self) -> None:
        rendered = format_query_result(QueryResult((), (), 3))
        self.assertIn("(3 rows affected)", rendered)
        # No data row separators or table headers in DML path.
        self.assertNotIn("|", rendered)

    def test_empty_select_renders_empty_result(self) -> None:
        rendered = format_query_result(QueryResult(("id",), (), 0))
        self.assertIn("(empty result)", rendered)
        self.assertNotIn("id |", rendered)
        self.assertNotIn("---", rendered)

    def test_renders_none_true_false_bytes(self) -> None:
        result = QueryResult(
            columns=("a", "b", "c", "d"),
            rows=((None, True, False, b"\x01\x02\x03"),),
            affected_rows=0,
        )
        rendered = format_query_result(result)
        self.assertIn("NULL", rendered)
        self.assertIn("TRUE", rendered)
        self.assertIn("FALSE", rendered)
        self.assertIn("<bytes: 3>", rendered)


class FormatTinyDBErrorTests(unittest.TestCase):
    def test_top_level_error_renders_class_and_message(self) -> None:
        self.assertEqual(
            format_tinydb_error(InputError("bad SQL")),
            "InputError: bad SQL",
        )

    def test_chained_cause_renders_one_line_suffix(self) -> None:
        outer = StateError("bad state")
        inner = StateError("missing")
        outer.__cause__ = inner
        self.assertEqual(
            format_tinydb_error(outer),
            "StateError: bad state; cause: StateError: missing",
        )

    def test_three_level_chain_renders_three_causes(self) -> None:
        # 4-deep chain: primary + 3 chained TinyDBError causes.
        d3 = ConstraintError("c4")
        d2 = StateError("c3")
        d2.__cause__ = d3
        d1 = InputError("c2")
        d1.__cause__ = d2
        outer = StateError("c1")
        outer.__cause__ = d1
        rendered = format_tinydb_error(outer)
        self.assertIn("StateError: c1", rendered)
        self.assertIn("cause: InputError: c2", rendered)
        self.assertIn("cause: StateError: c3", rendered)
        self.assertIn("cause: ConstraintError: c4", rendered)
        self.assertEqual(rendered.count("cause:"), 3)

    def test_deep_chain_is_capped_at_three_causes(self) -> None:
        # 6-deep chain: primary + 5 chained TinyDBError causes.
        deepest = ConstraintError("c6")
        current: TinyDBError = deepest
        for label in ("c5", "c4", "c3", "c2", "c1"):
            parent: TinyDBError = StateError(label)
            parent.__cause__ = current
            current = parent
        rendered = format_tinydb_error(current)
        # At most 3 cause: suffixes (primary + 3 causes).
        self.assertEqual(rendered.count("cause:"), 3)
        # c1, c2, c3 (primary + first two causes) are visible.
        self.assertIn("c1", rendered)
        self.assertIn("c2", rendered)
        self.assertIn("c3", rendered)
        # c4 is the third cause (rendered as the third "cause:" suffix).
        self.assertIn("cause: StateError: c4", rendered)
        # c5, c6 are dropped.
        self.assertNotIn("c5", rendered)
        self.assertNotIn("c6", rendered)

    def test_non_tinydb_cause_is_not_recurred(self) -> None:
        outer = StorageError("disk")
        outer.__cause__ = OSError("errno 5")
        self.assertEqual(format_tinydb_error(outer), "StorageError: disk")

    def test_original_exception_is_not_swallowed(self) -> None:
        inner = StateError("inner")
        outer = StateError("outer")
        outer.__cause__ = inner
        original_cause = outer.__cause__
        original_args = outer.args
        original_type = type(outer)
        format_tinydb_error(outer)
        self.assertIs(outer.__cause__, original_cause)
        self.assertIs(outer.__cause__, inner)
        self.assertEqual(outer.args, original_args)
        self.assertIs(type(outer), original_type)

    def test_cycle_in_cause_chain_does_not_loop(self) -> None:
        a: TinyDBError = StateError("a")
        b: TinyDBError = StateError("b")
        a.__cause__ = b
        b.__cause__ = a
        rendered = format_tinydb_error(a)
        # The cycle must not recurse forever and must contain the outer two messages.
        self.assertIn("StateError: a", rendered)
        self.assertIn("cause: StateError: b", rendered)


class ExitCodeForErrorTests(unittest.TestCase):
    def test_full_mapping_covers_all_documented_classes(self) -> None:
        self.assertEqual(exit_code_for_error(InputError("x")), 2)
        self.assertEqual(exit_code_for_error(StateError("x")), 2)
        self.assertEqual(exit_code_for_error(ConstraintError("x")), 2)
        self.assertEqual(exit_code_for_error(StorageError("x")), 3)
        self.assertEqual(exit_code_for_error(UnsupportedOperationError("x")), 4)
        self.assertEqual(exit_code_for_error(InternalError("x")), 5)
        # argparse.ArgumentError → 2
        self.assertEqual(
            exit_code_for_error(argparse.ArgumentError(None, "bad arg")),
            2,
        )
        # OSError → 3
        self.assertEqual(exit_code_for_error(OSError("disk")), 3)
        # Unknown TinyDBError subclass → 5
        class _FutureTinyDBError(TinyDBError):
            pass

        self.assertEqual(exit_code_for_error(_FutureTinyDBError("x")), 5)


class CliBoundaryTests(unittest.TestCase):
    def test_cli_module_does_not_import_internal_modules(self) -> None:
        # The helpers themselves must be reachable via tinydb.cli only; they
        # do not pull in parser / catalog / storage / executor / index /
        # transaction / database.
        import tinydb.cli as cli_module

        # Just instantiating a Database is fine; the helpers don't use it.
        # The check we care about is that the CLI does not expose internal
        # module attributes.
        self.assertFalse(hasattr(cli_module, "parser"))
        self.assertFalse(hasattr(cli_module, "Storage"))
        self.assertFalse(hasattr(cli_module, "TransactionManager"))
        self.assertFalse(hasattr(cli_module, "Catalog"))


if __name__ == "__main__":
    unittest.main()