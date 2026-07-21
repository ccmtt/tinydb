# SQL Parser AST Specification

## Purpose

Define the internal, side-effect-free SQL tokenizer, hand-written parser, immutable positioned AST, and structured diagnostics for tinydb's supported single-statement SQL subset while preserving the package's public API and zero-runtime-dependency boundaries.

## MODIFIED Requirements

### Requirement: Single-statement parsing contract
The SQL frontend SHALL use a hand-written parser to transform exactly one supported SQL statement into one AST statement node. The parser SHALL accept arbitrary separating whitespace and at most one optional trailing semicolon, and MUST require end-of-input after that semicolon or the completed statement. It MUST NOT silently accept trailing tokens, multiple statements, or a partial parse. For SELECT statements, the tail clauses `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, and `OFFSET` and aggregate projections (`COUNT(*)` / `COUNT(expr)` / `SUM(expr)` / `AVG(expr)`) are supported extensions defined by the `query-parser-extensions` capability and SHALL be recorded on the select AST rather than rejected as trailing unsupported clauses; other statement forms SHALL still reject any trailing unsupported clause.

#### Scenario: Statement with optional terminator parses
- **WHEN** a caller parses a supported statement with or without one trailing semicolon
- **THEN** parsing succeeds with one statement AST representing the same SQL statement

#### Scenario: Multiple statements are rejected
- **WHEN** the input contains a second statement after a completed supported statement
- **THEN** parsing fails at the first token after the optional terminator and returns no partial AST

#### Scenario: Repeated terminator is rejected
- **WHEN** the input contains a second semicolon after an otherwise complete statement
- **THEN** parsing fails at the second semicolon and returns no partial AST

#### Scenario: SELECT tail clauses and aggregates are recorded, not rejected
- **WHEN** a SELECT statement carries `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`, `OFFSET`, or aggregate projections as defined by the `query-parser-extensions` capability
- **THEN** parsing succeeds and the select AST records those clauses and projections
- **THEN** the executor receives an AST whose `where`, `group_by`, `order_by`, `limit`, and `offset` fields reflect the parsed clauses

#### Scenario: Non-SELECT trailing unsupported clause is rejected
- **WHEN** a supported non-SELECT statement is followed by tokens for an unsupported clause (such as a SELECT-only construct on an `UPDATE`)
- **THEN** parsing fails at the trailing clause instead of omitting it from an otherwise successful AST

#### Scenario: Unsupported top-level statement is rejected
- **WHEN** a caller parses an unsupported top-level statement such as `ALTER TABLE`
- **THEN** parsing fails with a syntax diagnostic at the first unsupported keyword and returns no AST

### Requirement: SELECT statement AST
The parser SHALL produce a select AST for `SELECT (* | <expression> [, ...]) FROM <identifier> [WHERE <expression>] [GROUP BY <identifier> (, <identifier>)*] [ORDER BY <identifier> [ASC|DESC] (, <identifier> [ASC|DESC])*] [LIMIT <unsigned_int_literal>] [OFFSET <unsigned_int_literal>]`. The AST MUST preserve either the all-columns projection or an ordered expression-projection list that may include `CountStar` or `AggregateFunction` nodes, exactly one source table, an optional `WHERE` expression, an ordered tuple of `GROUP BY` column identifiers, an ordered tuple of `OrderByItem` nodes, an optional `LIMIT` non-negative integer, and an optional `OFFSET` non-negative integer. Detailed syntax rules for `WHERE` / `GROUP BY` / `ORDER BY` / `LIMIT` / `OFFSET` / aggregate projections — including the requirement that an aggregate projection implies `GROUP BY` and that `ORDER BY` keys are column identifiers — are defined by the `query-parser-extensions` capability. This change MUST NOT parse `JOIN`, `UNION`, subqueries, `HAVING`, `DISTINCT`, or aliases, and MUST NOT read rows or produce a `QueryResult`.

#### Scenario: SELECT projection, filter, grouping, ordering, and pagination are represented
- **WHEN** a caller parses a supported `SELECT` with multiple projections (including an aggregate), one source table, a `WHERE` expression, a `GROUP BY` column list, an `ORDER BY` clause with a direction, a `LIMIT` literal, and an `OFFSET` literal
- **THEN** the select AST preserves the projection order, table name, filter expression, group-by columns, order-by items, and limit / offset values

#### Scenario: SELECT all columns without tail clauses is represented
- **WHEN** a caller parses `SELECT * FROM t` without any tail clause
- **THEN** the select AST distinguishes the all-columns projection, records that the filter, group-by, order-by, limit, and offset are absent, and records the projection columns for the executor

#### Scenario: SELECT with tail clauses but no aggregates is represented
- **WHEN** a caller parses `SELECT id, name FROM t WHERE id > 0 ORDER BY id DESC LIMIT 10 OFFSET 5` with no aggregates and no `GROUP BY`
- **THEN** the select AST records the projection list of identifiers, the WHERE expression, the ORDER BY items, and the LIMIT and OFFSET values

#### Scenario: SELECT aggregate with GROUP BY is represented
- **WHEN** a caller parses `SELECT dept, COUNT(*) FROM t GROUP BY dept`
- **THEN** the select AST records the projection list that includes `CountStar`, the GROUP BY column list, and an empty WHERE, ORDER BY, LIMIT, and OFFSET

#### Scenario: JOIN, UNION, subquery, HAVING, DISTINCT, and alias are rejected
- **WHEN** a `SELECT` statement contains a `JOIN` clause, a `UNION`, a subquery, a `HAVING` clause, a `DISTINCT` keyword, or an alias
- **THEN** parsing fails at the unsupported syntax and no select AST is returned

### Requirement: UPDATE and DELETE statement ASTs
The parser SHALL produce distinct AST nodes for `UPDATE` and `DELETE`. An update AST MUST preserve the target table, one or more ordered column assignments, and an optional `WHERE` expression. A delete AST MUST preserve the target table and an optional `WHERE` expression. The detailed WHERE expression grammar on UPDATE and DELETE — including that `WHERE` is parsed only on these statements and follows the existing expression precedence — is declared by the `query-parser-extensions` capability. Parsing either statement MUST NOT resolve names, modify rows, enforce constraints, or interact with indexes.

#### Scenario: UPDATE assignments and filter are represented
- **WHEN** a caller parses a supported `UPDATE` with multiple assignments and a `WHERE` expression
- **THEN** the update AST preserves the table, assignment order, assigned expressions, and filter structure

#### Scenario: DELETE without filter is represented
- **WHEN** a caller parses a supported `DELETE` without a `WHERE` clause
- **THEN** the delete AST preserves the target table and structurally records that the filter is absent

#### Scenario: UPDATE has no assignment
- **WHEN** an `UPDATE` statement omits its required assignment after `SET`
- **THEN** parsing fails at the missing assignment and returns no AST

#### Scenario: UPDATE without WHERE is represented
- **WHEN** a caller parses a supported `UPDATE t SET name = 'x'` without a WHERE clause
- **THEN** the update AST preserves the table, assignment list, and a `None` WHERE field
- **THEN** the executor receives an AST whose WHERE field is `None` and rewrites every row of the target table

#### Scenario: DELETE without WHERE is represented for full-table delete
- **WHEN** a caller parses `DELETE FROM t` without a WHERE clause
- **THEN** the delete AST preserves the table and a `None` WHERE field
- **THEN** the executor receives an AST whose WHERE field is `None` and deletes every row of the target table