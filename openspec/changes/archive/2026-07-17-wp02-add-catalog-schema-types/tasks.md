## 1. Catalog value types and internal error model

- [x] 1.1 Define `ColumnType` enum with exactly the members `INT`, `FLOAT`, `TEXT`, and `BOOL` and no aliases.
- [x] 1.2 Define `ColumnConstraint` enum with exactly the members `PRIMARY_KEY`, `NOT_NULL`, and `UNIQUE` and no aliases.
- [x] 1.3 Define a private `CatalogError(Exception)` base and the seven subclasses `DuplicateTableError`, `UnknownTableError`, `UnknownColumnError`, `InvalidColumnDefinitionError`, `ConstraintConflictError`, `TypeMismatchError`, and `MissingColumnValueError`, none of which inherit from the public `TinyDBError` tree.
- [x] 1.4 Add tests asserting enum membership, the exception hierarchy shape, and that no catalog symbol is exported from the `tinydb` package root.

## 2. Immutable column and table value objects

- [x] 2.1 Define a frozen `ColumnDefinition` value object carrying `name`, `type`, and an ordered `constraints` tuple, rejecting mutation of its fields after construction.
- [x] 2.2 Define a frozen `TableSchema` value object carrying `name` and an ordered `columns` tuple, and expose derived attributes `primary_key_columns`, `not_null_columns`, and `unique_columns` so that `PRIMARY_KEY` columns appear in all three sets.
- [x] 2.3 Add tests for immutability of `ColumnDefinition` and `TableSchema`, preservation of column declaration order, and constraint normalization covering `PRIMARY_KEY` only, redundant `PRIMARY_KEY`+`NOT_NULL`, and duplicate `NOT_NULL` declarations.

## 3. Catalog state container and schema query

- [x] 3.1 Define a `Catalog` class that holds an internal `dict[str, TableSchema]` of registered tables and exposes `has_table`, `get_table`, `get_column`, and the read-only query helpers `list_tables`, `get_columns`, `get_primary_key_columns`, `get_not_null_columns`, and `get_unique_columns` without mutating state.
- [x] 3.2 Add tests covering a fresh empty catalog, name listing in registration order, column listing in declaration order, and immutability of returned `TableSchema` and `ColumnDefinition` values.

## 4. Table creation with full validation

- [x] 4.1 Implement `create_table(name, columns)` that, before mutating state, validates the table name is non-empty and unique within the catalog, the column list is non-empty, every column name is non-empty, column names are unique within the table, every column type is one of the four supported `ColumnType` members, every column constraint is one of the three supported `ColumnConstraint` members, and at most one column is declared with `PRIMARY_KEY`; rejected requests MUST leave catalog state unchanged.
- [x] 4.2 Add tests for the happy path and every documented failure mode: empty table name, empty column list, duplicate column name, empty column name, multiple `PRIMARY_KEY` columns, unsupported column type, unsupported column constraint, and duplicate table name with the prior schema left intact.

## 5. Table drop

- [x] 5.1 Implement `drop_table(name)` that raises `UnknownTableError` when the name is not registered and otherwise removes the table from the catalog state.
- [x] 5.2 Add tests for successful drop, double-drop failure, drop of an unknown name, and a guarantee that successful drop leaves no observable schema state behind.

## 6. Name and column resolution

- [x] 6.1 Implement `has_table` (boolean, never raises), `get_table` (raises `UnknownTableError` for unknown names), and `get_column` (raises `UnknownColumnError` for unknown column names within a resolved table).
- [x] 6.2 Add tests for success, unknown table, unknown column, and case sensitivity of table and column names; verify the catalog does not perform case folding.

## 7. Insert value validation

- [x] 7.1 Implement `validate_insert(table, column_names, values)` that accepts a resolved `TableSchema`, an optional ordered target-column list, and one ordered value row, and raises the catalog column-count, unknown-column, type-mismatch, or not-null error respectively when column count differs, when a target column is unknown, when a value's Python type is incompatible with the column type, or when a `None` value is supplied to a `NOT NULL` column.
- [x] 7.2 Add tests for the happy path with explicit and omitted column lists, mismatched list lengths, unknown target column, each type-mismatch combination, `None` into a `NOT NULL` column, and a guarantee that successful validation does not mutate the table or the catalog.

## 8. Update value validation

- [x] 8.1 Implement `validate_update(table, assignments)` that accepts a resolved `TableSchema` and one or more ordered `(column_name, value)` pairs, and raises the catalog unknown-column, type-mismatch, or not-null error respectively when the assigned column is unknown, when the value's Python type is incompatible, or when a `None` value is supplied to a `NOT NULL` column.
- [x] 8.2 Add tests for the happy path, unknown assigned column, each type-mismatch combination, `None` into a `NOT NULL` column, and a guarantee that successful validation does not mutate the table or the catalog.

## 9. Type compatibility rules

- [x] 9.1 Implement the internal `is_type_compatible(value, column_type)` predicate that returns `True` only for the strict matches `bool`↔`BOOL`, `int`↔`INT`, `float`↔`FLOAT`, `str`↔`TEXT`, and `None` against any type (with `NOT NULL` enforced separately). The predicate lives in `tinydb.catalog` and is not re-exported from the package root.
- [x] 9.2 Add a truth-table test covering every supported `ColumnType` × every supported native Python value type, asserting that strict matches are compatible and all cross-type pairs are rejected.

## 10. Boundary and isolation checks

- [x] 10.1 Extend `tests/test_module_boundaries.py` to assert that `tinydb.catalog` does not import or call into `parser`, `executor`, `storage`, `index`, `transaction`, `cli`, or `Database`.
- [x] 10.2 Extend the public-package-surface test to assert that no catalog value type, state container, or exception is exported from the `tinydb` package root.
- [x] 10.3 Add an in-memory regression test that constructs a `Catalog`, registers tables, and runs every catalog validation while the process is in an empty writable directory, and verify that no file, directory, or network artifact is created.
- [x] 10.4 Add a public-API regression test asserting that `Database.execute(sql)` still raises `UnsupportedOperationError`, returns no `QueryResult`, and does not consult the catalog or storage after this change.

## 11. Documentation updates

- [x] 11.1 Update `docs/architecture.md` to spell out the catalog boundary's responsibilities and prohibitions, including that catalog does not parse SQL, does not access data pages, and does not initiate execution.
- [x] 11.2 Update `README.md` to add an "Internal catalog" section that states the schema model is now available while execution, persistence, and constraint enforcement at the `Database` boundary remain unavailable, and to keep the "Current limitations" section accurate.
- [x] 11.3 Extend `tests/test_documentation.py` to assert the new catalog boundary description, the unchanged `Database.execute` contract, and the zero-runtime-dependency claim.

## 12. Coverage and final verification

- [x] 12.1 Maintain an explicit mapping from every `catalog-schema-types` Requirement and Scenario to at least one direct automated test, covering schema construction, uniqueness, constraint normalization, primary-key uniqueness, drop success and failure, name resolution, every insert and update failure mode, schema query, in-memory behavior, internal error model, and module boundary isolation.
- [x] 12.2 Run `python3 -m unittest discover -s tests -v` and resolve every failure within this change's scope.
- [x] 12.3 Run `openspec validate wp02-add-catalog-schema-types --strict --json` within WP02 and confirm it reports `valid: true` with zero issues; the standalone `openspec validate catalog-schema-types --strict --json` is a sync-phase check that runs after `/opsx:sync` materialises `catalog-schema-types` under `openspec/specs/` and must also report `valid: true, issues: 0` at archive time.
- [x] 12.4 Inspect runtime dependency metadata and `tinydb.catalog` imports to verify no third-party runtime dependency, no parser generator, and no generated runtime artifact is introduced, and that all out-of-scope subsystem boundaries remain isolated.
- [x] 12.5 Apply verification SUGGESTION-level fixups: add explicit regression tests for the spec R11.S1 `None` into `PRIMARY KEY` not-null sub-case for both `INSERT` and `UPDATE`, add a clarifying sentence to `README.md` distinguishing catalog-level value validation from `Database.execute(sql)`, and extend `tests/test_documentation.py` to assert the new wording.
