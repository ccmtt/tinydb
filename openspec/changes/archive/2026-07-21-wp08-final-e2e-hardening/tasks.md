## 1. Shared end-to-end harness

- [x] 1.1 Add a shared test helper (e.g. `tests/e2e_support.py`) that creates an isolated temporary directory + `.db` path per test and cleans it up; it imports only `tinydb` package root symbols and the Python standard library.
- [x] 1.2 Add a helper in the same module that runs `python -m tinydb` via `subprocess` using `sys.executable`, feeding SQL on stdin (`--sql -`) and returning `(stdout, stderr, returncode)`; no import of `tinydb.cli`.
- [x] 1.3 Add a helper that reads/copies/truncates/corrupts the on-disk `<db_path>.wal` bytes (flip frame-header/CRC bytes) for black-box crash simulation; document that this is external-observer file I/O only.

## 2. Public-surface import boundary (Requirement: End-to-end tests drive only the public surface)

- [x] 2.1 Write `tests/test_end_to_end_boundary.py::test_e2e_modules_import_only_public_root` that parses the import statements of every `tests/test_end_to_end_*.py` module and asserts each imports only `tinydb` (root public symbols) + stdlib, and none import `tinydb.parser/catalog/storage/executor/index/transaction/database/cli`.
- [x] 2.2 Run the test; if any e2e module violates the boundary, refactor that module to use only the public root + subprocess CLI until it passes. Check the box only after it passes.

## 3. Persistence round-trip (Requirement: Data, schema, and indexes survive a reopen)

- [x] 3.1 Write `tests/test_end_to_end_persistence.py::test_rows_and_schema_survive_reopen`: open, create table, insert rows, `close()`; reopen; assert `SELECT *` returns identical columns and rows in the same order.
- [x] 3.2 Add `test_index_usable_after_reopen`: create index + insert, close, reopen; assert equality `WHERE` and range `WHERE` on the indexed column return correct rows.
- [x] 3.3 Run the module; if it exposes a defect, fix it inside the owning internal boundary without changing any public contract. Check boxes only after tests pass.

## 4. Crash-before-commit recovery (Requirement: Crash before commit leaves a consistent database)

- [x] 4.1 Write `tests/test_end_to_end_recovery.py::test_abandoned_uncommitted_transaction_is_undone`: open, first `CREATE TABLE` via autocommit (durably persisted), then `BEGIN` + `INSERT`(s), abandon the `Database` handle without `close()`; reopen the same file; assert the table still exists, the abandoned rows are absent, and the DB reflects the pre-`BEGIN` snapshot.
- [x] 4.2 Add a boundary-assumption check that abandoning the handle performs no implicit flush (i.e. `Database` exposes no `__del__`-driven persistence), so the simulation is valid; keep it as an explicit assertion/comment in the test.
- [x] 4.3 Run the module; fix any defect inside the owning boundary without touching public contracts. Check boxes only after tests pass.

## 5. Corrupt WAL → StorageError (Requirement: Corrupt WAL is reported as a public StorageError)

- [x] 5.1 Add `tests/test_end_to_end_recovery.py::test_corrupt_wal_surfaces_storage_error`: produce a valid non-empty `<db_path>.wal` by running an uncommitted (abandoned-handle) `BEGIN` + `INSERT` so WAL frames are fsync'd to disk, corrupt its frame-header/CRC bytes, then call `Database.open()`; assert a public `StorageError` is raised with a non-`None` `__cause__`.
- [x] 5.2 Run the test; confirm the public error type and `__cause__` preservation match the documented `WALCorruptError → StorageError` translation. Check the box only after it passes.

## 6. Index / full-scan parity (Requirement: Index and full-scan paths return identical results)

- [x] 6.1 Write `tests/test_end_to_end_index_parity.py::test_equality_and_range_parity_before_and_after_index`: capture equality + closed/half-open/open range results with no index, `CREATE INDEX`, re-run; assert each post-index `QueryResult` equals the pre-index one in columns and row order.
- [x] 6.2 Add `test_non_eligible_predicate_falls_back_identically`: run a top-level `OR` (and a `<>`) predicate against an indexed column; assert the result equals the no-index result on the same data.
- [x] 6.3 Run the module; fix any parity defect inside the owning boundary without changing public contracts. Check boxes only after tests pass.

## 7. Scale and structural pressure (Requirement: Reads and writes remain correct beyond buffer-pool capacity)

- [x] 7.1 Write `tests/test_end_to_end_scale.py::test_large_dataset_forces_eviction_and_splits`: insert enough rows to exceed the 64-page buffer pool and force B-tree splits on an indexed column; assert a full-table `SELECT` returns the inserted row count (via `len(QueryResult.rows)`, since bare `COUNT(*)` without `GROUP BY` is intentionally rejected), equality/range lookups return correct rows, and a `WHERE`-scoped `UPDATE`/`DELETE` reports the correct affected count.
- [x] 7.2 Add `test_large_dataset_survives_reopen`: write the large set, `close()`, reopen; assert a full-table `SELECT` still returns the inserted row count (via `len(QueryResult.rows)`).
- [x] 7.3 Derive the row count from page capacity with margin (no hard-coded critical page count) and keep runtime to seconds. Run the module; fix any defect inside the owning boundary. Check boxes only after tests pass.

## 8. Transaction interleaving (Requirement: Autocommit and explicit transactions interleave correctly)

- [x] 8.1 Write `tests/test_end_to_end_transactions.py::test_rollback_after_autocommit_preserves_only_committed`: autocommit `INSERT`, then `BEGIN`/`INSERT`/`ROLLBACK`; assert the autocommit row remains and the rolled-back row is absent.
- [x] 8.2 Add `test_explicit_transaction_reads_own_writes_and_commits_durably`: `BEGIN` + DML + in-transaction `SELECT` observes uncommitted writes; after `COMMIT`, close, reopen, the writes persist.
- [x] 8.3 Run the module; fix any defect inside the owning boundary without changing public contracts. Check boxes only after tests pass.

## 9. Public error categories (Requirement: Public error categories are reachable end-to-end)

- [x] 9.1 Write `tests/test_end_to_end_error_categories.py::test_input_state_constraint_unsupported_via_execute`: assert invalid syntax → `InputError`; unknown-table statement → `StateError`; constraint violation → `ConstraintError`; `ALTER TABLE` → `UnsupportedOperationError`.
- [x] 9.2 Add `test_storage_category_via_corrupt_wal_preserves_cause`: reuse the corrupt-WAL helper; assert `Database.open` raises `StorageError` with non-`None` `__cause__`.
- [x] 9.3 Add an explicit comment/assertion documenting that `InternalError` end-to-end triggering is out of scope (no stable black-box trigger) and is covered by existing unit evidence. Run the module; check boxes only after tests pass.

## 10. CLI end-to-end via subprocess (Requirement: CLI drives the full stack end-to-end)

- [x] 10.1 Write `tests/test_end_to_end_cli.py::test_batch_over_stdin_renders_results_and_exits_zero`: invoke `python -m tinydb <db> --sql -` with a valid multi-statement script; assert exit code 0 and stdout contains the rendered `QueryResult` output.
- [x] 10.2 Add `test_error_category_maps_to_documented_exit_code`: invoke with a script whose first statement violates a constraint; assert exit code 2 and stderr contains the rendered public error.
- [x] 10.3 Run the module; if a defect is found, fix inside `tinydb.cli` (or owning boundary) without changing the documented exit-code mapping. Check boxes only after tests pass.

## 11. Documentation finalization (Requirement: End-to-end documentation is present and complete)

- [x] 11.1 Add a README section describing end-to-end usage, cross-session persistence (reopen survival), and recovery behavior; do not remove any "Current limitations" entries.
- [x] 11.2 Add a `docs/architecture.md` paragraph describing how the `end-to-end-hardening` capability validates existing contracts across boundaries; keep the deferred-clauses list intact.
- [x] 11.3 Extend `tests/test_documentation.py` to assert the new README section exists, the new architecture paragraph exists, and both files still enumerate the unreachable-capability lists. Run it; check boxes only after it passes.

## 12. Regression and validation

- [x] 12.1 Run the complete regression suite: `python3 -m unittest discover -s tests -v`; ensure all tests (existing + new e2e) pass.
- [x] 12.2 Run `openspec validate wp08-final-e2e-hardening --strict --json` and confirm it passes.
- [x] 12.3 Confirm no new third-party runtime dependency was introduced, `pyproject.toml` is unchanged, and no `build/` or `*.egg-info` artifacts were left in the project root.
