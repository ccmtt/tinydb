from __future__ import annotations

import pathlib
import unittest


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _markdown_section(document: str, heading: str) -> str:
    marker = f"## {heading}"
    section = document.split(marker, 1)[1]
    return section.split("\n## ", 1)[0]


class FoundationDocumentationTests(unittest.TestCase):
    def test_readme_documents_install_test_dependency_and_public_api(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")

        for expected in (
            "python -m pip install .",
            "python -m unittest discover -s tests -v",
            "zero runtime dependencies",
            "Database",
            "QueryResult",
            "TinyDBError",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, readme)

    def test_architecture_documents_boundaries_dependencies_and_error_rule(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )

        for boundary in (
            "parser",
            "catalog",
            "storage",
            "executor",
            "index",
            "transaction",
            "cli",
        ):
            with self.subTest(boundary=boundary):
                self.assertIn(f"`{boundary}`", architecture)

        self.assertIn("Database", architecture)
        self.assertIn("composition root", architecture)
        self.assertIn("preserved as `__cause__`", architecture)

    def test_readme_describes_storage_and_executor_boundaries(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "tinydb.storage",
            "tinydb.executor",
            "create table",
            "drop table",
            "insert",
            "update",
            "delete",
            "internal storage",
            "internal executor",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_describes_storage_and_executor_boundaries(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "storage",
            "executor",
            "create table",
            "drop table",
            "insert",
            "update",
            "delete",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)


class CatalogDocumentationTests(unittest.TestCase):
    def test_readme_documents_internal_catalog_boundary(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")

        for phrase in (
            "## Internal catalog",
            "tinydb.catalog",
            "ColumnType",
            "ColumnConstraint",
            "ColumnDefinition",
            "TableSchema",
            "PRIMARY KEY",
            "NOT NULL",
            "UNIQUE",
            "INT",
            "FLOAT",
            "TEXT",
            "BOOL",
            "process-local memory",
            "Catalog types and exceptions",
            "intentionally not exported",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, readme)

    def test_documentation_keeps_zero_runtime_dependency_claim(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("zero runtime dependencies", readme)


class ExecutorAndStorageDocumentationTests(unittest.TestCase):
    def test_readme_lists_currently_supported_ddl_dml(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "create table",
            "drop table",
            "insert",
            "update",
            "delete",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_readme_lists_deferred_clauses(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "select",
            "where",
            "order by",
            "limit",
            "offset",
            "group by",
            "begin",
            "commit",
            "rollback",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)
        # ``ALTER TABLE`` is now documented as a deferred capability
        # and not implemented.
        self.assertIn("alter table", normalized)


class RowEvaluationSublayerDocumentationTests(unittest.TestCase):
    """Task 12.2: docs describe the row-evaluation sublayer and the new
    SELECT / WHERE / ORDER BY / LIMIT / OFFSET / GROUP BY capabilities."""

    def test_readme_describes_row_evaluation_sublayer(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for phrase in (
            "evaluate_where",
            "evaluate_expression",
            "aggregate_group",
            "compare_values_for_order",
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, readme)

    def test_readme_describes_row_evaluation_boundary_constraints(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "does not import the parser ast modules",
            "does not touch storage pages",
            "does not raise parser-internal exceptions",
            "does not raise catalog-typed type-mismatch errors",
            "not exported from the package root",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_readme_describes_select_capabilities(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "## reading data",
            "## writing data with where",
            "select *",
            "where",
            "order by id asc",
            "order by id desc",
            "limit",
            "offset",
            "group by",
            "count(*)",
            "count(",
            "sum(",
            "avg(",
            "null",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_readme_lists_explicit_still_not_implemented_capabilities(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "cli",
            "repl",
            "concurrent access",
            "join",
            "alter table",
            "views",
            "triggers",
            "foreign keys",
            "multi-column indexes",
            "expression indexes",
            "unique indexes",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_describes_row_evaluation_sublayer(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        for phrase in (
            "evaluate_where",
            "evaluate_expression",
            "aggregate_group",
            "compare_values_for_order",
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, architecture)

    def test_architecture_describes_select_execution_pipeline(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "### select execution pipeline",
            "catalog lookup",
            "row-image deserialization",
            "where",
            "group by",
            "order by",
            "limit",
            "offset",
            "count(*)",
            "sum(",
            "avg(",
            "nulls last",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_describes_row_evaluation_boundary_constraints(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "must not import parser ast modules",
            "must not touch storage pages",
            "must not raise parser-internal exceptions",
            "must not raise catalog-typed type-mismatch errors",
            "not exported from the package root",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_lists_explicit_still_not_implemented_capabilities(
        self,
    ) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "cli",
            "repl",
            "concurrency",
            "join",
            "alter table",
            "views",
            "triggers",
            "foreign keys",
            "multi-column indexes",
            "expression indexes",
            "unique indexes",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_describes_select_error_translation(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        for phrase in (
            "WhereEvaluationError",
            "AggregateTypeError",
            "AggregateEmptyGroupError",
            "ConstraintError",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, architecture)


class IndexDocumentationTests(unittest.TestCase):
    """§14.2 — README and architecture describe the implemented index boundary."""

    def test_readme_documents_index_ddl_and_acceleration(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        for fragment in (
            "## indexes and index-accelerated where",
            "create index",
            "drop index",
            "single-column b-tree",
            "indexed_column",
            "where <indexed_column> = <literal>",
            "where <indexed_column> [< | <=] <literal> and <indexed_column> [> | >=] <literal>",
            "## internal index",
            "tinydb.index",
            "search",
            "range",
            "insert",
            "delete",
            "build",
            "drop",
            "indexmaintenanceerror",
            "indexnotfounderror",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_describes_implemented_index_boundary(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "single-column b-tree",
            "index",
            "search",
            "range",
            "insert",
            "delete",
            "build",
            "_indexpageio",
            "try_pick_index_access_path",
            "indexaccessplan",
            "_collect_matches",
            "indexmaintenanceerror",
            "indexnotfounderror",
            "runtime-injected",
            "drop table",
            "cascade",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_documents_index_error_translation(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "index `indexmaintenanceerror` → `constrainterror`",
            "index `indexnotfounderror` → `constrainterror`",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_updates_deferred_clauses_for_index(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        # ``b-tree indexes`` is no longer in the deferred list —
        # single-column B-tree is implemented in WP05.
        self.assertNotIn("b-tree indexes", normalized)
        # ``non-transactional index maintenance`` is no longer in the
        # deferred list either — WP06 added transactional index
        # maintenance.
        self.assertNotIn("non-transactional index maintenance", normalized)

    def test_readme_updates_deferred_clauses_for_index(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        normalized = " ".join(readme.lower().split())
        self.assertNotIn("b-tree indexes", normalized)
        self.assertNotIn("non-transactional index maintenance", normalized)


class CliDocumentationTests(unittest.TestCase):
    def test_architecture_describes_cli_boundary(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        normalized = " ".join(architecture.lower().split())
        for fragment in (
            "tinydb.cli",
            "tinydb> ",
            "tinydb*> ",
            "--sql",
            "--continue-on-error",
            "format_tinydb_error",
            "cause chain",
            "depth cap 3",
            "exit-code mapping",
            "python -m tinydb",
            "tinydb console script",
            "only depends on the package-root public surface and the python standard library",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_removes_cli_from_deferred_clauses(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        deferred = " ".join(
            _markdown_section(architecture, "Deferred clauses").lower().split()
        )
        self.assertNotIn("cli / repl behavior", deferred)
        for fragment in (
            "network services",
            "client-server",
            "remote protocols",
            "concurrency",
            "mvcc",
            "isolation levels",
            "savepoint",
            "nested transactions",
            "ddl inside an explicit transaction",
            "join",
            "alter table",
            "views",
            "triggers",
            "foreign keys",
            "subqueries",
            "insert into ... select",
            "parameterized statements",
            "multi-statement batches",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, deferred)

    def test_readme_documents_cli_repl_section(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        section = _markdown_section(readme, "CLI / REPL")
        for fragment in (
            "tinydb <db_path>",
            "python -m tinydb <db_path>",
            "--sql <file>",
            "--continue-on-error",
            "QueryResult",
            "TinyDBError",
            "stderr",
            "BEGIN",
            "INSERT",
            "COMMIT",
            "`exit`",
            "`quit`",
            "EOF",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, section)

    def test_readme_removes_cli_from_current_limitations(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        limitations = " ".join(
            _markdown_section(readme, "Current limitations").lower().split()
        )
        self.assertNotIn("cli and repl behavior", limitations)
        for fragment in (
            "network services",
            "client-server",
            "remote protocols",
            "concurrent access",
            "mvcc",
            "isolation levels",
            "savepoint",
            "nested transactions",
            "ddl inside an explicit transaction",
            "join",
            "alter table",
            "views",
            "triggers",
            "foreign keys",
            "subqueries",
            "insert into ... select",
            "parameterized statements",
            "multi-statement batches",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, limitations)


class EndToEndDocumentationTests(unittest.TestCase):
    """WP08 §11: README and architecture describe the end-to-end
    hardening capability; the deferred-clauses / current-limitations
    lists remain intact."""

    def test_readme_documents_end_to_end_section(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        section = _markdown_section(
            readme, "End-to-end usage, persistence, and recovery",
        )
        normalized = " ".join(section.lower().split())
        for fragment in (
            "cross-session persistence",
            "recovery from an abrupt termination",
            "corrupt wal surfaces a public `storageerror`",
            "walcorrupterror",
            "pre-`begin` snapshot",
            "implicit flush",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_architecture_documents_end_to_end_hardening_section(self) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        section = _markdown_section(architecture, "End-to-end hardening")
        normalized = " ".join(section.lower().split())
        for fragment in (
            "persistence round-trip",
            "crash-before-commit recovery",
            "corrupt-wal detection",
            "index / full-scan parity",
            "scale beyond the buffer pool",
            "autocommit / explicit transaction interleaving",
            "public error categories",
            "cli subprocess",
            "import only the public",
            "external-observer action",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, normalized)

    def test_readme_current_limitations_still_lists_unreachable_capabilities(
        self,
    ) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        limitations = " ".join(
            _markdown_section(readme, "Current limitations").lower().split()
        )
        for fragment in (
            "join",
            "alter table",
            "views",
            "triggers",
            "foreign keys",
            "concurrent access",
            "network services",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, limitations)

    def test_architecture_deferred_clauses_still_lists_unreachable_capabilities(
        self,
    ) -> None:
        architecture = (PROJECT_ROOT / "docs" / "architecture.md").read_text(
            encoding="utf-8"
        )
        deferred = " ".join(
            _markdown_section(architecture, "Deferred clauses").lower().split()
        )
        for fragment in (
            "join",
            "alter table",
            "concurrency",
            "network services",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, deferred)


if __name__ == "__main__":
    unittest.main()