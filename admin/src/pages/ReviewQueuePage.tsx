import { useEffect, useId, useState, type FormEvent } from "react";
import {
  getOpenConflicts,
  resolveConflict,
  toUiError,
  type ApiConfig,
  type UiError,
} from "../api";
import type {
  ConflictList,
  ConflictRead,
  ResolutionAction,
} from "../types";
import {
  formatDateTime,
  formatLabel,
  shortId,
} from "../format";
import { ErrorNotice, EmptyState, LoadingState, NotConnected } from "../components/States";
import { FactPanel } from "../components/FactPanel";
import { StatusChip } from "../components/StatusChip";

const ACTIONS: {
  value: ResolutionAction;
  label: string;
  description: string;
}[] = [
  {
    value: "replace",
    label: "Replace",
    description: "Close the existing fact and activate the incoming one.",
  },
  {
    value: "coexist",
    label: "Coexist",
    description: "Keep both facts active side by side.",
  },
  {
    value: "reject",
    label: "Reject",
    description: "Reject the incoming fact and keep the existing one.",
  },
];

interface ReviewQueuePageProps {
  config: ApiConfig;
  active: boolean;
}

export function ReviewQueuePage({ config, active }: ReviewQueuePageProps) {
  const [data, setData] = useState<ConflictList | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<UiError | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (!active) {
      return;
    }
    if (!config.apiKey) {
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }

    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setData(null);

    getOpenConflicts(config, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) {
          return;
        }
        setData(result);
        setLoading(false);
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        setError(toUiError(caught));
        setLoading(false);
      });

    return () => controller.abort();
  }, [config, reloadToken, active]);

  useEffect(() => {
    setNotice(null);
  }, [config]);

  function handleResolved(action: ResolutionAction) {
    setNotice(`Resolution saved as ${formatLabel(action)}.`);
    setReloadToken((value) => value + 1);
  }

  return (
    <section className="page" aria-labelledby="review-title">
      <header className="page-head">
        <div>
          <p className="eyebrow">Human review</p>
          <h1 id="review-title">Review queue</h1>
          <p className="page-lede">
            Contradictions the engine could not settle deterministically or with
            the classifier. Every resolution is audited with your reason.
          </p>
        </div>
        <div className="page-actions">
          {data ? (
            <span className="queue-count">
              <strong>{data.total}</strong> open
            </span>
          ) : null}
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => setReloadToken((value) => value + 1)}
            disabled={loading || !config.apiKey}
          >
            Refresh
          </button>
        </div>
      </header>

      {!config.apiKey ? <NotConnected /> : null}

      {notice ? (
        <div className="notice notice-success" role="status">
          <span className="notice-icon" aria-hidden="true">
            ✓
          </span>
          <p>{notice}</p>
        </div>
      ) : null}

      {config.apiKey && error ? (
        <ErrorNotice
          error={error}
          title="Could not load the review queue"
          onRetry={() => setReloadToken((value) => value + 1)}
          retrying={loading}
        />
      ) : null}

      {config.apiKey && loading && !data ? (
        <LoadingState label="Loading open conflicts…" />
      ) : null}

      {data && data.items.length === 0 ? (
        <EmptyState title="Review queue is clear" tone="success">
          <p>No open conflicts match <code>status=open</code>.</p>
        </EmptyState>
      ) : null}

      {data && data.items.length > 0 ? (
        <>
          {data.total > data.items.length ? (
            <p className="inline-note">
              Showing the first {data.items.length} of {data.total} open
              conflicts. This console requests <code>limit=100</code>; use the
              API to page through the rest.
            </p>
          ) : null}
          <div className="conflict-list">
            {data.items.map((conflict) => (
              <ConflictCard
                key={conflict.id}
                conflict={conflict}
                config={config}
                onResolved={handleResolved}
              />
            ))}
          </div>
        </>
      ) : null}
    </section>
  );
}

interface ConflictCardProps {
  conflict: ConflictRead;
  config: ApiConfig;
  onResolved: (action: ResolutionAction) => void;
}

export function ConflictCard({
  conflict,
  config,
  onResolved,
}: ConflictCardProps) {
  const id = useId();
  const [action, setAction] = useState<ResolutionAction>("replace");
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [error, setError] = useState<UiError | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = reason.trim();
    if (!trimmed) {
      setFieldError("A human reason is required and is written to the audit log.");
      return;
    }
    setFieldError(null);
    setError(null);
    setSubmitting(true);
    try {
      await resolveConflict(config, conflict.id, action, trimmed);
      onResolved(action);
    } catch (caught) {
      setError(toUiError(caught));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <article className="conflict-card card" aria-labelledby={`${id}-title`}>
      <header className="conflict-head">
        <div>
          <div className="conflict-title-row">
            <h2 id={`${id}-title`}>
              {conflict.entity ?? "Unknown entity"}
            </h2>
            <StatusChip value={conflict.status} />
          </div>
          <p className="conflict-sub">
            <span className="attribute-name">{conflict.attribute}</span>
            <span className="dot" aria-hidden="true">
              ·
            </span>
            Detected by {formatLabel(conflict.method)}
            {conflict.model ? ` (${conflict.model})` : ""}
            <span className="dot" aria-hidden="true">
              ·
            </span>
            <time dateTime={conflict.created_at}>
              {formatDateTime(conflict.created_at)}
            </time>
          </p>
        </div>
        <p className="conflict-id">
          <span className="sr-only">Entity ID</span>
          <code title={conflict.entity_id}>
            {shortId(conflict.entity_id, 12)}
          </code>
        </p>
      </header>

      <div className="conflict-reason">
        <p className="eyebrow">Why it is queued</p>
        <p>{conflict.reason}</p>
      </div>

      <div className="fact-pair">
        <FactPanel title="Incoming fact" fact={conflict.incoming} incoming />
        <FactPanel title="Existing fact" fact={conflict.existing} />
      </div>

      <form className="resolution" onSubmit={handleSubmit} noValidate>
        <fieldset disabled={submitting}>
          <legend>Resolve this conflict</legend>
          <div className="action-grid">
            {ACTIONS.map((option) => (
              <label
                key={option.value}
                className={`action-option ${
                  action === option.value ? "is-selected" : ""
                }`}
              >
                <input
                  type="radio"
                  name={`${id}-action`}
                  value={option.value}
                  checked={action === option.value}
                  onChange={() => setAction(option.value)}
                />
                <span className="action-body">
                  <strong>{option.label}</strong>
                  <small>{option.description}</small>
                </span>
              </label>
            ))}
          </div>

          <label className="field reason-field" htmlFor={`${id}-reason`}>
            <span>Human reason (required)</span>
            <textarea
              id={`${id}-reason`}
              name="reason"
              value={reason}
              onChange={(event) => {
                setReason(event.target.value);
                setFieldError(null);
              }}
              placeholder="Why is this the right resolution? This text is stored in the audit trail."
              maxLength={2000}
              rows={3}
              required
              aria-invalid={fieldError ? true : undefined}
              aria-describedby={`${id}-reason-help`}
            />
          </label>
          <div className="reason-meta">
            <span className="hint" id={`${id}-reason-help`}>
              Required. Written verbatim to the decision audit log.
            </span>
            <span className="char-count">{reason.length}/2000</span>
          </div>
          {fieldError ? (
            <p className="field-error" role="alert">
              {fieldError}
            </p>
          ) : null}
        </fieldset>

        {error ? (
          <ErrorNotice error={error} title="Could not resolve this conflict" />
        ) : null}

        <div className="resolution-actions">
          <button
            type="submit"
            className="btn btn-primary"
            disabled={submitting}
          >
            {submitting
              ? "Resolving…"
              : `Resolve as ${formatLabel(action)}`}
          </button>
        </div>
      </form>
    </article>
  );
}
