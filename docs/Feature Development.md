# Feature Development Workflow

1. Read the relevant docs (PRD, ARCHITECTURE, DATABASE).
2. Write a short plan: files to touch, migration needed, risks.
3. Write failing tests first (unit + integration).
4. Implement the smallest change that passes.
5. Add metrics and structured logging (IDs only).
6. Update API/DATABASE docs if contracts changed.
7. Run: pytest, ruff, mypy. All must pass.
8. Small commits, message format: `feat(engine): close validity window on replace`.

## Checklist

- [ ] tenant_id enforced - [ ] idempotent - [ ] append-only - [ ] audit row written
- [ ] no LLM on read path - [ ] tests added
