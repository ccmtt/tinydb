"""Executor boundary isolation tests.

Covers task 10.1 of the wp03 change.

Asserts that ``tinydb.executor`` does not import any forbidden internal
boundary (``cli``, ``index``, ``transaction``, ``database``, or the
package root) and that no executor symbol is reachable from the public
``tinydb`` package root.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
import unittest

import tinydb

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE_ROOT = PROJECT_ROOT / "tinydb"
EXECUTOR_PATH = PACKAGE_ROOT / "executor.py"

FORBIDDEN_EXECUTOR_IMPORTS = frozenset({
    "tinydb",
    "tinydb.cli",
    "tinydb.index",
    "tinydb.transaction",
    "tinydb.database",
    "tinydb.result",
})


def _executor_imports() -> set[str]:
    source = EXECUTOR_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("tinydb"):
                    imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith("tinydb") or node.level:
                full = module if not node.level else f"<relative:{node.level}>"
                imports.add(full)
    return imports


class ExecutorImportDirectionTests(unittest.TestCase):
    def test_executor_does_not_import_forbidden_boundaries(self) -> None:
        executor_imports = _executor_imports()
        self.assertEqual(
            executor_imports & FORBIDDEN_EXECUTOR_IMPORTS,
            set(),
            f"executor imports forbidden modules: {executor_imports & FORBIDDEN_EXECUTOR_IMPORTS}",
        )


class ExecutorPublicSurfaceTests(unittest.TestCase):
    def test_executor_module_level_symbols_are_not_exported_from_package_root(
        self,
    ) -> None:
        # The public API exposes neither the dispatcher nor the
        # individual statement handlers.
        forbidden = {
            "execute",
            "execute_create_table",
            "execute_drop_table",
            "execute_insert",
            "execute_update",
            "execute_delete",
            "execute_select",
            "UnsupportedStatementError",
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
            "aggregate_group",
            "compare_values_for_order",
            "evaluate_expression",
            "evaluate_where",
        }
        leaked = forbidden & set(getattr(tinydb, "__all__", ()))
        self.assertEqual(leaked, set())

    def test_executor_internal_types_unreachable_via_tinydb(self) -> None:
        for name in (
            "execute",
            "execute_create_table",
            "execute_drop_table",
            "execute_insert",
            "execute_update",
            "execute_delete",
            "execute_select",
            "UnsupportedStatementError",
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
            "aggregate_group",
            "compare_values_for_order",
            "evaluate_expression",
            "evaluate_where",
        ):
            with self.subTest(name=name):
                self.assertFalse(
                    hasattr(tinydb, name),
                    f"tinydb.{name} should not be importable from package root",
                )

    def test_row_evaluation_helpers_remain_in_executor_module(self) -> None:
        from tinydb import executor

        for name in (
            "evaluate_where",
            "evaluate_expression",
            "aggregate_group",
            "compare_values_for_order",
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
        ):
            with self.subTest(name=name):
                self.assertTrue(
                    hasattr(executor, name),
                    f"tinydb.executor.{name} should be defined",
                )


class ExecutorStandaloneOperationTests(unittest.TestCase):
    def test_executor_module_imports_without_forbidden_boundaries(self) -> None:
        import sys

        before = set(sys.modules)
        try:
            importlib.import_module("tinydb.executor")
            after = set(sys.modules)
            forbidden_prefixes = (
                "tinydb.cli",
                "tinydb.index",
                "tinydb.transaction",
                "tinydb.database",
            )
            for module_name in after - before:
                for forbidden in forbidden_prefixes:
                    if module_name == forbidden or module_name.startswith(
                        forbidden + "."
                    ):
                        self.fail(
                            f"tinydb.executor transitively imported {module_name}"
                        )
        finally:
            pass

    def test_row_evaluation_helpers_do_not_import_parser_ast_module(self) -> None:
        """Direct evidence for the "Row evaluation never touches parser
        AST modules" scenario in query-execution spec: inspect the
        source of each row-evaluation helper and verify their function
        bodies do not contain ``import tinydb.parser`` statements. The
        helpers may receive parser AST nodes as arguments (the executor
        module already imports them at module level for shared type
        references), but they must not perform new parser imports of
        their own.
        """
        import inspect

        from tinydb import executor

        for name in (
            "evaluate_where",
            "evaluate_expression",
            "aggregate_group",
            "compare_values_for_order",
        ):
            with self.subTest(helper=name):
                source = inspect.getsource(getattr(executor, name))
                self.assertNotIn(
                    "import tinydb.parser",
                    source,
                    f"{name} body must not import tinydb.parser",
                )
                self.assertNotIn(
                    "from tinydb.parser",
                    source,
                    f"{name} body must not import from tinydb.parser",
                )


if __name__ == "__main__":
    unittest.main()