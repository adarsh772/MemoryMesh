import type { ApiConfig } from "../api";
import type { EntityHistoryController } from "../hooks/useEntityHistory";
import { EntityHeader } from "../components/EntityHeader";
import { EntitySearchForm } from "../components/EntitySearchForm";
import { FactGraph } from "../components/FactGraph";
import {
  EmptyState,
  ErrorNotice,
  LoadingState,
  NotConnected,
} from "../components/States";

interface GraphPageProps {
  config: ApiConfig;
  history: EntityHistoryController;
}

export function GraphPage({ config, history }: GraphPageProps) {
  return (
    <section className="page" aria-labelledby="graph-title">
      <header className="page-head">
        <div>
          <p className="eyebrow">Topology</p>
          <h1 id="graph-title">Graph view</h1>
          <p className="page-lede">
            The same entity history as the Timeline tab, laid out as attribute
            lanes with relation edges. No graph library, no external requests.
          </p>
        </div>
      </header>

      {!config.apiKey ? <NotConnected /> : null}

      {config.apiKey ? (
        <EntitySearchForm
          initialEntity={history.query?.entity ?? ""}
          initialEntityType={history.query?.entityType ?? ""}
          loading={history.loading}
          submitLabel="Load graph"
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
        <LoadingState label="Loading fact graph…" />
      ) : null}

      {history.data ? (
        <>
          <EntityHeader
            entity={history.data.entity}
            total={history.data.total}
          />
          {history.data.facts.length === 0 ? (
            <EmptyState title="Nothing to graph yet">
              <p>
                This entity exists, but no facts have been recorded. Load a
                different entity or wait for writes to be processed.
              </p>
            </EmptyState>
          ) : (
            <FactGraph history={history.data} />
          )}
        </>
      ) : null}

      {config.apiKey &&
      !history.data &&
      !history.loading &&
      !history.error ? (
        <EmptyState title="No graph loaded">
          <p>
            Enter an entity name or UUID above. The graph reuses the history
            loaded on the Timeline tab, so switching tabs never refetches the
            same entity.
          </p>
        </EmptyState>
      ) : null}
    </section>
  );
}
