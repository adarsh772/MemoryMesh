import { useEffect, useState } from "react";
import {
  getStats,
  toUiError,
  type ApiConfig,
  type UiError,
} from "../api";
import type { StatsResponse } from "../types";
import {
  formatDateTime,
  formatNumber,
  shortId,
} from "../format";
import { ErrorNotice, LoadingState, NotConnected } from "../components/States";

const DAY_OPTIONS = [7, 30, 90] as const;

interface StatsPageProps {
  config: ApiConfig;
  active: boolean;
}

export function StatsPage({ config, active }: StatsPageProps) {
  const [days, setDays] = useState<number>(30);
  const [data, setData] = useState<StatsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<UiError | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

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

    getStats(config, days, controller.signal)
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
  }, [config, days, reloadToken, active]);

  const metrics = data
    ? [
        {
          label: "DAU",
          value: data.dau,
          hint: "Distinct API keys in the last 24 hours",
          tone: "accent",
        },
        {
          label: "Active keys",
          value: data.active_api_keys,
          hint: `Distinct keys in the last ${data.days} days`,
          tone: "info",
        },
        {
          label: "Facts added",
          value: data.facts_added,
          hint: "POST /v1/facts requests in the window",
          tone: "violet",
        },
        {
          label: "Queries",
          value: data.queries,
          hint: "POST /v1/query requests in the window",
          tone: "info",
        },
        {
          label: "Conflicts resolved",
          value: data.conflicts_resolved,
          hint: "Resolve requests in the window",
          tone: "warning",
        },
        {
          label: "Total requests",
          value: data.total_requests,
          hint: "All recorded usage events",
          tone: "neutral",
        },
      ]
    : [];

  return (
    <section className="page" aria-labelledby="stats-title">
      <header className="page-head">
        <div>
          <p className="eyebrow">Overview</p>
          <h1 id="stats-title">Usage &amp; stats</h1>
          <p className="page-lede">
            Tenant usage from the backend&apos;s usage ledger.
          </p>
        </div>
        <div className="page-actions">
          <label className="inline-field">
            <span>Window</span>
            <select
              value={days}
              onChange={(event) => setDays(Number(event.target.value))}
              disabled={loading}
            >
              {DAY_OPTIONS.map((option) => (
                <option key={option} value={option}>
                  Last {option} days
                </option>
              ))}
            </select>
          </label>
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

      {config.apiKey && error ? (
        <ErrorNotice
          error={error}
          title="Could not load stats"
          onRetry={() => setReloadToken((value) => value + 1)}
          retrying={loading}
        />
      ) : null}

      {config.apiKey && loading && !data ? (
        <LoadingState label="Loading usage statistics…" />
      ) : null}

      {data ? (
        <>
          <div className="metrics" aria-label="Usage statistics">
            {metrics.map((metric) => (
              <div
                className={`metric card metric-${metric.tone}`}
                key={metric.label}
              >
                <p className="metric-label">{metric.label}</p>
                <p className="metric-value">{formatNumber(metric.value)}</p>
                <p className="metric-hint">{metric.hint}</p>
              </div>
            ))}
          </div>

          {data.total_requests === 0 ? (
            <p className="inline-note">
              No usage has been recorded in this window yet.
            </p>
          ) : null}

          <section className="window-card card" aria-label="Reporting window">
            <h2>Reporting window</h2>
            <dl className="meta-grid">
              <div>
                <dt>Tenant</dt>
                <dd>
                  <code title={data.tenant_id}>
                    {shortId(data.tenant_id, 14)}
                  </code>
                </dd>
              </div>
              <div>
                <dt>Days</dt>
                <dd>{data.days}</dd>
              </div>
              <div>
                <dt>Since</dt>
                <dd>
                  <time dateTime={data.since}>{formatDateTime(data.since)}</time>
                </dd>
              </div>
              <div>
                <dt>Until</dt>
                <dd>
                  <time dateTime={data.until}>{formatDateTime(data.until)}</time>
                </dd>
              </div>
            </dl>
          </section>
        </>
      ) : null}
    </section>
  );
}
