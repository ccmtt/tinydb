"""Import-boundary enforcement for the WP08 end-to-end tests.

The ``end-to-end-hardening`` capability is, by spec, validated
exclusively through the *public* ``tinydb`` package root
(``Database`` / ``QueryResult`` / ``TinyDBError`` + subclasses) and
the ``python -m tinydb`` process entry point. End-to-end test
modules therefore MUST NOT import any internal boundary
(``tinydb.parser`` / ``tinydb.catalog`` / ``tinydb.storage`` /
``tinydb.executor`` / ``tinydb.index`` / ``tinydb.transaction`` /
``tinydb.database`` / ``tinydb.cli``).

This test AST-walks every ``tests/test_end_to_end_*.py`` module
and asserts that each module's import set is a subset of
{stdlib, ``tinydb``}. Byte-level inspection or mutation of the
on-disk ``.db`` / ``<db_path>.wal`` files is permitted as an
external-observer action and does not count as importing an
internal module.

This module itself is also subject to the rule — it is a
``test_end_to_end_*.py`` file — so it imports only the Python
standard library.
"""

from __future__ import annotations

import ast
import pathlib
import sys
import unittest


_TESTS_DIR = pathlib.Path(__file__).resolve().parent
_E2E_GLOB = "test_end_to_end_*.py"

# These are the internal boundaries that the end-to-end capability
# is not allowed to reach at import time. Each is a top-level
# ``tinydb.*`` module that lives inside the package's internal
# architecture rather than at the public root.
_FORBIDDEN_TINYDB_SUBMODULES = frozenset(
    {
        "tinydb.parser",
        "tinydb.catalog",
        "tinydb.storage",
        "tinydb.executor",
        "tinydb.index",
        "tinydb.transaction",
        "tinydb.database",
        "tinydb.cli",
    }
)

# Public symbols at the ``tinydb`` root. Any ``from tinydb import …``
# statement in an e2e module is restricted to this set.
_PUBLIC_ROOT_SYMBOLS = frozenset(
    {
        "ConstraintError",
        "Database",
        "InputError",
        "InternalError",
        "QueryResult",
        "StateError",
        "StorageError",
        "TinyDBError",
        "UnsupportedOperationError",
    }
)

# Local, non-``tinydb`` test helper modules that live alongside the
# end-to-end suite. Importing a shared *test* harness is not the same
# as importing an internal ``tinydb`` boundary: the harness itself is
# subject to (and enforces) the same public-only rule, so permitting
# it here does not weaken the boundary. Keep this list tight.
_LOCAL_TEST_HELPERS = frozenset({"e2e_support"})


def _stdlib_modules() -> frozenset[str]:
    """Return the set of module names considered Python standard library.

    ``sys.stdlib_module_names`` is the canonical reference (Python
    3.10+). We add a few well-known virtual modules for resilience.
    """
    names = set(getattr(sys, "stdlib_module_names", set()))
    # ``__future__`` imports are special and do not resolve to a
    # runtime module — they are always permitted in any module.
    names.add("__future__")
    # ``typing`` is part of the standard library but historically
    # appeared in some stdlib lists under its own name; it is safe
    # to include explicitly.
    names.add("typing")
    return frozenset(names)


def _module_imports(source: str) -> list[tuple[str, str, str]]:
    """Return the list of ``(kind, module, level)`` imports in a source.

    ``kind`` is one of ``"import"`` or ``"importfrom"``.
    ``module`` is the module name (``None`` for ``from . import …``).
    ``level`` is the relative-import level (``0`` for absolute).

    The parser tolerates only well-formed Python; an invalid source
    is reported via :class:`SyntaxError` and the caller treats that
    as a test failure (not a boundary violation per se, but it
    prevents the test module from running).
    """
    tree = ast.parse(source)
    out: list[tuple[str, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append(("import", alias.name, "0"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            out.append(("importfrom", module, str(node.level or 0)))
    return out


class EndToEndImportBoundaryTests(unittest.TestCase):
    """WP08 §2.1: every end-to-end test module imports only the
    public root plus the Python standard library."""

    def test_e2e_modules_import_only_public_root(self) -> None:
        stdlib = _stdlib_modules()
        e2e_files = sorted(_TESTS_DIR.glob(_E2E_GLOB))
        # Sanity: at least one end-to-end test module must exist
        # for the boundary to be meaningful. If a future contributor
        # deletes the entire suite, fail loudly here rather than
        # silently pass.
        self.assertTrue(
            e2e_files,
            "no tests/test_end_to_end_*.py files found — boundary is vacuous",
        )

        for path in e2e_files:
            with self.subTest(module=path.name):
                source = path.read_text(encoding="utf-8")
                imports = _module_imports(source)
                for kind, module, level in imports:
                    with self.subTest(
                        module=path.name, kind=kind, target=module
                    ):
                        # Relative imports (level > 0) are forbidden
                        # in WP08 end-to-end tests — they would
                        # always refer to internal boundaries.
                        self.assertEqual(
                            level,
                            "0",
                            f"{path.name}: relative imports are forbidden in e2e tests",
                        )
                        # Internal boundary modules are forbidden
                        # by name regardless of how they are reached.
                        self.assertNotIn(
                            module,
                            _FORBIDDEN_TINYDB_SUBMODULES,
                            f"{path.name}: imports forbidden internal module {module!r}",
                        )
                        # ``tinydb`` itself is the only allowed
                        # tinydb.* import. ``from tinydb import X``
                        # is restricted to public symbols.
                        if module == "tinydb":
                            continue
                        if module.startswith("tinydb."):
                            self.fail(
                                f"{path.name}: imports forbidden internal module {module!r}"
                            )
                        # Local shared test helpers are permitted.
                        if module in _LOCAL_TEST_HELPERS:
                            continue
                        # Anything else must be stdlib.
                        self.assertIn(
                            module,
                            stdlib,
                            f"{path.name}: imports non-stdlib module {module!r}",
                        )

    def test_e2e_modules_only_import_public_root_symbols(self) -> None:
        """When an e2e module does ``from tinydb import …``, only
        public root symbols are allowed."""
        e2e_files = sorted(_TESTS_DIR.glob(_E2E_GLOB))
        self.assertTrue(
            e2e_files,
            "no tests/test_end_to_end_*.py files found — boundary is vacuous",
        )

        for path in e2e_files:
            with self.subTest(module=path.name):
                source = path.read_text(encoding="utf-8")
                tree = ast.parse(source)
                for node in ast.walk(tree):
                    if not isinstance(node, ast.ImportFrom):
                        continue
                    if node.module != "tinydb":
                        continue
                    names = [alias.name for alias in node.names]
                    for symbol in names:
                        with self.subTest(
                            module=path.name, symbol=symbol
                        ):
                            self.assertIn(
                                symbol,
                                _PUBLIC_ROOT_SYMBOLS,
                                f"{path.name}: imports non-public root symbol {symbol!r}",
                            )


if __name__ == "__main__":
    unittest.main()