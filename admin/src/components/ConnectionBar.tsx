import {
  useEffect,
  useId,
  useState,
  type FormEvent,
} from "react";
import {
  normalizeBaseUrl,
  type ApiConfig,
} from "../api";
import type { WhoAmI } from "../types";
import { formatLabel, shortId } from "../format";

export type ConnectionState =
  | { status: "idle" }
  | { status: "checking" }
  | { status: "connected"; whoami: WhoAmI }
  | { status: "error"; message: string };

interface ConnectionBarProps {
  config: ApiConfig;
  connection: ConnectionState;
  onConnect: (next: ApiConfig) => void;
  onClearKey: () => void;
  onRetry: () => void;
}

export function ConnectionBar({
  config,
  connection,
  onConnect,
  onClearKey,
  onRetry,
}: ConnectionBarProps) {
  const id = useId();
  const [baseUrl, setBaseUrl] = useState(config.baseUrl);
  const [apiKey, setApiKey] = useState(config.apiKey);
  const [showKey, setShowKey] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    setBaseUrl(config.baseUrl);
    setApiKey(config.apiKey);
  }, [config]);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    let normalized: string;
    try {
      normalized = normalizeBaseUrl(baseUrl);
    } catch (caught) {
      setFormError(
        caught instanceof Error ? caught.message : "Invalid API base URL.",
      );
      return;
    }
    setFormError(null);
    setBaseUrl(normalized);
    onConnect({ baseUrl: normalized, apiKey: apiKey.trim() });
  }

  return (
    <section className="connection card" aria-labelledby={`${id}-title`}>
      <div className="connection-heading">
        <div>
          <h2 id={`${id}-title`}>API connection</h2>
          <p>
            The key is kept in this browser&apos;s localStorage and sent only to
            the API base URL below.
          </p>
        </div>
        <StatusPill state={connection} />
      </div>

      <form className="connection-form" onSubmit={handleSubmit} noValidate>
        <label className="field field-base" htmlFor={`${id}-base`}>
          <span>API base URL</span>
          <input
            id={`${id}-base`}
            name="api_base_url"
            type="text"
            inputMode="url"
            value={baseUrl}
            onChange={(event) => {
              setBaseUrl(event.target.value);
              setFormError(null);
            }}
            placeholder="http://localhost:8000"
            autoComplete="off"
            spellCheck={false}
            disabled={connection.status === "checking"}
            aria-describedby={`${id}-hint`}
          />
        </label>

        <label className="field field-key" htmlFor={`${id}-key`}>
          <span>API key (Bearer token)</span>
          <span className="input-with-action">
            <input
              id={`${id}-key`}
              name="api_key"
              type={showKey ? "text" : "password"}
              value={apiKey}
              onChange={(event) => {
                setApiKey(event.target.value);
                setFormError(null);
              }}
              placeholder="mm_…"
              autoComplete="off"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              disabled={connection.status === "checking"}
              aria-describedby={`${id}-hint`}
            />
            <button
              type="button"
              className="btn btn-ghost btn-sm input-action"
              onClick={() => setShowKey((current) => !current)}
              aria-pressed={showKey}
              aria-label={showKey ? "Hide API key" : "Show API key"}
            >
              {showKey ? "Hide" : "Show"}
            </button>
          </span>
        </label>

        <div className="connection-actions">
          <button
            type="submit"
            className="btn btn-primary"
            disabled={connection.status === "checking"}
          >
            {connection.status === "checking" ? "Connecting…" : "Connect"}
          </button>
          {config.apiKey ? (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={onClearKey}
            >
              Clear key
            </button>
          ) : null}
        </div>
      </form>

      <p className="hint" id={`${id}-hint`}>
        Leave the URL empty to use this console&apos;s origin. Changes apply
        after you press Connect. HTTPS is required outside localhost.
      </p>
      {formError ? (
        <p className="field-error" role="alert">
          {formError}
        </p>
      ) : null}

      <div className="connection-status" aria-live="polite">
        <ConnectionDetails state={connection} onRetry={onRetry} />
      </div>
    </section>
  );
}

function StatusPill({ state }: { state: ConnectionState }) {
  const label =
    state.status === "connected"
      ? "Connected"
      : state.status === "checking"
        ? "Checking"
        : state.status === "error"
          ? "Connection failed"
          : "Not connected";
  return (
    <span className={`status-pill status-${state.status}`}>
      <span className="status-dot" aria-hidden="true" />
      {label}
    </span>
  );
}

function ConnectionDetails({
  state,
  onRetry,
}: {
  state: ConnectionState;
  onRetry: () => void;
}) {
  if (state.status === "checking") {
    return (
      <p className="connection-message">
        <span className="spinner spinner-sm" aria-hidden="true" /> Verifying the
        API key with <code>/v1/whoami</code>…
      </p>
    );
  }

  if (state.status === "idle") {
    return (
      <p className="connection-message muted">
        Not connected. Enter a valid API key to load tenant usage and review
        data.
      </p>
    );
  }

  if (state.status === "error") {
    return (
      <div className="connection-error">
        <p className="connection-message">
          <strong>Could not verify this key.</strong> {state.message}
        </p>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onRetry}>
          Retry check
        </button>
      </div>
    );
  }

  const { whoami } = state;
  const canWrite =
    whoami.scopes.includes("write") || whoami.scopes.includes("admin");
  const tenantMismatch = whoami.db_tenant_id !== whoami.tenant_id;

  return (
    <div className="connection-connected">
      <dl className="connection-details">
        <div>
          <dt>Tenant</dt>
          <dd>
            <code title={whoami.tenant_id}>{shortId(whoami.tenant_id, 14)}</code>
          </dd>
        </div>
        <div>
          <dt>Key</dt>
          <dd>
            <code title={whoami.key_id}>{shortId(whoami.key_id, 14)}</code>
          </dd>
        </div>
        <div>
          <dt>Scopes</dt>
          <dd className="scope-list">
            {whoami.scopes.length > 0
              ? whoami.scopes.map((scope) => (
                  <span className="chip chip-neutral" key={scope}>
                    {formatLabel(scope)}
                  </span>
                ))
              : "—"}
          </dd>
        </div>
      </dl>
      {!canWrite ? (
        <p className="connection-message muted">
          This key has no write scope, so conflict resolutions will be rejected.
        </p>
      ) : null}
      {tenantMismatch ? (
        <p className="connection-message connection-warning" role="alert">
          Tenant context mismatch: the key resolves to{" "}
          <code title={whoami.tenant_id}>{shortId(whoami.tenant_id, 14)}</code>{" "}
          but the database session reports{" "}
          <code title={whoami.db_tenant_id}>
            {shortId(whoami.db_tenant_id, 14)}
          </code>
          . Stop and check the deployment before making changes.
        </p>
      ) : null}
    </div>
  );
}
