## ADDED Requirements

### Requirement: Stable public import surface
The `tinydb` package root SHALL publicly expose `Database`, `QueryResult`, `TinyDBError`, `InputError`, `StateError`, `ConstraintError`, `StorageError`, `UnsupportedOperationError`, and `InternalError`. Internal parser, catalog, storage, executor, index, transaction, and CLI types MUST NOT be part of the package-root public surface.

#### Scenario: Caller imports public API symbols
- **WHEN** a caller imports each declared public symbol from `tinydb`
- **THEN** every import succeeds without importing an internal implementation type directly

#### Scenario: Caller inspects the package-root public surface
- **WHEN** a caller inspects the symbols declared public by the package root
- **THEN** internal module-specific types are not declared as public exports

### Requirement: Database execution entry point
`Database` SHALL expose an `execute(sql)` method that accepts one SQL string and defines `QueryResult` as its eventual successful return boundary. Until a later change adds support for a statement, every call to `execute(sql)` MUST raise `UnsupportedOperationError`; it MUST NOT return an empty or fabricated result and MUST NOT parse, execute, or persist the statement.

#### Scenario: SQL is submitted before statement support exists
- **WHEN** a caller passes any SQL string to `Database.execute(sql)` in this foundation change
- **THEN** the call raises `UnsupportedOperationError`
- **THEN** no `QueryResult` is returned and no database state or file is created or modified

#### Scenario: Unsupported execution error is caught through the public base
- **WHEN** `Database.execute(sql)` raises `UnsupportedOperationError`
- **THEN** a caller catching `TinyDBError` also catches that error

### Requirement: Unified immutable query result
`QueryResult` SHALL be a public immutable value object with `columns`, `rows`, and `affected_rows` fields. `columns` SHALL be an ordered read-only sequence of column names, `rows` SHALL be an ordered read-only sequence of rows whose values remain in column order, and `affected_rows` SHALL be a non-negative integer. A result MAY use empty `columns` or `rows` when that information does not apply, but MUST NOT expose executor or storage objects through these fields.

#### Scenario: Query-shaped result is represented
- **WHEN** a `QueryResult` is created with ordered columns and multiple rows
- **THEN** the result preserves column order, row order, and value-to-column position

#### Scenario: Data-modification-shaped result is represented
- **WHEN** a `QueryResult` is created for an operation with no returned rows and a non-zero affected-row count
- **THEN** `columns` and `rows` can be empty and `affected_rows` exposes that count

#### Scenario: Caller attempts to mutate a result
- **WHEN** a caller attempts to replace a `QueryResult` field or mutate its exposed column or row sequences
- **THEN** the mutation is rejected or cannot alter the result

#### Scenario: Invalid column name is rejected
- **WHEN** a caller constructs a `QueryResult` with any column name that is not a string
- **THEN** construction raises `InputError`

#### Scenario: Row width mismatch is rejected
- **WHEN** a caller constructs a `QueryResult` with a row whose value count differs from the column count
- **THEN** construction raises `InputError`

### Requirement: Public error hierarchy
`TinyDBError` SHALL be the common public base for all expected tinydb domain errors. `InputError`, `StateError`, `ConstraintError`, `StorageError`, `UnsupportedOperationError`, and `InternalError` SHALL each inherit from `TinyDBError` and SHALL represent, respectively, invalid input or syntax, invalid database state, constraint violations, persistence failures, unavailable capabilities, and unexpected internal failures.

#### Scenario: Caller catches any domain error uniformly
- **WHEN** any declared public error category is raised
- **THEN** a caller can catch it using `TinyDBError`

#### Scenario: Caller distinguishes an error category
- **WHEN** a public category error is raised
- **THEN** a caller can catch that category independently from the other sibling categories

### Requirement: Internal failures preserve diagnostics at the public boundary
When a future internal module failure crosses the `Database` boundary, the database API SHALL expose an appropriate public `TinyDBError` category and SHALL preserve the originating exception as its exception cause. Raw internal exception types MUST NOT be the only observable error at that boundary.

#### Scenario: Internal failure is translated
- **WHEN** an internal failure crosses the public `Database` boundary
- **THEN** the caller observes an appropriate `TinyDBError` category with the originating exception retained as its cause

### Requirement: API contract does not imply database capability
The presence of `Database`, `execute(sql)`, `QueryResult`, and the public error hierarchy SHALL establish interface contracts only. This change MUST NOT successfully parse or execute SQL, create or mutate schemas or rows, read or write database storage, operate an index, begin or complete a transaction, or provide CLI behavior.

#### Scenario: Public API is available before database features
- **WHEN** a caller imports and inspects the public API delivered by this change
- **THEN** the declared interface, result, and error contracts are available
- **THEN** no SQL, storage, DDL/DML, index, transaction, or CLI capability is reported or observed as operational
