# Query Parser Extensions Specification

## Purpose

Define the parser-level syntax extensions for SELECT / UPDATE / DELETE that introduce `WHERE` filtering, `GROUP BY`, `ORDER BY`, `LIMIT` / `OFFSET`, and `COUNT` / `SUM` / `AVG` aggregate projections, and the corresponding new immutable AST nodes, while keeping the parser a deterministic side-effect-free frontend with no name resolution, type checking, aggregate evaluation, or row access.

## ADDED Requirements

### Requirement: New aggregate AST nodes

The parser SHALL define three new immutable AST node types: `CountStar` (no fields), `AggregateFunction` with `name: Literal["COUNT", "SUM", "AVG"]`, `argument: Expression`, and `is_star: bool`, and `OrderByItem` with `expression: Identifier` and `direction: Literal["ASC", "DESC"]`. Each MUST be a positioned AST node whose span covers the syntax it represents, MUST be frozen so callers cannot mutate it, MUST NOT be added to the `tinydb` package-root public exports, and MUST NOT perform name resolution, type checking, aggregate evaluation, or row access during construction.

#### Scenario: CountStar carries no payload
- **WHEN** the parser builds an AST for `COUNT(*)`
- **THEN** it produces a `CountStar` node whose span covers the literal `COUNT(*)` text

#### Scenario: AggregateFunction preserves its argument
- **WHEN** the parser builds an AST for `SUM(amount)`
- **THEN** it produces an `AggregateFunction` node with `name == "SUM"`, `argument` equal to the expression AST for `amount`, and `is_star == False`

#### Scenario: OrderByItem defaults to ASC
- **WHEN** the parser builds an AST for `ORDER BY id` without a direction keyword
- **THEN** it produces an `OrderByItem` whose `direction` equals `"ASC"`

#### Scenario: OrderByItem accepts DESC
- **WHEN** the parser builds an AST for `ORDER BY id DESC`
- **THEN** it produces an `OrderByItem` whose `direction` equals `"DESC"`

#### Scenario: New AST nodes are not package-root exports
- **WHEN** a caller inspects the symbols publicly exported from the `tinydb` package root
- **THEN** `CountStar`, `AggregateFunction`, and `OrderByItem` are not declared as public exports

### Requirement: SELECT tail clauses and projections

The parser SHALL accept the SELECT grammar `SELECT (* | <expression> [, ...]) FROM <identifier> [WHERE <expression>] [GROUP BY <identifier> (, <identifier>)*] [ORDER BY <identifier> [ASC|DESC] (, <identifier> [ASC|DESC])*] [LIMIT <unsigned_int_literal>] [OFFSET <unsigned_int_literal>]`. `LIMIT` MUST be parsed after `ORDER BY` (or after `GROUP BY` when `ORDER BY` is absent), and `OFFSET` MUST be parsed after `LIMIT`. `LIMIT` and `OFFSET` literals MUST be non-negative integer literals; any decimal, negative, or non-numeric literal MUST fail with a syntax diagnostic. The parser MUST reject `JOIN`, `UNION`, subqueries, `HAVING`, `DISTINCT`, and aliases in the SELECT grammar.

#### Scenario: SELECT with all new clauses is parsed
- **WHEN** the parser receives a `SELECT * FROM t WHERE id > 0 GROUP BY dept ORDER BY id DESC LIMIT 5 OFFSET 2`
- **THEN** parsing succeeds and the select AST records projections, table, `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, and `OFFSET` fields

#### Scenario: SELECT without any tail clause is parsed
- **WHEN** the parser receives `SELECT * FROM t`
- **THEN** parsing succeeds and the select AST records `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, and `OFFSET` as empty / `None`

#### Scenario: LIMIT accepts zero
- **WHEN** the parser receives `SELECT * FROM t LIMIT 0`
- **THEN** parsing succeeds and the select AST records `LIMIT` equal to `0`

#### Scenario: LIMIT rejects negative literal
- **WHEN** the parser receives `SELECT * FROM t LIMIT -1`
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

#### Scenario: LIMIT rejects decimal literal
- **WHEN** the parser receives `SELECT * FROM t LIMIT 1.5`
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

#### Scenario: OFFSET rejects non-numeric literal
- **WHEN** the parser receives `SELECT * FROM t OFFSET 'x'`
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

#### Scenario: ORDER BY in SELECT is rejected when an aggregate is also a key
- **WHEN** the parser receives a SELECT that uses an aggregate expression as an `ORDER BY` key
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

#### Scenario: JOIN in SELECT is rejected
- **WHEN** the parser receives `SELECT * FROM a JOIN b ON a.id = b.id`
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

### Requirement: Aggregate projection requires GROUP BY

The parser SHALL accept `COUNT(*)` as a SELECT projection only in statements that also have `GROUP BY`. The parser SHALL accept `COUNT(expr)`, `SUM(expr)`, and `AVG(expr)` as SELECT projections only in statements that also have `GROUP BY`. A SELECT projection list that contains any aggregate node but no `GROUP BY` clause MUST fail with a syntax diagnostic and MUST NOT produce a select AST. Aggregate projections MUST NOT appear in `WHERE` expressions.

#### Scenario: Aggregate without GROUP BY is rejected
- **WHEN** the parser receives `SELECT COUNT(*) FROM t` with no `GROUP BY` clause
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

#### Scenario: Aggregate with GROUP BY is accepted
- **WHEN** the parser receives `SELECT dept, COUNT(*) FROM t GROUP BY dept`
- **THEN** parsing succeeds and the select AST records the aggregate projection and the `GROUP BY` clause

#### Scenario: WHERE contains aggregate is rejected
- **WHEN** the parser receives `SELECT * FROM t WHERE COUNT(*) > 0`
- **THEN** parsing fails with a syntax diagnostic and no select AST is returned

#### Scenario: Non-aggregate projections without GROUP BY are accepted
- **WHEN** the parser receives `SELECT id, name FROM t` with no `GROUP BY` clause
- **THEN** parsing succeeds and the projection list contains only identifiers and `*`

### Requirement: UPDATE WHERE syntax

The parser SHALL accept `UPDATE <identifier> SET <assignment> (, <assignment>)* [WHERE <expression>]`. The optional `WHERE` clause MUST appear after every assignment and MUST be parsed with the existing WHERE expression grammar. Parsing an UPDATE statement MUST NOT resolve table or column names, MUST NOT enforce constraints, and MUST NOT modify any row.

#### Scenario: UPDATE without WHERE is accepted
- **WHEN** the parser receives `UPDATE t SET name = 'x'`
- **THEN** parsing succeeds and the update AST records the assignment list and a `None` WHERE field

#### Scenario: UPDATE with WHERE is accepted
- **WHEN** the parser receives `UPDATE t SET name = 'x' WHERE id = 1`
- **THEN** parsing succeeds and the update AST records the assignment list and the WHERE expression

#### Scenario: UPDATE WHERE expression precedence is preserved
- **WHEN** the parser receives `UPDATE t SET name = 'x' WHERE id = 1 OR id = 2`
- **THEN** parsing succeeds and the WHERE expression groups `OR` at the top level

### Requirement: DELETE WHERE syntax

The parser SHALL accept `DELETE FROM <identifier> [WHERE <expression>]`. The optional `WHERE` clause MUST appear immediately after the table identifier. Parsing a DELETE statement MUST NOT resolve table names, MUST NOT enforce constraints, and MUST NOT modify any row.

#### Scenario: DELETE without WHERE is accepted
- **WHEN** the parser receives `DELETE FROM t`
- **THEN** parsing succeeds and the delete AST records the table and a `None` WHERE field

#### Scenario: DELETE with WHERE is accepted
- **WHEN** the parser receives `DELETE FROM t WHERE id = 1`
- **THEN** parsing succeeds and the delete AST records the table and the WHERE expression

### Requirement: Parser remains isolated and side-effect free

The parser MUST NOT import from or call `tinydb.executor`, `tinydb.catalog`, `tinydb.storage`, `tinydb.index`, `tinydb.transaction`, `tinydb.cli`, or `tinydb.database`. The parser MUST NOT open, read, or write any file, MUST NOT resolve names against any catalog, MUST NOT type-check values, MUST NOT compute aggregates, MUST NOT access rows, and MUST NOT produce a `QueryResult`.

#### Scenario: Parser dependencies are inspected
- **WHEN** an architecture test enumerates imports from the parser module
- **THEN** no imported module is in the executor, catalog, storage, index, transaction, CLI, or `Database` boundaries

#### Scenario: Parser produces no side effects in an empty directory
- **WHEN** the parser processes a supported SQL statement while the process is in an empty writable directory
- **THEN** no file is created or modified

### Requirement: Parser diagnostics for new clauses

The parser SHALL produce structured syntax diagnostics when `LIMIT` or `OFFSET` receive a non-integer literal, when an aggregate projection appears without `GROUP BY`, when `ORDER BY` uses an aggregate expression as a key, or when `JOIN`, `UNION`, subqueries, `HAVING`, `DISTINCT`, or aliases appear in a SELECT statement. Diagnostics MUST carry category `syntax`, a non-empty message, a source span, and expected-construct information.

#### Scenario: LIMIT non-integer diagnostic
- **WHEN** the parser receives `SELECT * FROM t LIMIT 1.5`
- **THEN** it fails with a syntax diagnostic that mentions the `LIMIT` clause position

#### Scenario: Missing GROUP BY diagnostic
- **WHEN** the parser receives `SELECT COUNT(*) FROM t`
- **THEN** it fails with a syntax diagnostic that mentions `GROUP BY` as the missing construct

#### Scenario: JOIN diagnostic
- **WHEN** the parser receives `SELECT * FROM a JOIN b ON a.id = b.id`
- **THEN** it fails with a syntax diagnostic that locates the unsupported `JOIN` keyword

### Requirement: Parser contract test coverage for query extensions

The change SHALL add automated parser tests that directly exercise the new SELECT tail clauses, the new aggregate projections, and the `WHERE` extension on UPDATE and DELETE. The new tests MUST collectively cover at least: SELECT with `WHERE`; SELECT with `GROUP BY`; SELECT with `ORDER BY` (ASC and DESC); SELECT with `LIMIT` and `OFFSET`; SELECT with all tail clauses combined; aggregate projections with and without `GROUP BY`; aggregate projections in `WHERE` (rejected); aggregate projections in `ORDER BY` (rejected); LIMIT / OFFSET non-integer literals (rejected); `JOIN`, `UNION`, subqueries, `HAVING`, `DISTINCT`, and aliases (rejected); UPDATE without and with WHERE; DELETE without and with WHERE.

#### Scenario: Parser test suite is enumerated
- **WHEN** the parser tests for this change are collected
- **THEN** at least the new positive and negative cases listed above are present
- **THEN** every new AST node (`CountStar`, `AggregateFunction`, `OrderByItem`) is covered by a positive parse test
- **THEN** every documented syntax-diagnostic case produces a diagnostic with category `syntax`, non-empty message, and source span