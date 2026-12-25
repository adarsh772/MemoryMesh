import { useMemo } from "react";
import type { ApiConfig } from "../api";
import type { EntityHistoryController } from "../hooks/useEntityHistory";
import type { HistoryFact } from "../types";
import {
  formatDateTime,
  formatPercent,
  isNonEmptyRecord,
  jsonBlock,
  shortId,
} from "../format";
import { EntityHeader } from "../components/EntityHeader";
import { EntitySearchForm } from "../components/EntitySearchForm";
import { StatusChip } from "../components/StatusChip";
import { ValueView } from "../components/ValueView";
import {
  EmptyState,
  ErrorNotice,
  LoadingState,
  NotConnected,
} from "../components/States";

interface TimelinePageProps {
  config: ApiConfig;
  history: EntityHistoryController;
}

function observedTime(fact: HistoryFact): number {
  const parsed = Date.parse(fact.observed_at);
  return Number.isNaN(parsed) ? 0 : parsed;
}

export function TimelinePage({ config, history }: TimelinePageProps) {
  const sortedFacts = useMemo(() => {
    const facts = history.data?.facts ?? [];
    return [...facts].sort((a, b) => {
      const byTime = observedTime(a) - observedTime(b);
      return byTime !== 0 ? byTime : a.id.localeCompare(b.id);
    });
  }, [history.data]);

  return (
    <section className="page" aria-labelledby="timeline-title">
      <header className="page-head">
        <div>
          <p className="eyebrow">History</p>
          <h1 id="timeline-title">Entity timeline</h1>
          <p className="page-lede">
            Append-only facts ordered by <code>valid_from</code>, with the
            decisions and relations that explain them.
          </p>
        </div>
      </header>

      {!config.apiKey ? <NotConnected /> : null}

      {config.apiKey ? (
        <EntitySearchForm
          initialEntity={history.query?.entity ?? ""}
          initialEntityType={history.query?.entityType ?? ""}
          loading={history.loading}
          submitLabel="Load history"
          onSubmit={(entity, entityType) =>
            history.load({ entity, entityType })
          }
        />
      ) : null}

      {config.apiKey && history.error ? (
        <ErrorNotice
          error={history.error}
          title="Could not load this entity"
          onRetry={history.retry}
          retrying={history.loading}
        />
      ) : null}

      {config.apiKey && history.loading ? (
        <LoadingState label="Loading entity history…" />
      ) : null}

      {history.data ? (
        <>
          <EntityHeader
            entity={history.data.entity}
            total={history.data.total}
          />

          {sortedFacts.length === 0 ? (
            <EmptyState title="No facts recorded">
              <p>
                This entity exists, but it has no facts yet. Facts appear here
                after writes are processed by the queue.
              </p>
            </EmptyState>
          ) : (
            <ol className="timeline" aria-label="Fact timeline">
              {sortedFacts.map((fact) => (
                <TimelineFact key={fact.id} fact={fact} />
              ))}
            </ol>
          )}
        </>
      ) : null}

      {config.apiKey &&
      !history.data &&
      !history.loading &&
      !history.error ? (
        <EmptyState title="Load an entity">
          <p>
            Enter an entity name or UUID above to see its full fact history,
            decision audit, and relations.
          </p>
        </EmptyState>
      ) : null}
    </section>
  );
}

function TimelineFact({ fact }: { fact: HistoryFact }) {
  return (
    <li className="timeline-item">
      <span className="timeline-dot" aria-hidden="true" />
      <article className="fact-card card">
        <header className="fact-card-head">
          <div>
            <p className="eyebrow">Attribute</p>
            <h2>{fact.attribute}</h2>
          </div>
          <div className="fact-card-tags">
            <StatusChip value={fact.status} />
            <time dateTime={fact.observed_at} className="fact-observed">
              {formatDateTime(fact.observed_at)}
            </time>
          </div>
        </header>

        <ValueView value={fact.value} />

        <dl className="meta-grid">
          <div>
            <dt>Observed (valid from)</dt>
            <dd>
              <time dateTime={fact.observed_at}>
                {formatDateTime(fact.observed_at)}
              </time>
            </dd>
          </div>
          <div>
            <dt>Valid until</dt>
            <dd>
              {fact.valid_to ? (
                <time dateTime={fact.valid_to}>
                  {formatDateTime(fact.valid_to)}
                </time>
              ) : (
                <span className="open-ended">Open</span>
              )}
            </dd>
          </div>
          <div>
            <dt>Confidence</dt>
            <dd>{formatPercent(fact.confidence)}</dd>
          </div>
          <div>
            <dt>Asserted by</dt>
            <dd>{fact.asserted_by || "—"}</dd>
          </div>
          <div>
            <dt>Source</dt>
            <dd>
              {fact.source_id ? (
                <code title={fact.source_id}>{shortId(fact.source_id)}</code>
              ) : (
                "—"
              )}
            </dd>
          </div>
          <div>
            <dt>Fact ID</dt>
            <dd>
              <code title={fact.id}>{shortId(fact.id, 12)}</code>
            </dd>
          </div>
        </dl>

        {isNonEmptyRecord(fact.context) ? (
          <details className="disclosure">
            <summary>Context</summary>
            <pre className="json-block">
              <code>{jsonBlock(fact.context)}</code>
            </pre>
          </details>
        ) : null}

        {fact.decisions.length > 0 ? (
          <section className="sub-section" aria-label="Decision audit">
            <h3>
              Decisions <span className="count">{fact.decisions.length}</span>
            </h3>
            <ol className="decision-list">
              {fact.decisions.map((decision) => (
                <li className="decision" key={decision.id}>
                  <div className="decision-head">
                    <StatusChip value={decision.action} />
                    <span className="muted">
                      {decision.method}
                      {decision.model ? ` · ${decision.model}` : ""}
                    </span>
                    <time dateTime={decision.created_at}>
                      {formatDateTime(decision.created_at)}
                    </time>
                  </div>
                  <p>{decision.reason}</p>
                </li>
              ))}
            </ol>
          </section>
        ) : null}

        {fact.relations.length > 0 ? (
          <section className="sub-section" aria-label="Fact relations">
            <h3>
              Relations <span className="count">{fact.relations.length}</span>
            </h3>
            <ul className="relation-list">
              {fact.relations.map((relation) => (
                <li
                  key={`${relation.direction}-${relation.type}-${relation.other_fact_id}`}
                >
                  <span
                    className="relation-direction"
                    aria-label={relation.direction}
                    title={
                      relation.direction === "outgoing"
                        ? "This fact points to the other fact"
                        : "The other fact points to this fact"
                    }
                  >
                    {relation.direction === "outgoing" ? "→" : "←"}
                  </span>
                  <StatusChip value={relation.type} />
                  <span className="muted">
                    {relation.direction === "outgoing" ? "to" : "from"} fact{" "}
                    <code title={relation.other_fact_id}>
                      {shortId(relation.other_fact_id, 12)}
                    </code>
                  </span>
                  <time dateTime={relation.created_at}>
                    {formatDateTime(relation.created_at)}
                  </time>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </article>
    </li>
  );
}
