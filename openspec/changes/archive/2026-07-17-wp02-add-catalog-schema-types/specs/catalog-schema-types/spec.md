# Catalog Schema Types Specification

## Purpose

Define the internal, in-memory catalog of table, column, type, and constraint metadata for tinydb, including name resolution, schema-mutation validation, and value-type compatibility checks for `INSERT` and `UPDATE`, while preserving the package's public API and zero-runtime-dependency boundaries.

## ADDED Requirements

### Requirement: Internal catalog boundary
`tinydb.catalog` SHALL be an internal module boundary. Its value types, state container, validation functions, and exception types MUST NOT be part of the `tinydb` package-root public exports and MUST NOT be re-exported by `Database`, `tinydb.__init__`, or any other public surface introduced by this change.

#### Scenario: Public package surface excludes catalog symbols
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no catalog value type, state container, validation function, or exception is declared as a public export

#### Scenario: Catalog types are reachable only via the internal module
- **WHEN** a test imports the catalog value types from `tinydb.catalog`
- **THEN** the import succeeds
- **THEN** the same names are not reachable from `tinydb` directly

### Requirement: Column type system
The catalog SHALL define a `ColumnType` value that exposes exactly four members — `INT`, `FLOAT`, `TEXT`, and `BOOL` — and SHALL NOT introduce additional types such as integer aliases, numeric coercions, blob, or date types. The catalog SHALL match values to column types using strict, type-distinct rules: `bool` values are compatible only with `BOOL` columns; `int` values only with `INT` columns; `float` values only with `FLOAT` columns; `str` values only with `TEXT` columns; and `None` only with columns that do not declare `NOT NULL`. The catalog MUST NOT treat `bool` as a subtype of `int`, `int` as a subtype of `float`, or `str` as a subtype of `int`/`float`.

#### Scenario: Each supported type accepts its native Python value
- **WHEN** a value of native Python type `bool`, `int`, `float`, or `str` is checked against a column of the matching `ColumnType`
- **THEN** the catalog reports the value as type-compatible

#### Scenario: Cross-type values are rejected
- **WHEN** a value of native Python type `bool`, `int`, `float`, or `str` is checked against a column of a non-matching `ColumnType`
- **THEN** the catalog raises the catalog type-mismatch error

#### Scenario: NULL is only permitted on non-NOT NULL columns
- **WHEN** a `None` value is checked against a column that does not declare `NOT NULL`
- **THEN** the catalog accepts the value for the type check
- **WHEN** a `None` value is checked against a column that declares `NOT NULL`
- **THEN** the catalog raises the catalog not-null violation

### Requirement: Column constraint model and normalization
The catalog SHALL define a `ColumnConstraint` value that exposes exactly three members — `PRIMARY_KEY`, `NOT_NULL`, and `UNIQUE`. When a column's written constraints are normalized into a `TableSchema`, the catalog SHALL treat `PRIMARY_KEY` as implying both `NOT_NULL` and `UNIQUE` for that column without recording the implied constraints in the user-written list, SHALL deduplicate repeated `NOT_NULL` or `UNIQUE` declarations in the user-written list, and SHALL NOT treat `PRIMARY_KEY` together with `NOT_NULL` or `UNIQUE` as a conflict. The catalog MUST NOT accept any other constraint name or spelling.

#### Scenario: PRIMARY KEY implies NOT NULL and UNIQUE in derived sets
- **WHEN** a column is declared with only `PRIMARY_KEY`
- **THEN** the column's user-written constraint list contains exactly `PRIMARY_KEY`
- **THEN** the column appears in the table's primary-key, not-null, and unique column sets

#### Scenario: Redundant NOT NULL on a PRIMARY KEY column is not a conflict
- **WHEN** a column is declared with `PRIMARY_KEY` and `NOT_NULL`
- **THEN** the column is accepted and its user-written constraint list preserves both entries
- **THEN** the column still appears in the primary-key, not-null, and unique column sets

#### Scenario: Duplicate NOT NULL declarations are deduplicated
- **WHEN** a column is declared with `NOT NULL` written more than once
- **THEN** the column is accepted and the user-written constraint list contains a single `NOT_NULL` entry

#### Scenario: Unsupported constraint names are rejected
- **WHEN** a column is declared with any constraint other than `PRIMARY_KEY`, `NOT_NULL`, or `UNIQUE`
- **THEN** the catalog raises the catalog invalid-column-definition error

### Requirement: Immutable schema value objects
The catalog SHALL represent columns, column constraints, and table schemas as immutable value objects. After construction, a `ColumnDefinition` or `TableSchema` MUST NOT allow its name, type, column set, or column tuple to be replaced, and the order of columns in a `TableSchema` MUST reflect the order in which the columns were originally declared.

#### Scenario: Caller attempts to replace a column field
- **WHEN** a caller attempts to assign a new value to a `ColumnDefinition` field
- **THEN** the operation raises an exception and the original column is unchanged

#### Scenario: Caller attempts to replace a table schema field
- **WHEN** a caller attempts to assign a new value to a `TableSchema` field
- **THEN** the operation raises an exception and the original schema is unchanged

#### Scenario: Column order is preserved
- **WHEN** a table is created with columns declared in a specific order
- **THEN** the resulting `TableSchema` exposes the columns in that same order

### Requirement: Catalog state container
The catalog SHALL provide a state container that holds the set of currently registered tables, exposes the count and names of those tables, and supports creation and removal of tables. Adding or removing a table MUST update the container's name and schema indexes atomically so that no intermediate state is observable to a concurrent reader, and the container MUST NOT introduce concurrency primitives such as locks, threads, or atomic counters beyond those provided by the Python standard library data structures it uses.

#### Scenario: New catalog starts empty
- **WHEN** a fresh catalog container is constructed
- **THEN** it reports zero tables and lists no table names

#### Scenario: Container reflects registered tables
- **WHEN** one or more tables are successfully created in the catalog
- **THEN** the container lists those tables by name and reports the matching count
- **WHEN** a registered table is dropped
- **THEN** the container no longer lists that name and the count decreases by one

### Requirement: Table creation validation
The catalog SHALL validate every `create_table` request before adding the table to its state. The request MUST be rejected, without mutating state, when the table name is empty, when a table with the same name is already registered, when the column list is empty, when any column name is empty, when two columns share the same name, when any column type is not one of the four supported `ColumnType` members, or when any column declares an unsupported constraint. The catalog MUST also reject any request that, after normalization, would register a column appearing in more than one of the table's primary-key columns.

#### Scenario: Duplicate table name is rejected
- **WHEN** a `create_table` request uses a name already registered in the catalog
- **THEN** the catalog raises the catalog duplicate-table error
- **THEN** the existing table with that name remains registered with its original schema

#### Scenario: Empty column list is rejected
- **WHEN** a `create_table` request supplies an empty column list
- **THEN** the catalog raises the catalog invalid-column-definition error
- **THEN** no table is added to the catalog

#### Scenario: Duplicate column name within a table is rejected
- **WHEN** a `create_table` request declares two columns with the same name
- **THEN** the catalog raises the catalog invalid-column-definition error
- **THEN** no table is added to the catalog

#### Scenario: Empty column or table name is rejected
- **WHEN** a `create_table` request supplies an empty table name or an empty column name
- **THEN** the catalog raises the catalog invalid-column-definition error

#### Scenario: Multiple PRIMARY KEY columns are rejected
- **WHEN** a `create_table` request declares more than one column with `PRIMARY_KEY`
- **THEN** the catalog raises the catalog constraint-conflict error
- **THEN** no table is added to the catalog

### Requirement: Table drop
The catalog SHALL accept a `drop_table` request only when the named table is currently registered. After a successful drop, the table's schema MUST no longer be reachable through the catalog, and a subsequent `get_table` for the same name MUST raise the catalog unknown-table error.

#### Scenario: Existing table is dropped
- **WHEN** a `drop_table` request names a table that is currently registered
- **THEN** the catalog removes it
- **THEN** the table is no longer listed by the catalog

#### Scenario: Drop of an unknown table is rejected
- **WHEN** a `drop_table` request names a table that is not currently registered
- **THEN** the catalog raises the catalog unknown-table error
- **THEN** the catalog state is unchanged

### Requirement: Table and column resolution
The catalog SHALL provide name resolution for tables and for columns within a resolved table. `get_table` MUST raise the catalog unknown-table error when the name is not registered, `has_table` MUST return a boolean without raising for any name, and `get_column` MUST raise the catalog unknown-column error when the column name does not appear in the resolved table.

#### Scenario: Unknown table is reported
- **WHEN** a caller asks for a table that is not registered
- **THEN** `has_table` returns `False`
- **WHEN** the caller instead invokes `get_table` for that name
- **THEN** the catalog raises the catalog unknown-table error

#### Scenario: Unknown column is reported
- **WHEN** a caller resolves a registered table and asks for a column that is not part of its schema
- **THEN** the catalog raises the catalog unknown-column error

#### Scenario: Registered names resolve successfully
- **WHEN** a caller asks for a table and column that are both registered
- **THEN** the catalog returns the corresponding `TableSchema` and `ColumnDefinition`

### Requirement: Insert value validation
The catalog SHALL validate an `INSERT` operation against a resolved table. When an explicit target-column list is supplied, the catalog MUST reject the operation if the target-column count differs from the supplied value count, if any target column is not part of the table, or if any supplied value fails the table's type compatibility rule. When the target-column list is omitted, the catalog MUST require that the supplied value count equals the table's column count and apply the same per-value checks. The catalog MUST NOT modify the table, write a row, or perform any execution as part of this validation.

#### Scenario: Insert with matching column list and types succeeds
- **WHEN** an `INSERT` request supplies a target-column list that matches the table columns and a value list whose values are each type-compatible with the corresponding column
- **THEN** the catalog accepts the request and reports no validation error

#### Scenario: Insert with mismatched column list length is rejected
- **WHEN** an `INSERT` request supplies a target-column list and a value list of different lengths
- **THEN** the catalog raises the catalog-internal `MissingColumnValueError`

#### Scenario: Insert with an unknown target column is rejected
- **WHEN** an `INSERT` request names a target column that does not exist in the table
- **THEN** the catalog raises the catalog-internal `UnknownColumnError`

#### Scenario: Insert with a type-incompatible value is rejected
- **WHEN** an `INSERT` request supplies a value whose Python type is not compatible with the target column's `ColumnType`
- **THEN** the catalog raises the catalog-internal `TypeMismatchError`

#### Scenario: Insert with NULL into a NOT NULL column is rejected
- **WHEN** an `INSERT` request supplies `None` for a target column that declares `NOT NULL`
- **THEN** the catalog raises the catalog-internal `MissingColumnValueError`

#### Scenario: Insert validation does not write or mutate the table
- **WHEN** an `INSERT` request passes validation
- **THEN** the catalog state, including the table's columns and constraints, is unchanged

### Requirement: Update value validation
The catalog SHALL validate an `UPDATE` operation against a resolved table. The catalog MUST reject the operation if any assigned column is not part of the table or if any supplied value fails the table's type compatibility rule. The catalog MUST NOT modify the table, mutate any row, or perform any execution as part of this validation.

#### Scenario: Update with valid assignments succeeds
- **WHEN** an `UPDATE` request supplies one or more existing column assignments whose values are each type-compatible with the target column
- **THEN** the catalog accepts the request and reports no validation error

#### Scenario: Update assigning to an unknown column is rejected
- **WHEN** an `UPDATE` request assigns to a column that does not exist in the table
- **THEN** the catalog raises the catalog-internal `UnknownColumnError`

#### Scenario: Update with a type-incompatible value is rejected
- **WHEN** an `UPDATE` request supplies a value whose Python type is not compatible with the target column's `ColumnType`
- **THEN** the catalog raises the catalog-internal `TypeMismatchError`

#### Scenario: Update with NULL into a NOT NULL column is rejected
- **WHEN** an `UPDATE` request supplies `None` for a target column that declares `NOT NULL`
- **THEN** the catalog raises the catalog-internal `MissingColumnValueError`

#### Scenario: Update validation does not write or mutate the table
- **WHEN** an `UPDATE` request passes validation
- **THEN** the catalog state, including the table's columns and constraints, is unchanged

### Requirement: Catalog internal error model
The catalog SHALL expose an internal exception hierarchy rooted at a single `CatalogError` base class that inherits from `Exception` and is not part of the public `tinydb` error tree. The hierarchy MUST include distinct subclasses for duplicate table registration, unknown table resolution, unknown column resolution, invalid column definition, constraint conflict, type mismatch, and not-null violation. The catalog MUST raise a subclass whose category matches the failure mode, and callers MUST be able to distinguish each failure mode by exception type. These catalog exceptions MUST NOT be added to the `tinydb` package-root public exports.

#### Scenario: Each catalog failure has a distinct exception type
- **WHEN** the catalog rejects a request for duplicate table registration, unknown table resolution, unknown column resolution, invalid column definition, constraint conflict, type mismatch, or not-null violation (whether due to length mismatch, `None` into `NOT NULL`, or `None` into `PRIMARY KEY`)
- **THEN** the request raises the catalog-internal exception class whose name matches the failure mode: `DuplicateTableError`, `UnknownTableError`, `UnknownColumnError`, `InvalidColumnDefinitionError`, `ConstraintConflictError`, `TypeMismatchError`, or `MissingColumnValueError`
- **THEN** every catalog exception is an instance of `CatalogError` and is not an instance of any other `CatalogError` subclass

#### Scenario: Catalog errors are not part of the public surface
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** no `CatalogError` or its subclasses are declared as public exports

### Requirement: Catalog module boundary isolation
`tinydb.catalog` MUST NOT import or call into the `parser`, `executor`, `storage`, `index`, `transaction`, `cli`, or `Database` modules. The catalog MUST NOT use the parser, the executor, the storage layer, the index layer, the transaction layer, or the CLI to resolve names, derive schemas, mutate state, or perform any I/O.

#### Scenario: Catalog imports are inspected
- **WHEN** a test enumerates the modules imported by `tinydb.catalog`
- **THEN** none of the imported modules are in the `parser`, `executor`, `storage`, `index`, `transaction`, `cli`, or `Database` boundaries

#### Scenario: Catalog operates without parser or executor input
- **WHEN** the catalog validates, registers, or removes a schema using only Python-native value inputs
- **THEN** the operation completes without invoking the parser or the executor

### Requirement: Catalog consumes only Python-native inputs
The catalog's schema and validation API SHALL accept only Python-native value inputs — table and column names as `str`, types and constraints as the catalog's own enum values, and column values as `bool`, `int`, `float`, `str`, or `None`. The catalog MUST NOT accept parser AST nodes, parser tokens, parser source spans, parser diagnostics, storage handles, index handles, transaction objects, executor plan objects, or any other internal value type as a direct argument to its public catalog API.

#### Scenario: Catalog rejects non-primitive type inputs
- **WHEN** a caller passes a parser AST node, parser token, or other non-primitive internal value where the catalog expects a type, constraint, or column value
- **THEN** the catalog raises a Python `TypeError` rather than silently accepting the value

#### Scenario: Catalog accepts primitive value inputs
- **WHEN** a caller passes Python-native `str` names, catalog enum values, and `bool`/`int`/`float`/`str`/`None` values
- **THEN** the catalog processes them through the same public catalog API used by other callers

### Requirement: In-memory catalog state
The catalog SHALL hold all schema state in process-local memory. The catalog MUST NOT create, open, read, write, lock, map, or delete any file or directory on the file system, MUST NOT send or receive network traffic, and MUST NOT start or coordinate a transaction. Restarting the process MUST reset the catalog to an empty state.

#### Scenario: Catalog construction has no filesystem effect
- **WHEN** a `Catalog` is constructed while the process is in an empty writable directory
- **THEN** no file or directory is created or modified

#### Scenario: Catalog validation has no filesystem or network effect
- **WHEN** any catalog validation function is invoked
- **THEN** no file or directory is created or modified
- **THEN** no network request is made

### Requirement: Catalog does not enable SQL execution
The catalog's existence and use MUST NOT alter the contract of `Database.execute(sql)`. Every call to `Database.execute(sql)` SHALL continue to raise `UnsupportedOperationError` and MUST NOT return a `QueryResult`, parse SQL through the catalog, write to storage, or start a transaction, regardless of whether the catalog has registered tables.

#### Scenario: Database.execute remains unsupported after catalog registration
- **WHEN** a caller registers one or more tables in the catalog and then calls `Database.execute(sql)`
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no `QueryResult` is returned and no storage or transaction state is touched

### Requirement: Catalog schema query interface
The catalog SHALL expose a read-only query interface that lists registered table names, lists the columns of a resolved table in declaration order, and reports the columns that participate in each constraint class — primary key, not null, and unique. The query interface MUST NOT modify the catalog state.

#### Scenario: Tables and columns are listed in declaration order
- **WHEN** a caller asks the catalog to list the registered tables
- **THEN** the catalog returns the table names in the order they were added
- **WHEN** the caller resolves one of those tables and asks for its columns
- **THEN** the catalog returns the columns in declaration order

#### Scenario: Constraint sets are queryable per table
- **WHEN** a caller asks the catalog for a table's primary-key, not-null, and unique column sets
- **THEN** the catalog returns the set of column names that participate in each class
- **THEN** the underlying `TableSchema` and column definitions are unchanged

### Requirement: Catalog test coverage
The change SHALL provide automated catalog tests that directly exercise the catalog's value objects, state container, validation rules, error model, and module boundary without relying on the parser, executor, storage, index, transaction, or CLI boundaries. Tests MUST collectively cover schema construction, column-name and table-name uniqueness, constraint normalization, primary-key column uniqueness, drop success and failure, name resolution success and failure, insert validation success and every documented failure mode, update validation success and every documented failure mode, schema query, in-memory-only behavior, the internal error model, and the catalog module's import isolation. The documentation tests MUST also assert that `README.md` and `docs/architecture.md` describe the catalog boundary, the fact that it does not yet enable SQL execution, and the fact that the package still has no third-party runtime dependency.

#### Scenario: Catalog test suite is enumerated
- **WHEN** the automated catalog tests for this change are collected
- **THEN** each requirement in this specification is matched by at least one direct test
- **THEN** the suite includes tests for success and failure of every documented catalog operation

#### Scenario: Catalog tests run without database subsystems
- **WHEN** the catalog test suite runs without a configured parser, executor, storage layer, index, transaction manager, or CLI
- **THEN** the suite passes without invoking any of those subsystems

#### Scenario: Documentation describes the catalog boundary
- **WHEN** a documentation test reads `README.md` and `docs/architecture.md`
- **THEN** both files describe the catalog boundary, the fact that it does not yet enable SQL execution, and the fact that the package still has no third-party runtime dependency
