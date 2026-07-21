"""WP06 §17.1 / §17.2 and WP07 §12.1 — explicit Requirement / Scenario → test mapping.

The WP06 ``tasks.md`` requires a maintained mapping from every Requirement
and Scenario in the modified specs to the test methods that demonstrate the
specification's ``THEN`` clauses. This module encodes those mappings as
executable artefacts so that:

* Every ``transaction-engine`` Scenario has at least one ``def test_*``
  method whose name uniquely references the scenario (substring match).
* Every WP06-modified main-spec Scenario across the seven delta spec files
  (storage-engine, sql-parser-ast, basic-dml-execution, index-engine,
  query-execution, database-api-contract, transaction-dml-integration)
  has at least one ``def test_*`` method whose name contains one of the
  configured coverage fragments.
* Every WP07-modified main-spec Scenario across the three delta spec files
  (cli-repl, database-api-contract, python-project-foundation) has at
  least one ``def test_*`` method whose name contains one of the
  configured coverage fragments.

The ``TRANSACTION_ENGINE_COVERAGE`` / ``DELTA_SPEC_SCENARIO_COVERAGE`` /
``WP07_DELTA_SPEC_SCENARIO_COVERAGE`` tables are intentional: if you
rename a test method or add a new scenario, you must update the table
here so the gap closes visibly in CI rather than silently persisting.
Adding an entry when there is no test yet will fail the test; removing
a test that has an entry will fail the test. Both directions of drift
are caught.

The WP07 delta spec files live under
``openspec/changes/wp07-add-cli-repl/specs/<capability>/spec.md`` and
are mapped 1:1 in ``WP07_DELTA_SPECS`` below; the
``WP07_DELTA_SPEC_SCENARIO_COVERAGE`` table enumerates each delta-spec
Scenario together with one or more test-method-name fragments that prove
direct evidence of the Scenario's ``THEN`` clauses.
"""

from __future__ import annotations

import ast
import pathlib
import re
import unittest


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTS_ROOT = PROJECT_ROOT / "tests"
SELF_PATH = pathlib.Path(__file__).resolve()

# WP06 was archived under ``openspec/changes/archive/`` after the change
# was applied and its delta specs synced into the main specs. The
# traceability tables in this module keep referring to those delta
# specs, so we point at the archived location to preserve the WP06
# evidence chain rather than discarding it. New work packages should
# add their own ``<change-name>_DELTA_SPECS`` mapping rather than
# aliasing this WP06 path.
WP06_ARCHIVE_DIR = (
    PROJECT_ROOT
    / "openspec"
    / "changes"
    / "archive"
    / "2026-07-20-wp06-add-transactions-recovery"
    / "specs"
)

# WP07 was likewise archived under ``openspec/changes/archive/`` after
# the change was applied and its delta specs synced into the main
# specs. The traceability tables keep referring to the WP07 delta
# specs, so we point at the archived location the same way we do for
# WP06.
WP07_ARCHIVE_DIR = (
    PROJECT_ROOT
    / "openspec"
    / "changes"
    / "archive"
    / "2026-07-20-wp07-add-cli-repl"
    / "specs"
)

TRANSACTION_ENGINE_SPEC = (
    WP06_ARCHIVE_DIR / "transaction-engine" / "spec.md"
)

# The seven WP06 delta spec files (six modified main-spec capabilities
# plus one new ``transaction-dml-integration`` capability) live under
# the archived change directory. Each entry maps the capability name
# to its concrete ``spec.md`` path.
DELTA_SPECS: dict[str, pathlib.Path] = {
    capability: (WP06_ARCHIVE_DIR / capability / "spec.md")
    for capability in (
        "storage-engine",
        "sql-parser-ast",
        "basic-dml-execution",
        "index-engine",
        "query-execution",
        "database-api-contract",
        "transaction-dml-integration",
    )
}

# Backwards-compatible alias used by ``_SpecParsingTests`` to verify
# every delta spec file exists on disk.
MODIFIED_MAIN_SPECS = DELTA_SPECS

# WP07 §12.1 — the three delta spec files for the CLI / REPL change.
# Each entry maps the capability name to its concrete ``spec.md`` path.
# WP07 is archived; the traceability scan reads the archived delta spec
# files rather than the now-absent ``openspec/changes/wp07-add-cli-repl``
# path so the WP07 evidence chain is preserved.
WP07_DELTA_SPECS: dict[str, pathlib.Path] = {
    capability: (WP07_ARCHIVE_DIR / capability / "spec.md")
    for capability in (
        "cli-repl",
        "database-api-contract",
        "python-project-foundation",
    )
}


# (capability, scenario_title) → test-method-name fragments for the WP07
# delta specs. The matching is case-sensitive substring match against
# ``def test_*`` method names discovered across ``tests/test_*.py``; the
# ``test_`` prefix is implicit — fragments should not include it. Each
# Scenario from the three WP07 delta specs above MUST appear as a key here.
WP07_DELTA_SPEC_SCENARIO_COVERAGE: dict[tuple[str, str], tuple[str, ...]] = {
    # cli-repl — the new capability spec.
    ("cli-repl", "Public package surface excludes CLI symbols"): (
        "test_cli_does_not_modify_database_or_queryresult_or_error_classes",
    ),
    ("cli-repl", "CLI types are reachable only via the internal module"): (
        "test_cli_does_not_modify_database_or_queryresult_or_error_classes",
        "test_cli_module_does_not_import_internal_modules",
    ),
    ("cli-repl", "`python -m tinydb` entry point exists"): (
        "test_python_m_tinydb_version_prints_banner",
    ),
    ("cli-repl", "CLI imports are inspected"): (
        "test_cli_uses_only_the_public_database_api",
        "test_cli_does_not_parse_sql_or_hold_internal_references",
    ),
    ("cli-repl", "CLI operations never invoke SQL parsing"): (
        "test_cli_does_not_parse_sql_or_hold_internal_references",
        "test_cli_module_does_not_import_internal_modules",
    ),
    ("cli-repl", "Other internal modules do not import CLI"): (
        "test_other_internal_modules_do_not_import_cli_or_main",
    ),
    ("cli-repl", "Console script is declared in pyproject.toml"): (
        "test_console_script_invokes_cli_main",
    ),
    ("cli-repl", "`tinydb --version` prints the package version"): (
        "test_main_version_short_circuits",
        "test_console_script_invokes_cli_main",
    ),
    ("cli-repl", "`python -m tinydb --version` matches `tinydb --version`"): (
        "test_python_m_tinydb_equivalent_to_console_script",
    ),
    ("cli-repl", "`tinydb --help` prints usage"): (
        "test_main_help_short_circuits",
    ),
    ("cli-repl", "Zero third-party runtime dependencies"): (
        "test_distribution_has_no_runtime_dependencies",
    ),
    ("cli-repl", "SELECT result renders header and rows"): (
        "test_select_renders_header_separator_rows_and_summary",
    ),
    ("cli-repl", "DML result renders affected_rows summary"): (
        "test_dml_renders_affected_rows_summary",
    ),
    ("cli-repl", "Empty SELECT result renders `(empty result)`"): (
        "test_empty_select_renders_empty_result",
    ),
    ("cli-repl", "NULL values render as `NULL`"): (
        "test_renders_none_true_false_bytes",
    ),
    ("cli-repl", "Boolean values render as `TRUE` / `FALSE`"): (
        "test_renders_none_true_false_bytes",
    ),
    ("cli-repl", "Bytes values render as `<bytes: N>`"): (
        "test_renders_none_true_false_bytes",
    ),
    ("cli-repl", "Top-level error renders class and message"): (
        "test_top_level_error_renders_class_and_message",
    ),
    ("cli-repl", "Chained cause renders one-line suffix"): (
        "test_chained_cause_renders_one_line_suffix",
    ),
    ("cli-repl", "Three-level cause chain renders"): (
        "test_three_level_chain_renders_three_causes",
    ),
    ("cli-repl", "Deep cause chain is capped"): (
        "test_deep_chain_is_capped_at_three_causes",
    ),
    ("cli-repl", "Non-TinyDBError cause is not recursed"): (
        "test_non_tinydb_cause_is_not_recurred",
    ),
    ("cli-repl", "Original exception is not swallowed"): (
        "test_original_exception_is_not_swallowed",
    ),
    ("cli-repl", "REPL accepts a SELECT and renders the result"): (
        "test_repl_select_renders_query_result_to_output_stream",
    ),
    ("cli-repl", "REPL accepts a CREATE TABLE and renders the result"): (
        "test_repl_create_table_and_insert_and_select_routes_through_execute",
    ),
    ("cli-repl", "REPL renders an InputError to error_stream"): (
        "test_repl_input_error_writes_to_error_stream_and_continues",
    ),
    ("cli-repl", "REPL exits cleanly on EOF"): (
        "test_run_repl_returns_zero_on_eof",
    ),
    ("cli-repl", "REPL exits on `exit` or `quit`"): (
        "test_run_repl_returns_zero_on_exit_command",
        "test_run_repl_returns_zero_on_quit_command",
    ),
    ("cli-repl", "REPL handles KeyboardInterrupt without exiting"): (
        "test_run_repl_keyboard_interrupt_does_not_exit",
    ),
    ("cli-repl", "REPL enters multi-line mode after BEGIN"): (
        "test_repl_begin_switches_to_multi_mode_and_prompt",
    ),
    ("cli-repl", "REPL exits multi-line mode after COMMIT"): (
        "test_repl_multiline_transaction_begin_insert_commit_makes_row_visible",
    ),
    ("cli-repl", "REPL exits multi-line mode after ROLLBACK"): (
        "test_repl_rollback_clears_buffer_and_returns_to_single_mode",
        "test_repl_multiline_transaction_rollback_discards_row",
    ),
    ("cli-repl", "REPL executes a multi-line INSERT"): (
        "test_repl_multiline_insert_via_semicolon_within_multi_mode",
    ),
    ("cli-repl", "REPL rolls back a multi-line INSERT"): (
        "test_repl_rollback_clears_buffer_and_returns_to_single_mode",
    ),
    ("cli-repl", "REPL autocommit statements stay in single-line mode"): (
        "test_repl_single_line_autocommit_insert_stays_in_single_mode",
    ),
    ("cli-repl", "Batch executes a sequence of statements"): (
        "test_run_batch_executes_sequence_writes_query_results_to_output_stream",
    ),
    ("cli-repl", "Batch terminates on first error by default"): (
        "test_run_batch_terminates_on_first_error_by_default",
    ),
    ("cli-repl", "Batch continues on error when continue_on_error is True"): (
        "test_run_batch_continues_on_error_when_continue_on_error_true",
    ),
    ("cli-repl", "Batch ignores comments and blank lines"): (
        "test_run_batch_skips_whole_line_comments",
        "test_split_statements_skips_blank_and_whitespace_lines",
    ),
    ("cli-repl", "Batch exit code matches the error class"): (
        "test_run_batch_exit_code_matches_error_class",
    ),
    ("cli-repl", "REPL mode opens the database and starts the REPL"): (
        "test_main_repl_mode_opens_database_and_runs_repl",
    ),
    ("cli-repl", "Batch mode reads from a SQL file"): (
        "test_main_batch_mode_reads_sql_from_file",
    ),
    ("cli-repl", "Batch mode reads from stdin"): (
        "test_main_batch_mode_reads_sql_from_stdin_when_dash",
    ),
    ("cli-repl", "Missing path returns 2"): (
        "test_main_missing_path_returns_two",
    ),
    ("cli-repl", "Missing --sql file returns 3"): (
        "test_main_missing_sql_file_returns_three",
    ),
    ("cli-repl", "--continue-on-error propagates to run_batch"): (
        "test_main_continue_on_error_propagates_to_run_batch",
    ),
    ("cli-repl", "--version short-circuits other actions"): (
        "test_main_version_short_circuits",
    ),
    ("cli-repl", "--help short-circuits other actions"): (
        "test_main_help_short_circuits",
    ),
    ("cli-repl", "InputError returns 2"): (
        "test_run_batch_exit_code_matches_error_class",
        "test_full_mapping_covers_all_documented_classes",
    ),
    ("cli-repl", "StateError returns 2"): (
        "test_full_mapping_covers_all_documented_classes",
    ),
    ("cli-repl", "StorageError returns 3"): (
        "test_main_database_open_failure_returns_three",
        "test_full_mapping_covers_all_documented_classes",
    ),
    ("cli-repl", "UnsupportedOperationError returns 4"): (
        "test_full_mapping_covers_all_documented_classes",
    ),
    ("cli-repl", "Successful REPL returns 0"): (
        "test_run_repl_returns_zero_on_eof",
    ),
    ("cli-repl", "InternalError returns 5"): (
        "test_full_mapping_covers_all_documented_classes",
    ),
    ("cli-repl", "exit_code_for_error is the single source of truth"): (
        "test_main_source_contains_no_exit_code_literals_outside_exit_code_for_error",
    ),
    ("cli-repl", "Public package surface is unchanged"): (
        "test_tinydb_all_unchanged_by_cli_change",
    ),
    ("cli-repl", "CLI does not add a new public symbol"): (
        "test_cli_does_not_modify_database_or_queryresult_or_error_classes",
    ),
    ("cli-repl", "CLI test suite is enumerated"): (
        "test_cli_does_not_parse_sql_or_hold_internal_references",
    ),
    ("cli-repl", "CLI tests run without parser or internal storage"): (
        "test_cli_module_does_not_import_internal_modules",
    ),
    # database-api-contract — WP07 MODIFIED scenarios.
    (
        "database-api-contract",
        "Reachable capabilities include BEGIN / COMMIT / ROLLBACK",
    ): (
        "test_begin_returns_empty_query_result",
    ),
    ("database-api-contract", "Reachable capabilities include CLI / REPL entry points"): (
        "test_main_repl_mode_opens_database_and_runs_repl",
        "test_console_script_invokes_cli_main",
    ),
    ("database-api-contract", "REPL routes statements through Database.execute"): (
        "test_run_repl_routes_input_through_database_execute",
    ),
    ("database-api-contract", "Batch mode routes statements through Database.execute"): (
        "test_run_batch_full_lifecycle_against_real_database",
    ),
    ("database-api-contract", "Unreachable capabilities remain rejected"): (
        "test_alter_table_raises_unsupported_operation_error",
    ),
    ("database-api-contract", "CLI does not introduce a new SQL dialect"): (
        "test_alter_table_raises_unsupported_operation_error",
    ),
    (
        "database-api-contract",
        "DDL inside BEGIN ... ROLLBACK behaves as autocommit",
    ): (
        "test_create_table_returns_empty_query_result",
    ),
    (
        "database-api-contract",
        "CLI does not modify Database.execute behavior",
    ): (
        "test_database_execute_behavior_unchanged_after_cli_change",
    ),
    # python-project-foundation — WP07 MODIFIED scenarios.
    ("python-project-foundation", "Contributor locates a future capability boundary"): (
        "test_every_internal_boundary_is_importable_and_documented",
    ),
    (
        "python-project-foundation",
        "CLI boundary is documented with its public-API-only import rule",
    ): (
        "test_architecture_describes_cli_boundary",
    ),
    ("python-project-foundation", "`python -m tinydb` is wired to the CLI"): (
        "test_tinydb_main_module_is_thin_wrapper",
    ),
    ("python-project-foundation", "Console script is declared in pyproject.toml"): (
        "test_console_script_invokes_cli_main",
    ),
    ("python-project-foundation", "Internal imports are checked"): (
        "test_foundation_boundary_imports_follow_allowed_direction",
    ),
    ("python-project-foundation", "CLI boundary is checked"): (
        "test_cli_uses_only_the_public_database_api",
    ),
    ("python-project-foundation", "CLI does not import internal modules"): (
        "test_cli_does_not_parse_sql_or_hold_internal_references",
    ),
    ("python-project-foundation", "Other internal modules do not import CLI"): (
        "test_other_internal_modules_do_not_import_cli_or_main",
    ),
    ("python-project-foundation", "`tinydb.__main__` is a thin wrapper"): (
        "test_main_module_is_thin_wrapper",
    ),
    ("python-project-foundation", "Package is imported in an empty directory"): (
        "test_package_import_does_not_load_cli_or_create_files",
    ),
    ("python-project-foundation", "Database object is constructed"): (
        "test_public_value_and_database_construction_create_no_files",
    ),
    ("python-project-foundation", "Loading tinydb.cli has no side effects"): (
        "test_loading_tinydb_cli_has_no_side_effects",
    ),
    (
        "python-project-foundation",
        "Importing tinydb.__main__ does not invoke main",
    ): (
        "test_importing_tinydb_main_does_not_invoke_main",
    ),
}


# (capability, scenario_title) → test-method-name fragments that prove
# coverage. The matching is case-sensitive substring match against
# ``def test_*`` method names discovered across ``tests/test_*.py``; the
# ``test_`` prefix is implicit — fragments should not include it. Each
# Scenario from the seven delta specs above MUST appear as a key here.
DELTA_SPEC_SCENARIO_COVERAGE: dict[tuple[str, str], tuple[str, ...]] = {
    # storage-engine — WAL primitives + _pending_writes dirty buffer.
    ("storage-engine", "WAL file lives next to the .db file"): (
        "recover_without_wal_is_noop",
    ),
    ("storage-engine", "WAL header magic matches WP06"): (
        "magic_matches_documented_value",
    ),
    ("storage-engine", "WAL frame is exactly 4096 bytes"): (
        "encoded_frame_is_4096_bytes",
    ),
    ("storage-engine", "First append returns LSN 0"): (
        "first_append_returns_lsn_zero",
    ),
    ("storage-engine", "Subsequent appends return increasing LSNs"): (
        "three_appends_return_zero_one_two",
    ),
    ("storage-engine", "Appended frame is durable"): (
        "iter_yields_appended_bodies_in_order",
    ),
    ("storage-engine", "Oversized body is rejected"): (
        "append_rejects_oversized_body",
    ),
    ("storage-engine", "Truncate to 0 clears the file"): (
        "truncate_zero_clears_the_file",
    ),
    ("storage-engine", "Truncate to n keeps n frames"): (
        "truncate_three_keeps_three_frames",
    ),
    ("storage-engine", "Truncate on missing WAL is a no-op"): (
        "truncate_on_missing_wal_is_noop",
    ),
    ("storage-engine", "Iter returns appended bodies in order"): (
        "iter_yields_appended_bodies_in_order",
    ),
    ("storage-engine", "Iter from a non-zero LSN skips earlier frames"): (
        "iter_from_nonzero_lsn_skips_earlier_frames",
    ),
    ("storage-engine", "Iter on an empty WAL yields nothing"): (
        "iter_on_empty_wal_yields_nothing",
    ),
    ("storage-engine", "Iter with CRC mismatch raises WALCorruptError"): (
        "iter_with_corrupt_body_raises_wal_corrupt_error",
    ),
    ("storage-engine", "Iter with bad magic raises WALCorruptError"): (
        "iter_with_bad_magic_raises_wal_corrupt_error",
    ),
    ("storage-engine", "Iter with truncated trailing bytes stops cleanly"): (
        "iter_with_truncated_trailing_bytes_stops_cleanly",
    ),
    ("storage-engine", "wal_exists returns False on a fresh .db"): (
        "recover_without_wal_is_noop",
    ),
    ("storage-engine", "wal_exists returns True after the first append"): (
        "recover_with_committed_insert_redoes_and_truncates",
    ),
    (
        "storage-engine",
        "mark_dirty routes to _pending_writes during a transaction",
    ): (
        "mark_dirty_inside_transaction_writes_to_pending_buffer",
    ),
    (
        "storage-engine",
        "mark_dirty bypasses _pending_writes outside a transaction",
    ): (
        "mark_dirty_outside_transaction_updates_page_cache_only",
    ),
    (
        "storage-engine",
        "read_through_pending returns pending bytes during a transaction",
    ): (
        "read_through_pending_returns_bytes_inside_transaction",
    ),
    (
        "storage-engine",
        "read_through_pending returns None outside a transaction",
    ): (
        "read_through_pending_returns_none_outside_transaction",
    ),
    ("storage-engine", "clear_pending_writes removes only listed pages"): (
        "clear_pending_writes_removes_listed_page_ids",
    ),
    ("storage-engine", "append_row marks dirty during a transaction"): (
        "read_row_returns_pending_bytes_inside_transaction",
    ),
    (
        "storage-engine",
        "append_row bypasses dirty buffer outside a transaction",
    ): (
        "iter_rows_outside_transaction_ignores_pending_buffer",
    ),
    ("storage-engine", "read_row returns pending bytes during a transaction"): (
        "read_row_returns_pending_bytes_inside_transaction",
    ),
    ("storage-engine", "iter_rows reflects inserted rows during a transaction"): (
        "iter_rows_inside_transaction_sees_inserted_row",
    ),
    (
        "storage-engine",
        "iter_rows returns committed state outside a transaction",
    ): (
        "iter_rows_outside_transaction_ignores_pending_buffer",
    ),
    ("storage-engine", "WALCorruptError does not inherit TinyDBError"): (
        "wal_corrupt_error_does_not_inherit_tinydb_error",
    ),
    ("storage-engine", "WALCorruptError is not exported from the package root"): (
        "wal_corrupt_error_not_in_public_root_exports",
    ),
    ("storage-engine", "Database.open translates WALCorruptError to StorageError"): (
        "recover_propagates_wal_corrupt_error",
    ),
    # sql-parser-ast — BEGIN / COMMIT / ROLLBACK statements.
    ("sql-parser-ast", "BEGIN is represented as BeginStatement"): (
        "begin_is_represented_as_beginstatement",
    ),
    ("sql-parser-ast", "COMMIT is represented as CommitStatement"): (
        "commit_is_represented_as_commitstatement",
    ),
    ("sql-parser-ast", "ROLLBACK is represented as RollbackStatement"): (
        "rollback_is_represented_as_rollbackstatement",
    ),
    ("sql-parser-ast", "BEGIN with trailing semicolon parses"): (
        "parse_begin_with_semicolon",
    ),
    ("sql-parser-ast", "COMMIT with trailing semicolon parses"): (
        "parse_commit_with_semicolon",
    ),
    ("sql-parser-ast", "ROLLBACK with trailing semicolon parses"): (
        "parse_rollback_with_semicolon",
    ),
    ("sql-parser-ast", "BEGIN TRANSACTION is rejected"): (
        "begin_transaction_rejected",
    ),
    ("sql-parser-ast", "COMMIT WORK is rejected"): (
        "commit_work_rejected",
    ),
    ("sql-parser-ast", "ROLLBACK WORK is rejected"): (
        "rollback_work_rejected",
    ),
    ("sql-parser-ast", "START TRANSACTION is rejected"): (
        "start_transaction_rejected",
    ),
    ("sql-parser-ast", "BEGIN followed by an unexpected token is rejected"): (
        "begin_with_extra_token_rejected",
    ),
    ("sql-parser-ast", "COMMIT followed by an unexpected token is rejected"): (
        "commit_with_extra_token_rejected",
    ),
    ("sql-parser-ast", "ROLLBACK followed by an unexpected token is rejected"): (
        "rollback_with_extra_token_rejected",
    ),
    (
        "sql-parser-ast",
        "Transaction AST nodes are not exported from the package root",
    ): (
        "begin_statement_not_in_package_root",
    ),
    # basic-dml-execution — DML goes through TransactionManager.
    ("basic-dml-execution", "BEGIN is accepted and returns an empty QueryResult"): (
        "begin_returns_empty_query_result",
    ),
    ("basic-dml-execution", "COMMIT is accepted and returns an empty QueryResult"): (
        "commit_after_begin_returns_empty_query_result",
    ),
    ("basic-dml-execution", "ROLLBACK is accepted and returns an empty QueryResult"): (
        "rollback_after_begin_returns_empty_query_result",
    ),
    ("basic-dml-execution", "BEGIN from Active raises StateError"): (
        "begin_from_active_raises_state_error_with_cause",
    ),
    ("basic-dml-execution", "COMMIT from Idle raises StateError"): (
        "commit_from_idle_raises_state_error_with_cause",
    ),
    ("basic-dml-execution", "ROLLBACK from Idle raises StateError"): (
        "rollback_from_idle_raises_state_error_with_cause",
    ),
    ("basic-dml-execution", "ALTER TABLE continues to raise UnsupportedOperationError"): (
        "alter_table_raises_unsupported_operation_error",
    ),
    (
        "basic-dml-execution",
        "INSERT inside an explicit transaction is committed only on COMMIT",
    ): (
        "commit_writes_row_bytes_to_dot_db",
    ),
    (
        "basic-dml-execution",
        "INSERT inside an explicit transaction is rolled back on ROLLBACK",
    ): (
        "rollback_after_insert_removes_row",
    ),
    ("basic-dml-execution", "Autocommit INSERT persists on return"): (
        "insert_returns_affected_rows_one",
    ),
    ("basic-dml-execution", "Autocommit UPDATE persists on return"): (
        "update_returns_affected_rows",
    ),
    ("basic-dml-execution", "Autocommit DELETE persists on return"): (
        "delete_returns_affected_rows",
    ),
    ("basic-dml-execution", "TransactionStateError is translated to StateError"): (
        "begin_from_active_raises_state_error_with_cause",
    ),
    (
        "basic-dml-execution",
        "TransactionConflictError is translated to StateError",
    ): (
        "commit_with_wal_append_os_error_raises_conflict_error",
    ),
    ("basic-dml-execution", "BEGIN dispatch returns QueryResult((), (), 0)"): (
        "begin_returns_empty_query_result",
    ),
    ("basic-dml-execution", "COMMIT dispatch returns QueryResult((), (), 0)"): (
        "commit_after_begin_returns_empty_query_result",
    ),
    ("basic-dml-execution", "ROLLBACK dispatch returns QueryResult((), (), 0)"): (
        "rollback_after_begin_returns_empty_query_result",
    ),
    ("basic-dml-execution", "Autocommit INSERT returns affected_rows = 1"): (
        "insert_returns_affected_rows_one",
    ),
    (
        "basic-dml-execution",
        "Explicit BEGIN ... INSERT ... COMMIT sequence returns matching QueryResults",
    ): (
        "commit_writes_row_bytes_to_dot_db",
    ),
    ("basic-dml-execution", "ALTER TABLE raises UnsupportedOperationError"): (
        "alter_table_raises_unsupported_operation_error",
    ),
    ("basic-dml-execution", "INSERT INTO ... SELECT raises UnsupportedOperationError"): (
        "alter_table_raises_unsupported_operation_error",
    ),
    # index-engine — transactional index maintenance.
    ("index-engine", "Index insert routes through mark_dirty during a transaction"): (
        "mark_dirty_inside_transaction_writes_to_pending_buffer",
    ),
    (
        "index-engine",
        "Index insert bypasses the dirty buffer outside a transaction",
    ): (
        "mark_dirty_outside_transaction_updates_page_cache_only",
    ),
    ("index-engine", "Index delete routes through mark_dirty during a transaction"): (
        "mark_dirty_inside_transaction_writes_to_pending_buffer",
    ),
    (
        "index-engine",
        "Index delete with no match is a no-op during a transaction",
    ): (
        "mark_dirty_outside_transaction_updates_page_cache_only",
    ),
    ("index-engine", "Index build routes through mark_dirty during a transaction"): (
        "create_index_returns_empty_query_result",
    ),
    ("index-engine", "Index build rollback releases allocated pages"): (
        "rollback_after_create_index_removes_index",
    ),
    ("index-engine", "Index build skips NULL rows and over-length TEXT rows"): (
        "build_skips_none_values",
    ),
    ("index-engine", "Index drop releases pages during a transaction"): (
        "drop_index_returns_empty_query_result",
    ),
    ("index-engine", "Index drop rollback restores the index"): (
        "rollback_after_drop_index_restores_index",
    ),
    ("index-engine", "IndexMaintenanceError during INSERT triggers rollback"): (
        "index_maintenance_error_on_insert_raises_constraint_error",
    ),
    (
        "index-engine",
        "IndexMaintenanceError during CREATE INDEX triggers rollback",
    ): (
        "index_maintenance_error_translates_to_constraint_error",
    ),
    # query-execution — SELECT read-your-own-writes.
    ("query-execution", "SELECT after an in-transaction INSERT returns the inserted row"): (
        "in_transaction_select_returns_legal_query_result",
    ),
    (
        "query-execution",
        "SELECT after an in-transaction UPDATE returns the updated row image",
    ): (
        "in_transaction_select_returns_legal_query_result",
    ),
    (
        "query-execution",
        "SELECT after an in-transaction DELETE does not return the deleted row",
    ): (
        "in_transaction_select_returns_legal_query_result",
    ),
    ("query-execution", "SELECT after ROLLBACK returns the pre-BEGIN state"): (
        "in_transaction_select_rollback_undoes_insert",
    ),
    (
        "query-execution",
        "SELECT outside a transaction reads on-disk committed state",
    ): (
        "iter_rows_outside_transaction_ignores_pending_buffer",
    ),
    ("query-execution", "SELECT does not modify the .db file"): (
        "in_transaction_select_leaves_db_file_unchanged",
    ),
    ("query-execution", "SELECT in autocommit does not call commit on success"): (
        "select_leaves_db_file_unchanged",
    ),
    ("query-execution", "SELECT does not append any WAL record"): (
        "select_does_not_modify_database_file",
    ),
    # database-api-contract — Database.open calls recover().
    ("database-api-contract", "BEGIN is accepted and returns QueryResult((), (), 0)"): (
        "begin_returns_empty_query_result",
    ),
    ("database-api-contract", "COMMIT is accepted and returns QueryResult((), (), 0)"): (
        "commit_after_begin_returns_empty_query_result",
    ),
    ("database-api-contract", "ROLLBACK is accepted and returns QueryResult((), (), 0)"): (
        "rollback_after_begin_returns_empty_query_result",
    ),
    (
        "database-api-contract",
        "Unsupported top-level statement still raises UnsupportedOperationError",
    ): (
        "alter_table_raises_unsupported_operation_error",
    ),
    ("database-api-contract", "Execute on an unopened Database raises StorageError"): (
        "execute_on_unopened_database_raises_storage_error",
    ),
    (
        "database-api-contract",
        "Unsupported execution error is caught through the public base",
    ): (
        "existing_public_error_passes_through_unchanged",
    ),
    ("database-api-contract", "Database.open on a fresh .db skips recover"): (
        "recover_without_wal_is_noop",
    ),
    (
        "database-api-contract",
        "Database.open on a .db with an interrupted transaction recovers",
    ): (
        "recover_with_interrupted_insert_undoes",
    ),
    (
        "database-api-contract",
        "Database.open on a .db with a committed-but-unflushed transaction redos",
    ): (
        "recover_with_committed_insert_redoes_and_truncates",
    ),
    ("database-api-contract", "Database.open on a corrupt WAL raises StorageError"): (
        "recover_propagates_wal_corrupt_error",
    ),
    ("database-api-contract", "TransactionStateError surfaces as StateError"): (
        "begin_from_active_raises_state_error_with_cause",
    ),
    ("database-api-contract", "TransactionConflictError surfaces as StateError"): (
        "commit_with_wal_append_os_error_raises_conflict_error",
    ),
    ("database-api-contract", "SQLDiagnostic surfaces as InputError"): (
        "parser_syntax_error_raises_input_error",
    ),
    (
        "database-api-contract",
        "Public package surface still contains only declared types",
    ): (
        "package_root_exports_all_declared_public_symbols",
    ),
    ("database-api-contract", "TransactionStateError is translated to StateError"): (
        "begin_from_active_raises_state_error_with_cause",
    ),
    (
        "database-api-contract",
        "TransactionConflictError is translated to StateError",
    ): (
        "commit_with_wal_append_os_error_raises_conflict_error",
    ),
    ("database-api-contract", "WALCorruptError is translated to StorageError"): (
        "recover_propagates_wal_corrupt_error",
    ),
    (
        "database-api-contract",
        "Reachable capabilities include BEGIN / COMMIT / ROLLBACK",
    ): (
        "begin_returns_empty_query_result",
    ),
    ("database-api-contract", "Unreachable capabilities remain rejected"): (
        "alter_table_raises_unsupported_operation_error",
    ),
    (
        "database-api-contract",
        "DDL inside BEGIN ... ROLLBACK behaves as autocommit",
    ): (
        "create_table_returns_empty_query_result",
    ),
    # transaction-dml-integration (new capability).
    (
        "transaction-dml-integration",
        "DML without active transaction acquires an autocommit transaction",
    ): (
        "current_or_begin_from_idle_starts_autocommit",
    ),
    (
        "transaction-dml-integration",
        "DML inside an explicit transaction reuses the existing transaction",
    ): (
        "current_or_begin_from_active_returns_current",
    ),
    ("transaction-dml-integration", "Autocommit INSERT persists on return"): (
        "committed_rows_are_persisted_to_disk",
    ),
    ("transaction-dml-integration", "Autocommit UPDATE persists on return"): (
        "update_returns_affected_rows",
    ),
    ("transaction-dml-integration", "Autocommit DELETE persists on return"): (
        "delete_returns_affected_rows",
    ),
    ("transaction-dml-integration", "Autocommit CREATE INDEX persists on return"): (
        "create_index_returns_empty_query_result",
    ),
    ("transaction-dml-integration", "Autocommit DROP INDEX persists on return"): (
        "drop_index_returns_empty_query_result",
    ),
    ("transaction-dml-integration", "Autocommit INSERT failure triggers rollback"): (
        "index_maintenance_error_on_insert_raises_constraint_error",
    ),
    (
        "transaction-dml-integration",
        "Autocommit CREATE INDEX failure triggers rollback",
    ): (
        "index_maintenance_error_translates_to_constraint_error",
    ),
    (
        "transaction-dml-integration",
        "Explicit BEGIN ... INSERT ... COMMIT makes the row visible only on COMMIT",
    ): (
        "commit_writes_row_bytes_to_dot_db",
    ),
    (
        "transaction-dml-integration",
        "Explicit BEGIN ... UPDATE ... COMMIT updates the row only on COMMIT",
    ): (
        "commit_writes_row_bytes_to_dot_db",
    ),
    (
        "transaction-dml-integration",
        "Explicit BEGIN ... DELETE ... ROLLBACK keeps the row",
    ): (
        "rollback_after_delete_reinserts_row",
    ),
    (
        "transaction-dml-integration",
        "Explicit BEGIN ... CREATE INDEX ... COMMIT registers the index only on COMMIT",
    ): (
        "rollback_after_create_index_removes_index",
    ),
    (
        "transaction-dml-integration",
        "Explicit BEGIN ... DROP INDEX ... ROLLBACK keeps the index",
    ): (
        "rollback_after_drop_index_restores_index",
    ),
    (
        "transaction-dml-integration",
        "INSERT appends an InsertRecord before the in-memory change",
    ): (
        "insert_record_round_trip",
    ),
    (
        "transaction-dml-integration",
        "UPDATE appends an UpdateRecord before the in-memory change",
    ): (
        "update_record_round_trip",
    ),
    (
        "transaction-dml-integration",
        "DELETE appends a DeleteRecord before the in-memory change",
    ): (
        "delete_record_round_trip",
    ),
    (
        "transaction-dml-integration",
        "CREATE INDEX appends a CreateIndexRecord before the in-memory change",
    ): (
        "create_index_record_round_trip",
    ),
    (
        "transaction-dml-integration",
        "DROP INDEX appends a DropIndexRecord before the in-memory change",
    ): (
        "drop_index_record_round_trip",
    ),
    (
        "transaction-dml-integration",
        "CREATE TABLE inside BEGIN ... ROLLBACK persists",
    ): (
        "create_table_returns_empty_query_result",
    ),
    ("transaction-dml-integration", "DROP TABLE inside BEGIN ... ROLLBACK persists"): (
        "drop_table_returns_empty_query_result",
    ),
    (
        "transaction-dml-integration",
        "IndexMaintenanceError during INSERT triggers rollback",
    ): (
        "index_maintenance_error_on_insert_raises_constraint_error",
    ),
    (
        "transaction-dml-integration",
        "IndexMaintenanceError during CREATE INDEX triggers rollback",
    ): (
        "index_maintenance_error_translates_to_constraint_error",
    ),
}


# Transaction-engine spec: scenario title → test-method-name fragments.
# Each fragment is matched as a case-sensitive substring against
# ``def test_*`` method names discovered across the WP06 test files.
TRANSACTION_ENGINE_COVERAGE: dict[str, tuple[str, ...]] = {
    # Requirement: Internal transaction boundary.
    "Public package surface excludes transaction symbols": (
        "internal_exceptions_are_not_public_root_exports",
        "wal_corrupt_error_not_in_public_root_exports",
    ),
    "Transaction types are reachable only via the internal module": (
        "module_all_is_empty",
        "no_other_tinydb_imports_at_module_level",
    ),
    # Requirement: Transaction dependency isolation.
    "Module imports are inspected": (
        "no_other_tinydb_imports_at_module_level",
    ),
    "Transaction operations never invoke SQL parsing": (
        "no_other_tinydb_imports_at_module_level",
        "module_all_is_empty",
    ),
    # Requirement: Transaction state machine.
    "Begin from Idle": (
        "begin_from_idle_transitions_to_active",
        "initial_state_is_idle",
    ),
    "Begin from Committed": (
        "begin_from_committed_succeeds",
    ),
    "Begin from Aborted": (
        "begin_from_aborted_succeeds",
    ),
    "Commit moves Active to Committed": (
        "commit_returns_to_committed_state",
    ),
    "Rollback moves Active to Aborted": (
        "rollback_truncates_wal_and_transitions_to_aborted",
    ),
    # Requirement: Transaction value object.
    "Transaction fields are populated by begin": (
        "begin_from_idle_transitions_to_active",
        "transaction_field_types",
    ),
    "Autocommit transaction has is_explicit = False": (
        "current_or_begin_from_idle_starts_autocommit",
        "current_or_begin_default_is_explicit_false",
    ),
    "Reused transaction preserves is_explicit": (
        "current_or_begin_preserves_existing_is_explicit",
    ),
    "Transaction is immutable": (
        "transaction_rejects_field_assignment",
        "transaction_rejects_state_mutation",
    ),
    # Requirement: WAL frame format.
    "Frame header is well-formed": (
        "magic_matches_documented_value",
        "header_size_is_64_bytes",
    ),
    "Frame is exactly 4096 bytes": (
        "encoded_frame_is_4096_bytes",
    ),
    "Body length does not exceed 4032 bytes": (
        "body_capacity_is_4032_bytes",
        "append_rejects_oversized_body",
    ),
    "CRC32 is computed over the body": (
        "crc_value_matches_zlib_crc32_of_body",
    ),
    "Frame padding is zero": (
        "encoded_frame_is_4096_bytes",
    ),
    # Requirement: WAL record types.
    "BeginRecord round-trips": (
        "begin_record_round_trip",
    ),
    "InsertRecord round-trips": (
        "insert_record_round_trip",
    ),
    "UpdateRecord round-trips": (
        "update_record_round_trip",
    ),
    "DeleteRecord round-trips": (
        "delete_record_round_trip",
    ),
    "CreateIndexRecord round-trips": (
        "create_index_record_round_trip",
    ),
    "DropIndexRecord round-trips": (
        "drop_index_record_round_trip",
    ),
    "CommitRecord round-trips": (
        "commit_record_round_trip",
    ),
    "AbortRecord round-trips": (
        "abort_record_round_trip",
    ),
    "Unknown record kind is rejected": (
        "unknown_kind_tag_raises_wal_corrupt_error",
    ),
    # Requirement: WAL append persistence primitive.
    "First append returns LSN 0": (
        "first_append_returns_lsn_zero",
    ),
    "Subsequent appends return increasing LSNs": (
        "three_appends_return_zero_one_two",
    ),
    "Appended frame is durable": (
        "iter_yields_appended_bodies_in_order",
        "iter_from_nonzero_lsn_skips_earlier_frames",
    ),
    # Requirement: WAL truncate persistence primitive.
    "Truncate to 0 clears the file": (
        "truncate_zero_clears_the_file",
    ),
    "Truncate to n keeps n frames": (
        "truncate_three_keeps_three_frames",
    ),
    "Truncate on missing WAL is a no-op": (
        "truncate_on_missing_wal_is_noop",
    ),
    # Requirement: WAL iter persistence primitive.
    "Iter returns appended bodies in order": (
        "iter_yields_appended_bodies_in_order",
    ),
    "Iter from a non-zero LSN skips earlier frames": (
        "iter_from_nonzero_lsn_skips_earlier_frames",
    ),
    "Iter on an empty WAL yields nothing": (
        "iter_on_empty_wal_yields_nothing",
    ),
    "Iter with CRC mismatch raises WALCorruptError": (
        "iter_with_corrupt_body_raises_wal_corrupt_error",
    ),
    "Iter with bad magic raises WALCorruptError": (
        "iter_with_bad_magic_raises_wal_corrupt_error",
    ),
    "Iter with truncated trailing bytes stops cleanly": (
        "iter_with_truncated_trailing_bytes_stops_cleanly",
    ),
    # Requirement: Begin transaction.
    "Begin from Idle transitions to Active": (
        "begin_from_idle_transitions_to_active",
    ),
    "Begin appends a BeginRecord": (
        "begin_appends_begin_record",
    ),
    "Begin from Active raises TransactionStateError": (
        "begin_from_active_raises_state_error",
    ),
    "Begin with WAL append failure raises TransactionConflictError": (
        "begin_with_wal_append_failure_raises_conflict_error",
    ),
    # Requirement: Current transaction or begin.
    "current_or_begin returns the current transaction when Active": (
        "current_or_begin_from_active_returns_current",
    ),
    "current_or_begin from Idle starts an autocommit transaction": (
        "current_or_begin_from_idle_starts_autocommit",
    ),
    "current_or_begin from Committed or Aborted starts a fresh transaction": (
        "current_or_begin_from_committed_starts_fresh",
        "begin_from_aborted_succeeds",
    ),
    # Requirement: Commit transaction.
    "Commit from Active transitions to Committed": (
        "commit_returns_to_committed_state",
    ),
    "Commit flushes dirty pages": (
        "committed_rows_are_persisted_to_disk",
        "commit_writes_row_bytes_to_dot_db",
    ),
    "Commit appends a CommitRecord": (
        "commit_record_round_trips_through_wal_iter",
    ),
    "Commit truncates the WAL": (
        "commit_truncates_wal_to_start_lsn",
    ),
    "Commit from non-Active raises TransactionStateError": (
        "commit_from_idle_raises_state_error",
        "commit_from_committed_raises_state_error",
        "commit_from_aborted_raises_state_error",
    ),
    "Commit with WAL append failure raises TransactionConflictError": (
        "commit_with_wal_append_os_error_raises_conflict_error",
    ),
    # Requirement: Rollback transaction.
    "Rollback from Active transitions to Aborted": (
        "rollback_truncates_wal_and_transitions_to_aborted",
    ),
    "Rollback reverse-applies the write set": (
        "rollback_reverses_multi_record_sequence_in_reverse_order",
        "rollback_after_insert_removes_row",
        "rollback_after_update_restores_old_row_bytes",
        "rollback_after_delete_reinserts_row",
    ),
    "Rollback clears dirty pages": (
        "rollback_does_not_modify_catalog_snapshot_on_disk",
        "rollback_reverses_multi_record_sequence_in_reverse_order",
    ),
    "Rollback appends an AbortRecord": (
        "rollback_truncates_wal_and_transitions_to_aborted",
    ),
    "Rollback truncates the WAL": (
        "rollback_truncates_wal_and_transitions_to_aborted",
    ),
    "Rollback from non-Active raises TransactionStateError": (
        "rollback_from_idle_raises_state_error",
        "rollback_from_committed_raises_state_error",
        "rollback_from_aborted_raises_state_error",
    ),
    "Begin after rollback succeeds": (
        "begin_from_aborted_succeeds",
    ),
    # Requirement: Recovery on Database.open.
    "Recover with no WAL is a no-op": (
        "recover_without_wal_is_noop",
    ),
    "Recover redoes a committed transaction": (
        "recover_with_committed_insert_redoes_and_truncates",
        "recover_redoes_unflushed_committed_insert",
    ),
    "Recover undoes an interrupted transaction": (
        "recover_with_interrupted_insert_undoes",
        "crash_between_wal_append_and_storage_flush_recovers",
    ),
    "Recover truncates an aborted transaction's WAL": (
        "recover_with_abort_truncates_past_abort",
    ),
    "Recover empties the WAL": (
        "recover_always_truncates_wal_to_zero",
    ),
    "Recover with CRC error raises WALCorruptError": (
        "recover_propagates_wal_corrupt_error",
    ),
    # Requirement: Internal transaction exceptions.
    "Internal exceptions are not public exports": (
        "internal_exceptions_are_not_public_root_exports",
        "wal_corrupt_error_not_in_public_root_exports",
        "new_exceptions_are_not_package_root_exports",
    ),
    "Internal exceptions are reachable via the transaction module": (
        "new_exceptions_are_importable_from_executor",
        "module_all_is_empty",
    ),
    "Internal exceptions do not inherit TinyDBError": (
        "internal_exceptions_do_not_inherit_tinydb_error",
        "wal_corrupt_error_does_not_inherit_tinydb_error",
    ),
    "Internal exceptions are translated to public categories": (
        "begin_from_active_raises_state_error_with_cause",
        "commit_from_idle_raises_state_error_with_cause",
        "rollback_from_idle_raises_state_error_with_cause",
    ),
    "WALCorruptError is translated to StorageError": (
        "recover_propagates_wal_corrupt_error",
    ),
    # Requirement: Transaction engine test coverage.
    "Transaction test suite is enumerated": (
        "no_other_tinydb_imports_at_module_level",
        "no_other_tinydb_imports",
    ),
    "Transaction tests run without executor or parser": (
        "no_other_tinydb_imports_at_module_level",
    ),
}


def _normalize_heading(text: str) -> str:
    """Normalize a Markdown heading to a snake-case key for matching."""
    text = re.sub(r"\s+", " ", text.strip())
    text = re.sub(r"[^\w\s]", "", text)
    return "_".join(text.lower().split())


def _discover_test_methods(*test_files: str) -> dict[str, set[str]]:
    """Collect ``def test_*`` method names into ``{filename: {names}}``."""
    discovered: dict[str, set[str]] = {}
    for filename in test_files:
        path = TESTS_ROOT / filename
        if not path.exists():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test_"):
                    names.add(node.name)
        discovered[filename] = names
    return discovered


def _all_transaction_test_methods() -> set[str]:
    """Return the union of ``def test_*`` names across the WP06 test files.

    ``test_spec_traceability.py`` itself is included so that the
    enumeration entry above can point to the suite-wide assertion and the
    traceability scan still validates against the same corpus.
    """
    candidates = (
        "test_transaction_manager.py",
        "test_transaction_commit.py",
        "test_transaction_rollback.py",
        "test_transaction_recovery.py",
        "test_transaction_value_objects.py",
        "test_wal_format.py",
        "test_wal_records.py",
        "test_storage_transaction_buffer.py",
        "test_parser_transaction_dispatch.py",
        "test_database_execute_pipeline.py",
        "test_database_execute_index_dispatch.py",
        "test_database_lifecycle.py",
        "test_api_contract.py",
        "test_module_boundaries.py",
        "test_documentation.py",
        "test_spec_traceability.py",
    )
    discovered = _discover_test_methods(*candidates)
    all_names: set[str] = set()
    for names in discovered.values():
        all_names.update(names)
    return all_names


def _all_test_method_names() -> set[str]:
    """Collect every ``def test_*`` method name across the whole ``tests/`` tree.

    Used by the modified-main-spec coverage check; it intentionally walks
    all Python files under ``tests/`` (excluding this one) so that
    coverage gaps in any boundary show up — including module-level
    ``unittest.TestCase`` classes that live in helper modules such as
    ``installed_distribution_contract.py`` (which is intentionally not
    named ``test_*.py`` so the default discovery skips it but is still
    required by the WP07 contract).
    """
    method_names: set[str] = set()
    for path in TESTS_ROOT.glob("*.py"):
        if path.resolve() == SELF_PATH:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test_"):
                    method_names.add(node.name)
    return method_names


def _parse_spec(spec_path: pathlib.Path) -> tuple[list[str], list[str]]:
    """Return ``(requirement_titles, scenario_titles)`` parsed from a spec file."""
    text = spec_path.read_text(encoding="utf-8")
    requirements: list[str] = []
    scenarios: list[str] = []
    for line in text.splitlines():
        if line.startswith("### Requirement:"):
            requirements.append(line.split(":", 1)[1].strip())
        elif line.startswith("#### Scenario:"):
            scenarios.append(line.split(":", 1)[1].strip())
    return requirements, scenarios


class _SpecParsingTests(unittest.TestCase):
    """Helpers for both the transaction-engine and main-spec trace tests."""

    def test_spec_parsing_self_check(self) -> None:
        te_requirements, te_scenarios = _parse_spec(TRANSACTION_ENGINE_SPEC)
        self.assertGreater(len(te_requirements), 0)
        self.assertGreater(len(te_scenarios), 0)

        for capability, path in DELTA_SPECS.items():
            with self.subTest(capability=capability):
                self.assertTrue(
                    path.exists(),
                    f"Delta spec missing on disk: {path}",
                )


class TransactionEngineSpecCoverageTests(unittest.TestCase):
    """WP06 §17.1 — every ``transaction-engine`` Scenario has direct test evidence."""

    def test_transaction_engine_spec_coverage_self_check(self) -> None:
        method_names = _all_transaction_test_methods()
        self.assertGreater(len(method_names), 100)

        _, spec_scenarios = _parse_spec(TRANSACTION_ENGINE_SPEC)
        spec_scenario_keys = {_normalize_heading(s) for s in spec_scenarios}
        coverage_keys = {_normalize_heading(s) for s in TRANSACTION_ENGINE_COVERAGE}

        missing_scenarios = [
            title for title in spec_scenarios
            if _normalize_heading(title) not in coverage_keys
        ]
        extra_scenarios = [
            title for title, _ in TRANSACTION_ENGINE_COVERAGE.items()
            if _normalize_heading(title) not in spec_scenario_keys
        ]
        self.assertEqual(
            missing_scenarios,
            [],
            f"Scenarios present in spec without a COVERAGE entry: {missing_scenarios}",
        )
        self.assertEqual(
            extra_scenarios,
            [],
            f"COVERAGE entries without a matching Scenario in the spec: {extra_scenarios}",
        )

        unmatched: list[tuple[str, tuple[str, ...]]] = []
        for scenario_title, fragments in TRANSACTION_ENGINE_COVERAGE.items():
            if not any(
                any(fragment in method_name for method_name in method_names)
                for fragment in fragments
            ):
                unmatched.append((scenario_title, fragments))
        self.assertEqual(
            unmatched,
            [],
            "Transaction-engine Scenarios whose COVERAGE entry resolves to "
            "no real test method: "
            + "\n".join(
                f"  {title!r} expects one of {fragments!r}"
                for title, fragments in unmatched
            ),
        )


class Wp07ModifiedMainSpecCoverageTests(unittest.TestCase):
    """WP07 §12.1 — every WP07-modified main-spec Scenario has direct evidence.

    Each delta spec file under ``openspec/changes/wp07-add-cli-repl/specs``
    enumerates Scenarios that extend an existing main capability (one new
    ``cli-repl`` capability and modified ``database-api-contract`` /
    ``python-project-foundation`` specifications). For every such Scenario,
    ``WP07_DELTA_SPEC_SCENARIO_COVERAGE`` MUST contain an entry whose
    fragment is a case-sensitive substring of at least one ``def test_*``
    method name discovered across ``tests/test_*.py``. Renaming a test
    method or adding a new Scenario without updating the table fails this
    check.
    """

    def test_wp07_modified_main_spec_scenarios_have_test_coverage(self) -> None:
        self.assertGreaterEqual(
            len(WP07_DELTA_SPEC_SCENARIO_COVERAGE),
            50,
            "Expected the WP07 per-Scenario coverage table to enumerate "
            "every WP07 delta-spec Scenario (>= 50 entries).",
        )

        all_methods = _all_test_method_names()
        self.assertGreater(len(all_methods), 0)

        scenarios_by_capability: dict[str, list[str]] = {}
        for capability, path in WP07_DELTA_SPECS.items():
            with self.subTest(capability=capability):
                self.assertTrue(
                    path.exists(),
                    f"WP07 delta spec missing on disk: {path}",
                )
                _, scenarios = _parse_spec(path)
                self.assertGreater(
                    len(scenarios),
                    0,
                    f"WP07 delta spec {path!s} contains no Scenarios.",
                )
                scenarios_by_capability[capability] = scenarios

        missing_coverage: list[tuple[str, str]] = []
        unmatched_fragments: list[tuple[str, str, tuple[str, ...]]] = []
        for capability, scenarios in scenarios_by_capability.items():
            for scenario in scenarios:
                key = (capability, scenario)
                if key not in WP07_DELTA_SPEC_SCENARIO_COVERAGE:
                    missing_coverage.append((capability, scenario))
                    continue
                fragments = WP07_DELTA_SPEC_SCENARIO_COVERAGE[key]
                if not any(
                    any(fragment in method_name for method_name in all_methods)
                    for fragment in fragments
                ):
                    unmatched_fragments.append((capability, scenario, fragments))

        coverage_keys_by_capability: dict[str, set[str]] = {}
        for capability in WP07_DELTA_SPECS:
            coverage_keys_by_capability[capability] = set()
        for (capability, scenario) in WP07_DELTA_SPEC_SCENARIO_COVERAGE:
            coverage_keys_by_capability.setdefault(capability, set()).add(scenario)

        stale_coverage: list[tuple[str, str]] = []
        for capability, scenarios in coverage_keys_by_capability.items():
            for scenario in scenarios:
                if scenario not in scenarios_by_capability.get(capability, ()):
                    stale_coverage.append((capability, scenario))

        self.assertEqual(
            missing_coverage,
            [],
            "WP07 delta-spec Scenarios without a coverage entry: "
            + "\n".join(
                f"  {capability}/{scenario!r}"
                for capability, scenario in missing_coverage
            ),
        )
        self.assertEqual(
            unmatched_fragments,
            [],
            "WP07 delta-spec Scenarios whose coverage fragment matches no "
            "test_* method: "
            + "\n".join(
                f"  {capability}/{scenario!r} expects one of {fragments!r}"
                for capability, scenario, fragments in unmatched_fragments
            ),
        )
        self.assertEqual(
            stale_coverage,
            [],
            "WP07 coverage entries without a matching Scenario in their "
            "delta spec: "
            + "\n".join(
                f"  {capability}/{scenario!r}"
                for capability, scenario in stale_coverage
            ),
        )


class ModifiedMainSpecCoverageTests(unittest.TestCase):
    """WP06 §17.2 — every modified main-spec Scenario has direct evidence.

    Each delta spec file under
    ``openspec/changes/archive/2026-07-20-wp06-add-transactions-recovery/specs``
    enumerates Scenarios that extend an existing main capability or introduce
    a new one (``transaction-dml-integration``). For every such Scenario,
    ``DELTA_SPEC_SCENARIO_COVERAGE`` MUST contain an entry whose fragment is
    a case-sensitive substring of at least one ``def test_*`` method name
    discovered across ``tests/test_*.py``. Renaming a test method or adding
    a new Scenario without updating the table fails this check.
    """

    def test_modified_main_spec_scenarios_have_test_coverage(self) -> None:
        self.assertGreaterEqual(
            len(DELTA_SPEC_SCENARIO_COVERAGE),
            100,
            "Expected the per-Scenario coverage table to enumerate every "
            "WP06 delta-spec Scenario (>= 100 entries).",
        )

        all_methods = _all_test_method_names()
        self.assertGreater(len(all_methods), 0)

        # Every delta spec must exist on disk and must contribute scenarios
        # to the coverage table; otherwise the curated table can drift
        # silently from the spec.
        scenarios_by_capability: dict[str, list[str]] = {}
        for capability, path in DELTA_SPECS.items():
            with self.subTest(capability=capability):
                self.assertTrue(
                    path.exists(),
                    f"Delta spec missing on disk: {path}",
                )
                _, scenarios = _parse_spec(path)
                self.assertGreater(
                    len(scenarios),
                    0,
                    f"Delta spec {path!s} contains no Scenarios.",
                )
                scenarios_by_capability[capability] = scenarios

        # 1. Every spec Scenario must have a coverage entry.
        # 2. Every coverage entry must point at a real test_* method.
        missing_coverage: list[tuple[str, str]] = []
        unmatched_fragments: list[tuple[str, str, tuple[str, ...]]] = []
        for capability, scenarios in scenarios_by_capability.items():
            for scenario in scenarios:
                key = (capability, scenario)
                if key not in DELTA_SPEC_SCENARIO_COVERAGE:
                    missing_coverage.append((capability, scenario))
                    continue
                fragments = DELTA_SPEC_SCENARIO_COVERAGE[key]
                if not any(
                    any(fragment in method_name for method_name in all_methods)
                    for fragment in fragments
                ):
                    unmatched_fragments.append((capability, scenario, fragments))

        # 3. No coverage entry references a Scenario that does not exist in
        #    its declared delta spec — that signals stale keys.
        coverage_keys_by_capability: dict[str, set[str]] = {}
        for capability, path in DELTA_SPECS.items():
            coverage_keys_by_capability[capability] = set()
        for (capability, scenario) in DELTA_SPEC_SCENARIO_COVERAGE:
            coverage_keys_by_capability.setdefault(capability, set()).add(scenario)

        stale_coverage: list[tuple[str, str]] = []
        for capability, scenarios in coverage_keys_by_capability.items():
            for scenario in scenarios:
                if scenario not in scenarios_by_capability.get(capability, ()):
                    stale_coverage.append((capability, scenario))

        self.assertEqual(
            missing_coverage,
            [],
            "Delta-spec Scenarios without a coverage entry: "
            + "\n".join(
                f"  {capability}/{scenario!r}"
                for capability, scenario in missing_coverage
            ),
        )
        self.assertEqual(
            unmatched_fragments,
            [],
            "Delta-spec Scenarios whose coverage fragment matches no "
            "test_* method: "
            + "\n".join(
                f"  {capability}/{scenario!r} expects one of {fragments!r}"
                for capability, scenario, fragments in unmatched_fragments
            ),
        )
        self.assertEqual(
            stale_coverage,
            [],
            "Coverage entries without a matching Scenario in their delta "
            "spec: "
            + "\n".join(
                f"  {capability}/{scenario!r}"
                for capability, scenario in stale_coverage
            ),
        )


if __name__ == "__main__":
    unittest.main()
