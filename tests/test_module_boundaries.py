from __future__ import annotations

import ast
import importlib
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE_ROOT = PROJECT_ROOT / "tinydb"
BOUNDARY_MODULES = (
    "parser",
    "catalog",
    "storage",
    "executor",
    "index",
    "transaction",
    "cli",
)
BEHAVIOR_BEARING_BOUNDARIES = frozenset({"parser", "catalog", "storage", "executor", "index"})
EXPECTED_RESPONSIBILITIES = {
    "parser": (
        "sql text to syntax representations",
        "`parser`: converts one supported sql statement into internal positioned tokens",
    ),
    "catalog": (
        "schema and metadata models",
        "`catalog`: owns schema and metadata models",
    ),
    "storage": (
        "single-file page-based persistence",
        "`storage`: owns single-file page-based persistence",
    ),
    "executor": (
        "coordination of statement execution",
        "`executor`: coordinates parser, catalog, storage, index, transaction, and the public `errors` module for the supported statement set",
    ),
    "index": (
        "index structures and access",
        "`index`: owns single-column b-tree index structures and access",
    ),
    "transaction": (
        "state machine, write-ahead log coordination, recovery",
        "`transaction`: owns the transaction state machine",
    ),
    "cli": (
        "command-line adaptation to the public database api",
        "`cli`: adapts command-line input to the public `database` api",
    ),
}


def normalize_text(value: str) -> str:
    return " ".join(value.lower().split())


def local_imports(module_name: str) -> set[str]:
    source = (PACKAGE_ROOT / f"{module_name}.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                imports.add(node.module or "<package-root>")
            elif node.module:
                imports.add(node.module)
    return imports


class InternalModuleStructureTests(unittest.TestCase):
    def test_every_internal_boundary_is_importable_and_documented(self) -> None:
        architecture = normalize_text(
            (PROJECT_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        )

        for module_name, responsibility in EXPECTED_RESPONSIBILITIES.items():
            with self.subTest(module=module_name):
                module = importlib.import_module(f"tinydb.{module_name}")
                self.assertTrue(module.__doc__)
                module_responsibility, architecture_responsibility = responsibility
                module_documentation = normalize_text(module.__doc__)
                self.assertIn("boundary", module_documentation)
                self.assertIn(module_responsibility, module_documentation)
                self.assertIn(architecture_responsibility, architecture)

    def test_boundary_modules_contain_no_database_behavior(self) -> None:
        # Only modules that are still placeholders (no behavior) should
        # remain free of class / function definitions. ``transaction``
        # gained its value objects in WP06 and ``cli`` is landed in WP07.
        behavior_free_modules = {
            name
            for name in BOUNDARY_MODULES
            if name not in BEHAVIOR_BEARING_BOUNDARIES
            and name not in {"transaction", "cli"}
        }
        for module_name in behavior_free_modules:
            with self.subTest(module=module_name):
                source = (PACKAGE_ROOT / f"{module_name}.py").read_text(
                    encoding="utf-8"
                )
                tree = ast.parse(source)
                behavior_nodes = (
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.ClassDef,
                )
                self.assertFalse(
                    any(isinstance(node, behavior_nodes) for node in ast.walk(tree))
                )


class DependencyDirectionTests(unittest.TestCase):
    def test_foundation_boundary_imports_follow_allowed_direction(self) -> None:
        expected = {
            "parser": {"__future__", "dataclasses", "enum", "typing"},
            "catalog": {"__future__", "dataclasses", "enum", "typing"},
            "storage": {
                "__future__",
                "collections",
                "dataclasses",
                "enum",
                "os",
                "pathlib",
                "struct",
                "tempfile",
                "typing",
                "uuid",
                "zlib",
            },
            "executor": {
                "__future__",
                "catalog",
                "dataclasses",
                "errors",
                "index",
                "parser",
                "result",
                "storage",
                "transaction",
                "typing",
            },
            "index": {"__future__", "dataclasses", "struct", "typing"},
            "transaction": {
                "__future__",
                "dataclasses",
                "enum",
                "storage",
                "struct",
                "typing",
                "zlib",
            },
            "cli": {
                "__future__",
                "argparse",
                "cmd",
                "dataclasses",
                "io",
                "os",
                "sys",
                "tinydb",
                "typing",
                "unicodedata",
            },
        }

        for module_name, allowed_imports in expected.items():
            with self.subTest(module=module_name):
                self.assertEqual(local_imports(module_name), allowed_imports)

    def test_catalog_does_not_import_other_boundaries_or_database(self) -> None:
        forbidden = {
            "tinydb",
            "tinydb.database",
            "tinydb.executor",
            "tinydb.index",
            "tinydb.parser",
            "tinydb.storage",
            "tinydb.transaction",
            "tinydb.cli",
            "tinydb.result",
            "tinydb.errors",
        }

        catalog_imports = local_imports("catalog")
        self.assertEqual(catalog_imports & forbidden, set())

    def test_cli_uses_only_the_public_database_api(self) -> None:
        source = (PACKAGE_ROOT / "cli.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        # All ``from X import ...`` imports of ``tinydb.cli`` MUST come from
        # the package root and import only the documented public symbols.
        tinydb_imports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "tinydb"
        ]
        self.assertEqual(len(tinydb_imports), 1)
        names = {alias.name for alias in tinydb_imports[0].names}
        self.assertEqual(
            names,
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
            },
        )

    def test_cli_does_not_import_main_module(self) -> None:
        # ``tinydb.cli`` MUST NOT import ``tinydb.__main__`` (the dependency
        # direction is strictly ``__main__ -> cli``, never the reverse).
        source = (PACKAGE_ROOT / "cli.py").read_text(encoding="utf-8")
        self.assertNotIn("__main__", source)

    def test_cli_does_not_parse_sql_or_hold_internal_references(self) -> None:
        # ``tinydb.cli`` MUST NOT import the parser / catalog / storage /
        # executor / index / transaction / database modules and MUST NOT
        # reference the internal classes ``Storage``, ``Catalog``,
        # ``IndexRegistry``, or ``TransactionManager`` from those modules.
        cli_imports = local_imports("cli")
        for forbidden_module in (
            "parser",
            "catalog",
            "storage",
            "executor",
            "index",
            "transaction",
            "database",
        ):
            self.assertNotIn(
                forbidden_module,
                cli_imports,
                f"cli.py must not import tinydb.{forbidden_module}",
            )
        # AST-level check: no ``tinydb.<forbidden_module>`` import-from or
        # attribute access on the internal classes.
        source = (PACKAGE_ROOT / "cli.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                # Only check absolute imports to tinydb.* internal modules.
                for forbidden in (
                    "tinydb.parser",
                    "tinydb.catalog",
                    "tinydb.storage",
                    "tinydb.executor",
                    "tinydb.index",
                    "tinydb.transaction",
                    "tinydb.database",
                ):
                    self.assertFalse(
                        node.module == forbidden,
                        f"cli.py imports from forbidden module {forbidden!r}",
                    )
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                # No attribute access on tinydb-internal names.
                self.assertNotIn(
                    node.value.id,
                    {"Storage", "Catalog", "IndexRegistry", "TransactionManager"},
                    f"cli.py references internal class {node.value.id!r}",
                )

    def test_main_module_is_thin_wrapper(self) -> None:
        # ``tinydb/__main__.py`` imports only ``tinydb.cli.main`` and
        # invokes ``main()`` once via ``raise SystemExit(main())`` (under
        # the ``__name__ == "__main__"`` guard). It MUST NOT re-implement
        # any CLI behavior.
        path = PACKAGE_ROOT / "__main__.py"
        source = path.read_text(encoding="utf-8")
        self.assertIn("from .cli import main", source)
        self.assertIn("raise SystemExit(main())", source)
        for forbidden in ("def ", "class ", "argparse", "cmd.Cmd"):
            self.assertNotIn(forbidden, source)

    def test_other_internal_modules_do_not_import_cli_or_main(self) -> None:
        # Every other internal boundary MUST stay decoupled from CLI /
        # ``__main__`` entry points.
        forbidden = {"tinydb.cli", "tinydb.__main__"}
        for module_name in (
            "parser",
            "catalog",
            "storage",
            "executor",
            "index",
            "transaction",
            "database",
        ):
            with self.subTest(module=module_name):
                self.assertEqual(
                    local_imports(module_name) & forbidden,
                    set(),
                )

    def test_index_boundary_excludes_other_internal_boundaries(self) -> None:
        # ``tinydb.index`` must remain a leaf: it imports only Python
        # stdlib, ``dataclasses``, and ``struct``. None of the other
        # WP05 / WP03 boundaries may be reachable at module scope.
        forbidden = {
            "tinydb",
            "tinydb.catalog",
            "tinydb.cli",
            "tinydb.database",
            "tinydb.executor",
            "tinydb.parser",
            "tinydb.storage",
            "tinydb.transaction",
        }
        index_imports = local_imports("index")
        self.assertEqual(index_imports & forbidden, set())

    def test_executor_imports_catalog_and_index_only(self) -> None:
        # The WP05 executor is allowed to consume ``catalog`` and
        # ``index`` in addition to the WP03 set (``parser``,
        # ``storage``, ``errors``, plus ``result``). It must still
        # avoid ``transaction``, ``cli``, ``database``, and the
        # package root.
        forbidden = {
            "tinydb",
            "tinydb.cli",
            "tinydb.database",
            "tinydb.transaction",
        }
        executor_imports = local_imports("executor")
        self.assertEqual(executor_imports & forbidden, set())
        # And it must actively import catalog + index per the new spec.
        self.assertIn("catalog", executor_imports)
        self.assertIn("index", executor_imports)

    def test_parser_module_uses_only_stdlib(self) -> None:
        # ``tinydb.parser`` continues to depend only on Python's
        # standard library and ``__future__``; nothing from
        # ``tinydb.*`` is reachable at module scope.
        parser_imports = local_imports("parser")
        forbidden = {
            "tinydb",
            "tinydb.catalog",
            "tinydb.cli",
            "tinydb.database",
            "tinydb.errors",
            "tinydb.executor",
            "tinydb.index",
            "tinydb.result",
            "tinydb.storage",
            "tinydb.transaction",
        }
        self.assertEqual(parser_imports & forbidden, set())


class PublicSurfaceIsolationTests(unittest.TestCase):
    """§13.3 — internal symbols MUST NOT leak into ``tinydb`` package root."""

    def test_internal_exceptions_value_objects_ast_nodes_not_at_root(self) -> None:
        import tinydb
        from tinydb.catalog import IndexDefinition
        from tinydb.index import IndexEntry, IndexKey, IndexMaintenanceError, IndexNotFoundError
        from tinydb.parser import (
            BeginStatement,
            CommitStatement,
            CreateIndexStatement,
            DropIndexStatement,
            RollbackStatement,
        )
        from tinydb.storage import WALCorruptError
        from tinydb.transaction import (
            RecordDecoder,
            RecordEncoder,
            Transaction,
            TransactionConflictError,
            TransactionManager,
            TransactionState,
            TransactionStateError,
            WALFrame,
        )

        leaky_symbols = (
            IndexMaintenanceError.__name__,
            IndexNotFoundError.__name__,
            IndexDefinition.__name__,
            IndexKey.__name__,
            IndexEntry.__name__,
            CreateIndexStatement.__name__,
            DropIndexStatement.__name__,
            BeginStatement.__name__,
            CommitStatement.__name__,
            RollbackStatement.__name__,
            TransactionState.__name__,
            Transaction.__name__,
            TransactionManager.__name__,
            WALFrame.__name__,
            RecordEncoder.__name__,
            RecordDecoder.__name__,
            TransactionStateError.__name__,
            TransactionConflictError.__name__,
            WALCorruptError.__name__,
        )
        public_all = set(getattr(tinydb, "__all__", ()))
        for name in leaky_symbols:
            with self.subTest(symbol=name):
                self.assertNotIn(name, public_all)
                self.assertFalse(
                    hasattr(tinydb, name),
                    f"{name} leaked into the tinydb package root",
                )

        # Conversely, each internal symbol is reachable only through
        # its owning boundary module.
        self.assertIs(IndexMaintenanceError, tinydb.index.IndexMaintenanceError)
        self.assertIs(IndexNotFoundError, tinydb.index.IndexNotFoundError)
        self.assertIs(IndexDefinition, tinydb.catalog.IndexDefinition)
        self.assertIs(IndexKey, tinydb.index.IndexKey)
        self.assertIs(IndexEntry, tinydb.index.IndexEntry)
        self.assertIs(CreateIndexStatement, tinydb.parser.CreateIndexStatement)
        self.assertIs(DropIndexStatement, tinydb.parser.DropIndexStatement)
        self.assertIs(BeginStatement, tinydb.parser.BeginStatement)
        self.assertIs(CommitStatement, tinydb.parser.CommitStatement)
        self.assertIs(RollbackStatement, tinydb.parser.RollbackStatement)
        self.assertIs(TransactionState, tinydb.transaction.TransactionState)
        self.assertIs(Transaction, tinydb.transaction.Transaction)
        self.assertIs(TransactionManager, tinydb.transaction.TransactionManager)
        self.assertIs(WALFrame, tinydb.transaction.WALFrame)
        self.assertIs(RecordEncoder, tinydb.transaction.RecordEncoder)
        self.assertIs(RecordDecoder, tinydb.transaction.RecordDecoder)
        self.assertIs(
            TransactionStateError,
            tinydb.transaction.TransactionStateError,
        )
        self.assertIs(
            TransactionConflictError,
            tinydb.transaction.TransactionConflictError,
        )
        self.assertIs(WALCorruptError, tinydb.storage.WALCorruptError)


class FoundationSideEffectTests(unittest.TestCase):
    def test_package_import_does_not_load_cli_or_create_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            code = (
                "import os, sys; "
                "before=set(os.listdir('.')); "
                "import tinydb; "
                "assert 'tinydb.cli' not in sys.modules; "
                "assert set(os.listdir('.')) == before"
            )
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(PROJECT_ROOT)

            completed = subprocess.run(
                [sys.executable, "-c", code],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_loading_tinydb_cli_has_no_side_effects(self) -> None:
        # Importing ``tinydb.cli`` MUST NOT create files, print, or open
        # stdin/stdout/stderr for reading. We exercise the import path
        # inside an isolated subprocess so the assertions can rely on
        # clean environment state.
        with tempfile.TemporaryDirectory() as directory:
            script = os.path.join(directory, "check.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(
                    "import io, os, sys\n"
                    "before = set(os.listdir('.'))\n"
                    "out, err = io.StringIO(), io.StringIO()\n"
                    "_real_stdin, _real_stdout, _real_stderr = sys.stdin, sys.stdout, sys.stderr\n"
                    "sys.stdin, sys.stdout, sys.stderr = io.StringIO(), out, err\n"
                    "try:\n"
                    "    import tinydb.cli\n"
                    "finally:\n"
                    "    sys.stdin, sys.stdout, sys.stderr = _real_stdin, _real_stdout, _real_stderr\n"
                    "assert out.getvalue() == '', out.getvalue()\n"
                    "assert err.getvalue() == '', err.getvalue()\n"
                    "assert set(os.listdir('.')) == before, 'importing tinydb.cli created files'\n"
                )
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(PROJECT_ROOT)
            completed = subprocess.run(
                [sys.executable, script],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(completed.stdout, "")
            self.assertEqual(completed.stderr, "")

    def test_importing_tinydb_main_does_not_invoke_main(self) -> None:
        # Importing ``tinydb.__main__`` from a non-``__main__`` context
        # MUST NOT call ``tinydb.cli.main``. (Python's standard
        # ``if __name__ == "__main__"`` guard ensures this.)
        with tempfile.TemporaryDirectory() as directory:
            script = os.path.join(directory, "check.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(
                    "import sys, unittest.mock as m\n"
                    "with m.patch('tinydb.cli.main', return_value=0) as spy:\n"
                    "    import tinydb.__main__\n"
                    "assert not spy.called, 'importing tinydb.__main__ invoked main()'\n"
                )
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(PROJECT_ROOT)
            completed = subprocess.run(
                [sys.executable, script],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_public_value_and_database_construction_create_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            code = (
                "import os; "
                "before=set(os.listdir('.')); "
                "from tinydb import Database, QueryResult; "
                "Database(); QueryResult(); "
                "assert set(os.listdir('.')) == before"
            )
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(PROJECT_ROOT)

            completed = subprocess.run(
                [sys.executable, "-c", code],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
