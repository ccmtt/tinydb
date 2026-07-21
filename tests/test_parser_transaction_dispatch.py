"""Tests for the parser BEGIN / COMMIT / ROLLBACK dispatch (WP06 Section 9).

Covers positive parses (with and without trailing semicolon), rejection
of ``BEGIN TRANSACTION`` / ``COMMIT WORK`` / ``ROLLBACK WORK`` /
``START TRANSACTION`` aliases, rejection of any trailing token after the
keyword, and confirmation that the new AST nodes are reachable only via
``tinydb.parser`` and are NOT exported from the ``tinydb`` package root.
"""

from __future__ import annotations

import unittest

import tinydb
from tinydb.parser import (
    BeginStatement,
    CommitStatement,
    RollbackStatement,
    SQLDiagnostic,
    parse,
)


class ParserTransactionPositiveTests(unittest.TestCase):
    """Task 9.4(a): positive parses for BEGIN / COMMIT / ROLLBACK."""

    def test_parse_begin(self) -> None:
        result = parse("BEGIN")
        self.assertIsInstance(result, BeginStatement)

    def test_parse_begin_with_semicolon(self) -> None:
        result = parse("BEGIN;")
        self.assertIsInstance(result, BeginStatement)

    def test_parse_commit(self) -> None:
        result = parse("COMMIT")
        self.assertIsInstance(result, CommitStatement)

    def test_parse_commit_with_semicolon(self) -> None:
        result = parse("COMMIT;")
        self.assertIsInstance(result, CommitStatement)

    def test_parse_rollback(self) -> None:
        result = parse("ROLLBACK")
        self.assertIsInstance(result, RollbackStatement)

    def test_parse_rollback_with_semicolon(self) -> None:
        result = parse("ROLLBACK;")
        self.assertIsInstance(result, RollbackStatement)


class ParserTransactionAliasRejectionTests(unittest.TestCase):
    """Task 9.4(b): rejection of BEGIN TRANSACTION / COMMIT WORK / etc."""

    def test_begin_transaction_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("BEGIN TRANSACTION")

    def test_commit_work_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("COMMIT WORK")

    def test_rollback_work_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("ROLLBACK WORK")

    def test_start_transaction_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("START TRANSACTION")


class ParserTransactionTrailingTokenTests(unittest.TestCase):
    """Task 9.4(c): rejection of any trailing token after the keyword."""

    def test_begin_with_extra_token_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("BEGIN foo")

    def test_commit_with_extra_token_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("COMMIT foo")

    def test_rollback_with_extra_token_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("ROLLBACK foo")

    def test_begin_with_two_extra_tokens_rejected(self) -> None:
        with self.assertRaises(SQLDiagnostic):
            parse("BEGIN FOO BAR")


class ParserTransactionSurfaceTests(unittest.TestCase):
    """Task 9.4(d): AST nodes are NOT exported from the tinydb package root."""

    def test_begin_statement_not_in_package_root(self) -> None:
        self.assertFalse(hasattr(tinydb, "BeginStatement"))
        self.assertFalse(hasattr(tinydb, "CommitStatement"))
        self.assertFalse(hasattr(tinydb, "RollbackStatement"))

    def test_ast_nodes_reachable_only_via_parser(self) -> None:
        import tinydb.parser as parser_module

        self.assertIs(parser_module.BeginStatement, BeginStatement)
        self.assertIs(parser_module.CommitStatement, CommitStatement)
        self.assertIs(parser_module.RollbackStatement, RollbackStatement)


if __name__ == "__main__":
    unittest.main()