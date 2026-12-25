import type { ReactNode } from "react";
import type { UiError } from "../api";

export function LoadingState({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="state-card" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

interface ErrorNoticeProps {
  error: UiError;
  title?: string;
  onRetry?: () => void;
  retrying?: boolean;
}

export function ErrorNotice({
  error,
  title = "Request failed",
  onRetry,
  retrying = false,
}: ErrorNoticeProps) {
  return (
    <div className="notice notice-error" role="alert">
      <div className="notice-body">
        <strong>{title}</strong>
        <p>{error.message}</p>
        {error.requestId ? (
          <p className="notice-detail">
            Request ID: <code>{error.requestId}</code>
          </p>
        ) : null}
      </div>
      {onRetry ? (
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onRetry}
          disabled={retrying}
        >
          {retrying ? "Retrying…" : "Try again"}
        </button>
      ) : null}
    </div>
  );
}

interface EmptyStateProps {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  tone?: "neutral" | "success";
}

export function EmptyState({
  title,
  children,
  action,
  tone = "neutral",
}: EmptyStateProps) {
  return (
    <div className={`empty-state empty-${tone}`}>
      <div className="empty-mark" aria-hidden="true">
        {tone === "success" ? "✓" : "◇"}
      </div>
      <div>
        <h3>{title}</h3>
        {children ? <div className="empty-copy">{children}</div> : null}
        {action ? <div className="empty-action">{action}</div> : null}
      </div>
    </div>
  );
}

export function NotConnected() {
  return (
    <EmptyState title="Not connected">
      <p>
        Enter the API base URL and a Bearer API key in the connection panel
        above, then press <strong>Connect</strong>. The key is stored only in
        this browser.
      </p>
    </EmptyState>
  );
}
