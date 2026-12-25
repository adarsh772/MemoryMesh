import type { EntityRead } from "../types";
import { formatDateTime, shortId } from "../format";

interface EntityHeaderProps {
  entity: EntityRead;
  total: number;
}

export function EntityHeader({ entity, total }: EntityHeaderProps) {
  return (
    <section className="entity-summary card" aria-label="Entity summary">
      <div className="entity-summary-main">
        <p className="eyebrow">Entity</p>
        <h2>{entity.name}</h2>
        <p className="entity-sub">
          <span className="chip chip-info">{entity.type}</span>
          <span className="entity-facts">
            {total} {total === 1 ? "fact" : "facts"}
          </span>
        </p>
      </div>
      <dl className="meta-grid entity-meta">
        <div>
          <dt>ID</dt>
          <dd>
            <code title={entity.id}>{shortId(entity.id, 14)}</code>
          </dd>
        </div>
        <div>
          <dt>External ref</dt>
          <dd>{entity.external_ref || "—"}</dd>
        </div>
        <div>
          <dt>Created</dt>
          <dd>
            <time dateTime={entity.created_at}>
              {formatDateTime(entity.created_at)}
            </time>
          </dd>
        </div>
      </dl>
    </section>
  );
}
