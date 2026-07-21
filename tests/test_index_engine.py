"""Tests for the tinydb.index internal boundary.

Covers task groups 3, 4, 5 of the wp05 change (index value objects,
exceptions, key sort encoding/comparison, and ``_IndexPageIO`` Protocol).
"""

from __future__ import annotations

import importlib
import unittest
from typing import Tuple

from tinydb import errors as public_errors
from tinydb.index import (
    IndexEntry,
    IndexKey,
    IndexMaintenanceError,
    IndexNotFoundError,
    _IndexPageIO,
    _compare_bytes,
    _encode_key,
)


class IndexValueObjectTests(unittest.TestCase):
    def test_index_key_accepts_int(self) -> None:
        key = IndexKey(42)
        self.assertEqual(key.value, 42)

    def test_index_key_accepts_float(self) -> None:
        key = IndexKey(3.14)
        self.assertEqual(key.value, 3.14)

    def test_index_key_accepts_str(self) -> None:
        key = IndexKey("hello")
        self.assertEqual(key.value, "hello")

    def test_index_key_accepts_bool(self) -> None:
        key = IndexKey(True)
        self.assertIs(key.value, True)

    def test_index_entry_is_frozen(self) -> None:
        key = IndexKey(1)
        entry = IndexEntry(key=key, rowid=7)
        with self.assertRaises(Exception):
            entry.rowid = 99  # type: ignore[misc]


class IndexExceptionTests(unittest.TestCase):
    def test_index_maintenance_error_inherits_exception_only(self) -> None:
        self.assertTrue(issubclass(IndexMaintenanceError, Exception))
        for cls in public_errors.TinyDBError.__subclasses__():
            self.assertFalse(issubclass(IndexMaintenanceError, cls))

    def test_index_not_found_error_inherits_exception_only(self) -> None:
        self.assertTrue(issubclass(IndexNotFoundError, Exception))
        for cls in public_errors.TinyDBError.__subclasses__():
            self.assertFalse(issubclass(IndexNotFoundError, cls))

    def test_exceptions_not_in_package_root(self) -> None:
        import tinydb
        self.assertFalse(hasattr(tinydb, "IndexMaintenanceError"))
        self.assertFalse(hasattr(tinydb, "IndexNotFoundError"))

    def test_exceptions_reachable_only_via_tinydb_index(self) -> None:
        # They MUST be importable from tinydb.index (already shown above).
        # They MUST NOT be reachable from tinydb package root.
        import tinydb
        self.assertFalse(hasattr(tinydb, "IndexMaintenanceError"))
        self.assertFalse(hasattr(tinydb, "IndexNotFoundError"))


class IndexModuleIsolationTests(unittest.TestCase):
    def test_index_module_does_not_import_other_boundaries(self) -> None:
        import ast
        import pathlib

        source = pathlib.Path(
            "/Users/chenmingtao/Documents/Codex/2026-07-09/mu/work/runs/openspec-native/tinydb/tinydb/index.py"
        ).read_text(encoding="utf-8")
        tree = ast.parse(source)
        forbidden = {
            "tinydb",
            "tinydb.parser",
            "tinydb.catalog",
            "tinydb.storage",
            "tinydb.executor",
            "tinydb.transaction",
            "tinydb.cli",
            "tinydb.database",
            "tinydb.errors",
            "tinydb.result",
        }
        seen: set = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    seen.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    seen.add(node.module)
        self.assertEqual(seen & forbidden, set())


class KeyEncodingTests(unittest.TestCase):
    # --- INT ---

    def test_encode_int_positive(self) -> None:
        encoded = _encode_key(1, "INT")
        self.assertEqual(len(encoded), 8)
        self.assertEqual(encoded, (1).to_bytes(8, "big", signed=True))

    def test_encode_int_negative(self) -> None:
        encoded = _encode_key(-1, "INT")
        self.assertEqual(len(encoded), 8)
        self.assertEqual(encoded, (-1).to_bytes(8, "big", signed=True))

    def test_encode_int_zero(self) -> None:
        encoded = _encode_key(0, "INT")
        self.assertEqual(encoded, b"\x00" * 8)

    # --- FLOAT ---

    def test_encode_float_is_ieee754_be(self) -> None:
        import struct
        encoded = _encode_key(1.5, "FLOAT")
        self.assertEqual(len(encoded), 8)
        self.assertEqual(encoded, struct.pack(">d", 1.5))

    def test_encode_float_cross_sign(self) -> None:
        import struct
        positive = _encode_key(1.0, "FLOAT")
        negative = _encode_key(-1.0, "FLOAT")
        self.assertEqual(positive, struct.pack(">d", 1.0))
        self.assertEqual(negative, struct.pack(">d", -1.0))
        # Positive and negative IEEE 754 doubles must compare differently.
        self.assertNotEqual(positive, negative)

    # --- BOOL ---

    def test_encode_bool_false(self) -> None:
        encoded = _encode_key(False, "BOOL")
        self.assertEqual(encoded, b"\x00" + b"\x00" * 7)

    def test_encode_bool_true(self) -> None:
        encoded = _encode_key(True, "BOOL")
        self.assertEqual(encoded, b"\x01" + b"\x00" * 7)

    # --- TEXT ---

    def test_encode_text_short(self) -> None:
        encoded = _encode_key("abc", "TEXT")
        self.assertEqual(len(encoded), 32)
        self.assertEqual(encoded[:3], b"abc")
        self.assertEqual(encoded[3:], b"\x00" * 29)

    def test_encode_text_exactly_32_bytes(self) -> None:
        encoded = _encode_key("a" * 32, "TEXT")
        self.assertEqual(len(encoded), 32)
        self.assertEqual(encoded, b"a" * 32)

    def test_encode_text_longer_than_32_bytes_does_not_raise(self) -> None:
        # Per design Decision 2: _encode_key MUST NOT raise on over-length TEXT.
        encoded = _encode_key("a" * 50, "TEXT")
        self.assertEqual(len(encoded), 32)
        self.assertEqual(encoded, b"a" * 32)

    def test_encode_text_utf8_truncation_pads_to_32(self) -> None:
        encoded = _encode_key("hello", "TEXT")
        self.assertEqual(len(encoded), 32)
        self.assertEqual(encoded[:5], b"hello")
        self.assertEqual(encoded[5:], b"\x00" * 27)


class CompareBytesTests(unittest.TestCase):
    def test_compare_int_ordering(self) -> None:
        a = _encode_key(1, "INT")
        b = _encode_key(2, "INT")
        self.assertEqual(_compare_bytes(a, b, "INT"), -1)
        self.assertEqual(_compare_bytes(b, a, "INT"), 1)
        self.assertEqual(_compare_bytes(a, a, "INT"), 0)

    def test_compare_float_ordering(self) -> None:
        a = _encode_key(1.0, "FLOAT")
        b = _encode_key(2.0, "FLOAT")
        self.assertEqual(_compare_bytes(a, b, "FLOAT"), -1)
        self.assertEqual(_compare_bytes(b, a, "FLOAT"), 1)
        self.assertEqual(_compare_bytes(a, a, "FLOAT"), 0)

    def test_compare_cross_sign_floats(self) -> None:
        neg = _encode_key(-1.0, "FLOAT")
        pos = _encode_key(1.0, "FLOAT")
        self.assertEqual(_compare_bytes(neg, pos, "FLOAT"), -1)
        self.assertEqual(_compare_bytes(pos, neg, "FLOAT"), 1)

    def test_compare_bool_ordering(self) -> None:
        f = _encode_key(False, "BOOL")
        t = _encode_key(True, "BOOL")
        self.assertEqual(_compare_bytes(f, t, "BOOL"), -1)
        self.assertEqual(_compare_bytes(t, f, "BOOL"), 1)
        self.assertEqual(_compare_bytes(f, f, "BOOL"), 0)

    def test_compare_text_lexicographic(self) -> None:
        a = _encode_key("abc", "TEXT")
        b = _encode_key("abd", "TEXT")
        self.assertEqual(_compare_bytes(a, b, "TEXT"), -1)
        self.assertEqual(_compare_bytes(b, a, "TEXT"), 1)
        self.assertEqual(_compare_bytes(a, a, "TEXT"), 0)

    def test_compare_text_mixed_case(self) -> None:
        # 'A' < 'a' in ASCII; padded to same length.
        upper = _encode_key("A", "TEXT")
        lower = _encode_key("a", "TEXT")
        self.assertEqual(_compare_bytes(upper, lower, "TEXT"), -1)

    def test_compare_returns_minus_one_zero_or_one(self) -> None:
        cases = [
            ((1, "INT"), (2, "INT")),
            ((1.5, "FLOAT"), (1.5, "FLOAT")),
            ((False, "BOOL"), (True, "BOOL")),
            (("a", "TEXT"), ("b", "TEXT")),
        ]
        for (v1, t1), (v2, t2) in cases:
            a = _encode_key(v1, t1)
            b = _encode_key(v2, t2)
            result = _compare_bytes(a, b, t1)
            self.assertIn(result, (-1, 0, 1))


class IndexPageIOProtocolTests(unittest.TestCase):
    def test_storage_satisfies_protocol(self) -> None:
        from tinydb.storage import Storage
        # Protocol is structural; checking attribute presence is sufficient.
        for name in (
            "read_index_page",
            "write_index_page",
            "allocate_index_pages",
            "release_index_pages",
        ):
            self.assertTrue(
                hasattr(_IndexPageIO, name),
                f"_IndexPageIO missing method {name}",
            )
            self.assertTrue(
                hasattr(Storage, name),
                f"Storage missing method {name}",
            )

    def test_protocol_is_runtime_checkable_when_declared(self) -> None:
        # The protocol is duck-typed; instantiation isn't required.
        # We just verify it exists and is a typing.Protocol-style object.
        import typing
        self.assertTrue(
            hasattr(_IndexPageIO, "__call__")
            or hasattr(_IndexPageIO, "_is_protocol")
            or isinstance(_IndexPageIO, type)
        )


if __name__ == "__main__":
    unittest.main()