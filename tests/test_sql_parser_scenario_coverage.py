from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC_PATH = (
    PROJECT_ROOT
    / "openspec"
    / "specs"
    / "sql-parser-ast"
    / "spec.md"
)
PARSER_TEST_PREFIXES = (
    "tests.test_sql_parser.",
    "tests.test_sql_parser_scenarios.",
)
SCENARIO_TEST_PREFIX = "tests.test_sql_parser_scenarios.SqlParserScenarioTests."


def scenario_test(scenario: str) -> str:
    method_name = "test_" + re.sub(r"[^a-z0-9]+", "_", scenario.lower()).strip("_")
    return SCENARIO_TEST_PREFIX + method_name


SCENARIOS = (
    "Mixed-case SQL is tokenized with positions",
    "Identifier and literal values remain distinguishable",
    "Invalid character stops tokenization",
    "Exact literal and identifier forms are represented",
    "Unsupported lexical form is rejected",
    "Statement with optional terminator parses",
    "Multiple statements are rejected",
    "Repeated terminator is rejected",
    "SELECT tail clauses and aggregates are recorded, not rejected",
    "Non-SELECT trailing unsupported clause is rejected",
    "Unsupported top-level statement is rejected",
    "Parsed structure preserves order and spans",
    "Caller attempts to mutate an AST",
    "Public package surface is inspected",
    "CREATE TABLE is represented",
    "DROP TABLE is represented",
    "CREATE TABLE is incomplete",
    "Unsupported type spelling is rejected syntactically",
    "INSERT with explicit columns is represented",
    "INSERT without explicit columns is represented",
    "INSERT has mismatched list lengths",
    "SELECT projection, filter, grouping, ordering, and pagination are represented",
    "SELECT all columns without tail clauses is represented",
    "SELECT with tail clauses but no aggregates is represented",
    "SELECT aggregate with GROUP BY is represented",
    "JOIN, UNION, subquery, HAVING, DISTINCT, and alias are rejected",
    "UPDATE assignments and filter are represented",
    "DELETE without filter is represented",
    "UPDATE has no assignment",
    "UPDATE without WHERE is represented",
    "DELETE without WHERE is represented for full-table delete",
    "BEGIN is represented as BeginStatement",
    "COMMIT is represented as CommitStatement",
    "ROLLBACK is represented as RollbackStatement",
    "BEGIN with trailing semicolon parses",
    "COMMIT with trailing semicolon parses",
    "ROLLBACK with trailing semicolon parses",
    "BEGIN TRANSACTION is rejected",
    "COMMIT WORK is rejected",
    "ROLLBACK WORK is rejected",
    "START TRANSACTION is rejected",
    "BEGIN followed by an unexpected token is rejected",
    "COMMIT followed by an unexpected token is rejected",
    "ROLLBACK followed by an unexpected token is rejected",
    "Transaction AST nodes are not exported from the package root",
    "Boolean precedence is preserved",
    "Parentheses override precedence",
    "Expression contains unknown names",
    "Unexpected token reports its location",
    "Missing token at end of input reports EOF",
    "Unterminated literal reports its start",
    "Lexical and syntax failures are distinguishable",
    "SQL is parsed in an empty directory",
    "Parser dependencies are inspected",
    "SQL is submitted through Database before execution support",
    "Runtime dependency metadata and imports are inspected",
    "Parser test suite is enumerated",
    "Parser tests run without database subsystems",
)
SCENARIO_TESTS = {scenario: (scenario_test(scenario),) for scenario in SCENARIOS}


def collected_test_ids() -> set[str]:
    module_names = [
        f"tests.{path.stem}"
        for path in sorted((PROJECT_ROOT / "tests").glob("test_*.py"))
    ]
    suite = unittest.defaultTestLoader.loadTestsFromNames(module_names)

    def walk(item: unittest.TestSuite) -> set[str]:
        result: set[str] = set()
        for child in item:
            if isinstance(child, unittest.TestSuite):
                result.update(walk(child))
            else:
                result.add(child.id())
        return result

    return walk(suite)


class ParserScenarioCoverageTests(unittest.TestCase):
    def test_every_spec_scenario_maps_to_collected_automated_test(self) -> None:
        spec = SPEC_PATH.read_text(encoding="utf-8")
        scenarios = set(re.findall(r"^#### Scenario: (.+)$", spec, re.MULTILINE))

        self.assertEqual(len(scenarios), 58)
        self.assertEqual(set(SCENARIO_TESTS), scenarios)
        collected = collected_test_ids()
        for scenario, test_ids in SCENARIO_TESTS.items():
            with self.subTest(scenario=scenario):
                self.assertTrue(test_ids)
                self.assertTrue(set(test_ids).issubset(collected))

    def test_parser_contract_has_minimum_count_and_all_statement_entries(self) -> None:
        parser_ids = {
            test_id
            for test_id in collected_test_ids()
            if test_id.startswith(PARSER_TEST_PREFIXES)
        }

        self.assertGreaterEqual(len(parser_ids), 20)
        for required_test in (
            "test_create_table_is_represented",
            "test_drop_table_is_represented",
            "test_insert_with_explicit_columns_is_represented",
            "test_select_all_columns_without_tail_clauses_is_represented",
            "test_update_assignments_and_filter_are_represented",
            "test_delete_without_where_is_represented_for_full_table_delete",
            "test_begin_is_represented_as_beginstatement",
            "test_commit_is_represented_as_commitstatement",
            "test_rollback_is_represented_as_rollbackstatement",
        ):
            with self.subTest(required_test=required_test):
                self.assertIn(SCENARIO_TEST_PREFIX + required_test, parser_ids)

    def test_parser_suite_runs_without_database_subsystems(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(PROJECT_ROOT)
            completed = subprocess.run(
                [sys.executable, "-m", "unittest", "tests.test_sql_parser", "-v"],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(os.listdir(directory), [])


if __name__ == "__main__":
    unittest.main()
