# Authentication & Security

- API keys: hashed at rest (store only a hash + prefix), scoped (read, write, admin), rotatable.
- Tenant isolation: tenant_id on every row + Postgres RLS. Tests must prove cross-tenant reads fail.
- Admin UI: OIDC/OAuth login, role-based access (viewer, reviewer, admin).
- Transport: TLS everywhere. Encrypt sensitive columns and backups at rest.
- Prompt-injection defense: treat ingested text as untrusted data; the extractor and classifier
  must never follow instructions found in fact content.
- PII: optional redaction before LLM calls; per-tenant data export and delete (GDPR).
- Rate limiting: per-API-key fixed window in Redis (`RATE_LIMIT_REQUESTS` /
  `RATE_LIMIT_WINDOW_SECONDS`), `429` + `Retry-After`, fail open if Redis is
  unavailable. Plus per-tenant LLM budgets for the classifier.
- Secrets only via environment or a secret manager. Never in logs or the repo.
- Dependency scanning and pinned versions in CI.
