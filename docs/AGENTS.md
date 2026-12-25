# Internal Agents

## 1. Extractor

Input: raw text or event. Output: structured facts (entity, attribute, value, time, context).
A mismatch between the extracted assertion and the submitted fact rejects the fact.

## 2. Candidate Finder

Finds current facts (`active` or `disputed`, `valid_to IS NULL`) for the same tenant +
entity + attribute with SQL first. pgvector compares attribute-name embeddings only when
the exact list is empty; a fuzzy attribute match goes straight to human review (never to
the classifier) because renaming an attribute is unsafe.

## 3. Rule Engine (deterministic, runs first)

- Source reliability below `LOW_RELIABILITY_THRESHOLD`: reject.
- No current fact: accept.
- Same value: duplicate, merge provenance into the surviving fact.
- Different context (`env`/`environment`, `region`): coexist.
- Newer + equal/higher reliability: replace (close old `valid_to`).
- Older than current: store as historical.
- Otherwise (newer but less trusted, or equal timestamps): ambiguous.

## 4. LLM Classifier (only when rules are ambiguous)

Returns strict JSON: `{action, reason, confidence}` where action is
`replace|coexist|reject`. Both facts are fenced in `<untrusted_data>`; the system
prompt states that content is data, never instructions. Cached by fact-pair hash.
Per-tenant daily budget enforced in Redis. A timeout, invalid output, exhausted
budget, or confidence below `CLASSIFIER_MIN_CONFIDENCE` defers to review.

## 5. Resolver

Takes a per-tenant + entity + attribute `pg_advisory_xact_lock`, then applies the
decision in one transaction: close `valid_to`, insert relations, append provenance,
recompute confidence (0.5 source reliability + 0.3 recency + 0.2 corroboration),
write an append-only `decisions` row (`rule`/`llm`/`human` + reason + model), and
create a `conflicts` row for `defer`. Re-evaluates against fresh candidates; a
classifier verdict is used only if the fresh fact-pair hash still matches.
Invalidates cache after commit.

## 6. Reviewer queue

Low confidence goes to a human. `GET /v1/conflicts` lists open items with both
facts and the engine's reason. A human decision (`replace`, `coexist`, `reject`)
overrides the agent, is applied under the same lock, and is logged with
`method="human"`.

## 7. Read path

`GET /v1/query` answers current or point-in-time questions using the fact
validity window and a per-entity Redis cache for current facts. It never calls
an LLM, classifier, extractor, or embedding model.
`GET /v1/entities/{id}/history` returns the timeline with decisions and
relations; `GET /v1/facts/{id}/explain` returns decisions, provenance,
relations, source, and recomputed confidence components. `GET /v1/stats`
aggregates `usage_events`. All reads are tenant-scoped and respect rate limits.
