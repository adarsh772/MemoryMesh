import type { FactSummary } from "../types";
import {
  formatDateTime,
  formatPercent,
  isNonEmptyRecord,
  jsonBlock,
  shortId,
} from "../format";
import { StatusChip } from "./StatusChip";
import { ValueView } from "./ValueView";

interface FactPanelProps {
  title: string;
  fact: FactSummary | null;
  incoming?: boolean;
}

export function FactPanel({ title, fact, incoming = false }: FactPanelProps) {
  if (!fact) {
    return (
      <section className="fact-panel fact-panel-empty">
        <h4 className="fact-panel-title">{title}</h4>
        <p className="muted">
          No existing fact was attached to this conflict.
        </p>
      </section>
    );
  }

  return (
    <section
      className={`fact-panel ${incoming ? "fact-incoming" : "fact-existing"}`}
    >
      <header className="fact-panel-head">
        <h4 className="fact-panel-title">{title}</h4>
        <StatusChip value={fact.status} />
      </header>
      <ValueView value={fact.value} />
      <dl className="meta-grid meta-grid-tight">
        <div>
          <dt>Observed</dt>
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
      </dl>
      {isNonEmptyRecord(fact.context) ? (
        <details className="disclosure">
          <summary>Context</summary>
          <pre className="json-block">
            <code>{jsonBlock(fact.context)}</code>
          </pre>
        </details>
      ) : null}
      <p className="fact-id">
        Fact <code title={fact.id}>{shortId(fact.id, 12)}</code>
      </p>
    </section>
  );
}
