# tinydb development instructions

## Project state

- The project uses native OpenSpec workflows from `.claude/commands/opsx/`.
- WP00 is archived under `openspec/changes/archive/2026-07-16-wp00-bootstrap-tinydb-foundation/`.
- WP01 is archived under `openspec/changes/archive/2026-07-17-wp01-add-sql-parser-ast/`.
- The next planned work package is `wp02-add-catalog-schema-types`.
- Do not recreate WP00 or WP01 and do not modify archived changes.
- WP02 through WP08 currently exist as empty change scaffolds. Before their
  delta specs are created, `openspec validate --all --strict` reports expected
  "No deltas found" errors for them; do not treat that as repository damage.

## Source of truth

Before planning or implementation, read:

1. `tinydb-proposal.md`
2. `openspec/config.yaml`
3. All relevant files under `openspec/specs/`
4. The active change's proposal, delta specs, design, and tasks
5. Relevant implementation and tests

Treat the design and current main specs as the source of truth. Keep proposal,
delta specs, design, tasks, code, tests, and documentation consistent.

## Required workflow

For each change, use:

`/opsx:continue` -> `/opsx:update` -> `/opsx:apply` -> `/opsx:verify` ->
repair loop if needed -> `/opsx:sync` -> `/opsx:archive`

- `/opsx:continue` creates exactly one ready artifact per invocation.
- Review all planning artifacts before implementation.
- Use test-first development and follow `tasks.md` in order.
- Update a task checkbox only after its corresponding tests pass.
- Every Scenario must have direct automated test evidence for all of its THEN clauses.
- Verification must be evidence-driven. Archive only when CRITICAL is zero,
  every Requirement has implementation evidence, every Scenario has direct test
  evidence, all relevant tests actually pass, and delta specs are synced.

## Scope and architecture constraints

- Never implement a later work package early.
- Preserve each change's In Scope and Out of Scope exactly.
- The installed Python package must have zero third-party runtime dependencies.
- Preserve one-way module boundaries documented in `docs/architecture.md`.
- Internal parser/AST types are not package-root public exports.
- `Database.execute(sql)` must remain unsupported until an explicit later change
  integrates execution.
- Do not add JOIN, concurrency control, ALTER TABLE, views, triggers, foreign
  keys, network services, or other capabilities outside the relevant change.

## Verification commands

Run tests in proportion to the change, and always run the complete regression
suite before verification or archive:

```bash
python3 -m unittest discover -s tests -v
openspec validate <change-name> --strict --json
```

Validate each changed main spec with `openspec validate <spec-id> --strict
--json`. Installation-sensitive changes must also be tested from a temporary
source copy and isolated environment so no `build/` or `*.egg-info` artifacts
are left in the project root.

For an empty scaffold, use `openspec status --change <change-name> --json` and
create artifacts in dependency order. Validate that change after it contains
delta specs; do not use all-change validation as a precondition for creating
its first artifact.

## Repository safety

- Inspect `git status --short` before editing.
- Preserve unrelated user changes.
- Do not overwrite or delete existing files without explicit authorization.
- Do not use destructive Git commands.
