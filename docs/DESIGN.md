# Design

## Principles

Correctness over cleverness. Explainable by default. Cheap reads, async writes.

## Admin UI (React)

- Graph view: entities as nodes, edges for supersedes / contradicts / depends_on.
- Timeline view: a fact's validity windows for one attribute.
- Review queue: low-confidence conflicts with Approve / Reject / Keep both.
- Stats page: visitors, API calls, facts stored, conflicts resolved.

## UX rules

- Always show source, confidence, and date next to a fact.
- Show history and open conflicts alongside the current answer.
- Destructive actions need confirmation; none delete data (only close validity).

## Developer experience

Three-line quickstart: add a fact, query it, view history.
