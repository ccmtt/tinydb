"""Tests for the transaction value objects and the boundary (WP06 Section 3).

Exercises:

* ``TransactionState`` enum has exactly the four expected values.
* ``Transaction`` is a frozen dataclass that rejects field assignment.
* ``WALFrame.encode`` / ``WALFrame.decode`` round-trip bodies up to the
  4032-byte frame body capacity and reject mismatched CRC / magic.
* ``TransactionStateError`` and ``TransactionConflictError`` are
  reachable only via ``tinydb.transaction`` and are not instances of any
  public ``TinyDBError`` subclass.
* ``tinydb.transaction`` performs no module-level import of any other
  tinydb module (parser / catalog / storage / executor / index /
  cli / database / package root).
"""

from __future__ import annotations

import dataclasses
import unittest
import zlib

from tinydb import errors as tinydb_errors
from tinydb.transaction import (
    Transaction,
    TransactionConflictError,
    TransactionState,
    TransactionStateError,
    WALFrame,
)


class TransactionStateEnumTests(unittest.TestCase):
    """Tasks 3.1, 3.6(e): exactly the four expected values, no extras."""

    def test_has_idle_active_committed_aborted(self) -> None:
        names = {member.name for member in TransactionState}
        self.assertEqual(
            names,
            {"Idle", "Active", "Committed", "Aborted"},
        )

    def test_values_count_is_four(self) -> None:
        self.assertEqual(len(list(TransactionState)), 4)


class TransactionFrozenTests(unittest.TestCase):
    """Tasks 3.2, 3.6(a): Transaction is frozen and rejects field assignment."""

    def _make(self) -> Transaction:
        return Transaction(
            tx_id=1,
            state=TransactionState.Active,
            start_lsn=0,
            write_set=(),
            read_snapshot=None,
            page_dirtied=frozenset(),
            is_explicit=True,
        )

    def test_transaction_rejects_field_assignment(self) -> None:
        tx = self._make()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            tx.tx_id = 99  # type: ignore[misc]

    def test_transaction_rejects_state_mutation(self) -> None:
        tx = self._make()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            tx.state = TransactionState.Committed  # type: ignore[misc]

    def test_transaction_field_types(self) -> None:
        tx = self._make()
        self.assertEqual(tx.tx_id, 1)
        self.assertEqual(tx.state, TransactionState.Active)
        self.assertEqual(tx.start_lsn, 0)
        self.assertEqual(tx.write_set, ())
        self.assertIsNone(tx.read_snapshot)
        self.assertEqual(tx.page_dirtied, frozenset())
        self.assertTrue(tx.is_explicit)


class WALFrameRoundTripTests(unittest.TestCase):
    """Tasks 3.3, 3.6(b): WALFrame.encode/decode round-trip."""

    def test_round_trip_empty_body(self) -> None:
        encoded = WALFrame.encode(b"", lsn=0, tx_id=0, prev_lsn=0)
        frame = WALFrame.decode(encoded)
        self.assertEqual(frame.body, b"")
        self.assertEqual(frame.lsn, 0)
        self.assertEqual(frame.tx_id, 0)
        self.assertEqual(frame.body_length, 0)

    def test_round_trip_small_body(self) -> None:
        body = b"hello world"
        encoded = WALFrame.encode(body, lsn=42, tx_id=7, prev_lsn=41)
        frame = WALFrame.decode(encoded)
        self.assertEqual(frame.body, body)
        self.assertEqual(frame.lsn, 42)
        self.assertEqual(frame.tx_id, 7)
        self.assertEqual(frame.prev_lsn, 41)
        self.assertEqual(frame.body_length, len(body))

    def test_round_trip_max_body(self) -> None:
        body = b"\xab" * 4032
        encoded = WALFrame.encode(body, lsn=1, tx_id=1, prev_lsn=0)
        frame = WALFrame.decode(encoded)
        self.assertEqual(frame.body, body)
        self.assertEqual(frame.body_length, 4032)

    def test_encoded_frame_is_4096_bytes(self) -> None:
        encoded = WALFrame.encode(b"x", lsn=0, tx_id=0, prev_lsn=0)
        self.assertEqual(len(encoded), 4096)


class WALFrameErrorTests(unittest.TestCase):
    """Tasks 3.3, 3.6(c)(d): CRC / magic errors raise WALCorruptError."""

    def _import_corrupt_error(self):
        from tinydb.storage import WALCorruptError

        return WALCorruptError

    def test_decode_with_bad_crc_raises_wal_corrupt_error(self) -> None:
        body = b"corrupt-this"
        encoded = bytearray(
            WALFrame.encode(body, lsn=0, tx_id=0, prev_lsn=0)
        )
        # Flip a body byte (offset 64..64+len(body)) so the CRC no longer
        # matches the stored value. Byte 100 would land in the trailing
        # zero padding and therefore not affect the CRC.
        encoded[64] ^= 0xFF
        WALCorruptError = self._import_corrupt_error()
        with self.assertRaises(WALCorruptError):
            WALFrame.decode(bytes(encoded))

    def test_decode_with_bad_magic_raises_wal_corrupt_error(self) -> None:
        body = b"some-bytes"
        encoded = bytearray(
            WALFrame.encode(body, lsn=0, tx_id=0, prev_lsn=0)
        )
        # Corrupt the magic field (first 16 bytes).
        encoded[0] = 0x00
        WALCorruptError = self._import_corrupt_error()
        with self.assertRaises(WALCorruptError):
            WALFrame.decode(bytes(encoded))

    def test_decode_with_truncated_input_raises_wal_corrupt_error(self) -> None:
        encoded = WALFrame.encode(b"x", lsn=0, tx_id=0, prev_lsn=0)
        WALCorruptError = self._import_corrupt_error()
        with self.assertRaises(WALCorruptError):
            WALFrame.decode(encoded[:60])

    def test_crc_value_matches_zlib_crc32_of_body(self) -> None:
        body = b"checksum-me"
        encoded = WALFrame.encode(body, lsn=5, tx_id=1, prev_lsn=4)
        frame = WALFrame.decode(encoded)
        expected = zlib.crc32(body) & 0xFFFFFFFF
        self.assertEqual(frame.body_crc32, expected)


class TransactionExceptionsTests(unittest.TestCase):
    """Task 3.6(f): internal exceptions are isolated from the public API."""

    def test_state_error_is_an_exception_subclass(self) -> None:
        self.assertTrue(issubclass(TransactionStateError, Exception))

    def test_conflict_error_is_an_exception_subclass(self) -> None:
        self.assertTrue(issubclass(TransactionConflictError, Exception))

    def test_internal_exceptions_do_not_inherit_tinydb_error(self) -> None:
        self.assertFalse(
            issubclass(TransactionStateError, tinydb_errors.TinyDBError)
        )
        self.assertFalse(
            issubclass(TransactionConflictError, tinydb_errors.TinyDBError)
        )

    def test_internal_exceptions_are_not_public_root_exports(self) -> None:
        import tinydb

        for name in (
            "TransactionStateError",
            "TransactionConflictError",
            "TransactionState",
            "Transaction",
            "WALFrame",
        ):
            self.assertNotIn(name, getattr(tinydb, "__all__", ()))
            self.assertFalse(hasattr(tinydb, name))


class TransactionModuleImportBoundaryTests(unittest.TestCase):
    """Task 3.5: ``tinydb.transaction`` does not import any other tinydb module."""

    def test_no_other_tinydb_imports_at_module_level(self) -> None:
        import ast
        import pathlib

        source_path = pathlib.Path(
            __file__
        ).resolve().parents[1] / "tinydb" / "transaction.py"
        tree = ast.parse(source_path.read_text())
        forbidden = {
            "tinydb",
            "tinydb.parser",
            "tinydb.catalog",
            "tinydb.storage",
            "tinydb.executor",
            "tinydb.index",
            "tinydb.cli",
            "tinydb.database",
            "tinydb.errors",
            "tinydb.result",
        }
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    full = alias.name
                    if root == "tinydb" or full in forbidden:
                        self.fail(
                            f"tinydb.transaction must not import {full!r}"
                        )
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                root = module.split(".")[0]
                if root == "tinydb" or module in forbidden:
                    self.fail(
                        f"tinydb.transaction must not import from {module!r}"
                    )

    def test_module_all_is_empty(self) -> None:
        import tinydb.transaction as txn

        self.assertEqual(getattr(txn, "__all__", []), [])


if __name__ == "__main__":
    unittest.main()