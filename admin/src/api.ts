import type {
  ConflictList,
  ConflictResolved,
  EntityHistory,
  ResolutionAction,
  StatsResponse,
  WhoAmI,
} from "./types";

export interface ApiConfig {
  baseUrl: string;
  apiKey: string;
}

export interface UiError {
  message: string;
  requestId: string | null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly requestId: string | null;

  constructor(status: number, detail: string, requestId: string | null = null) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.requestId = requestId;
  }
}

const REQUEST_TIMEOUT_MS = 20_000;

/**
 * Normalize a user-entered base URL. Empty values fall back to the origin the
 * console is served from, which is the production (same-origin) deployment.
 */
export function normalizeBaseUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) {
    return window.location.origin;
  }

  let candidate = trimmed;
  if (candidate.startsWith("/")) {
    candidate = new URL(candidate, window.location.origin).href;
  } else if (!/^https?:\/\//i.test(candidate)) {
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(candidate)) {
      throw new Error("API base URL must use http or https.");
    }
    const isLocal = /^(localhost|127\.0\.0\.1|\[::1\])(?::|\/|$)/i.test(candidate);
    candidate = `${isLocal ? "http" : "https"}://${candidate}`;
  }

  let url: URL;
  try {
    url = new URL(candidate);
  } catch {
    throw new Error(
      "Enter a valid API base URL, for example http://localhost:8000.",
    );
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("API base URL must use http or https.");
  }

  const path = url.pathname.replace(/\/+$/, "");
  return `${url.origin}${path === "/" ? "" : path}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function fallbackString(value: unknown): string {
  try {
    const encoded = JSON.stringify(value);
    return encoded ?? String(value);
  } catch {
    return String(value);
  }
}

const MAX_ERROR_DETAIL = 1200;

function clipDetail(value: string): string {
  return value.length <= MAX_ERROR_DETAIL
    ? value
    : `${value.slice(0, MAX_ERROR_DETAIL)}…`;
}

function extractDetail(payload: unknown, fallback: string): string {
  if (typeof payload === "string" && payload.trim()) {
    return clipDetail(payload.trim());
  }
  if (!isRecord(payload)) {
    return fallback;
  }
  const detail = payload.detail;
  if (typeof detail === "string" && detail.trim()) {
    return clipDetail(detail.trim());
  }
  if (Array.isArray(detail)) {
    const messages = detail.map((entry) => {
      if (isRecord(entry)) {
        const location = Array.isArray(entry.loc) ? entry.loc.join(".") : "";
        const message =
          typeof entry.msg === "string" ? entry.msg : fallbackString(entry);
        return location ? `${location}: ${message}` : message;
      }
      return typeof entry === "string" ? entry : fallbackString(entry);
    });
    if (messages.length > 0) {
      return clipDetail(messages.join("; "));
    }
  }
  if (detail !== undefined) {
    return clipDetail(fallbackString(detail));
  }
  return fallback;
}

interface RequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
  signal?: AbortSignal;
}

async function request<T>(
  config: ApiConfig,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const baseUrl = normalizeBaseUrl(config.baseUrl);
  const url = `${baseUrl}${path}`;
  const headers = new Headers({ Accept: "application/json" });
  if (config.apiKey) {
    headers.set("Authorization", `Bearer ${config.apiKey}`);
  }
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, REQUEST_TIMEOUT_MS);
  const forwardAbort = () => controller.abort();
  options.signal?.addEventListener("abort", forwardAbort);
  if (options.signal?.aborted) {
    controller.abort();
  }

  try {
    const response = await fetch(url, {
      method: options.method ?? "GET",
      headers,
      body:
        options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: "no-store",
      signal: controller.signal,
    });

    const requestId = response.headers.get("x-request-id");
    const text = await response.text();
    let payload: unknown = null;
    if (text) {
      try {
        payload = JSON.parse(text) as unknown;
      } catch {
        payload = text;
      }
    }

    if (!response.ok) {
      throw new ApiError(
        response.status,
        extractDetail(payload, `Request failed with status ${response.status}.`),
        requestId,
      );
    }

    if (response.status === 204) {
      return undefined as T;
    }
    return payload as T;
  } catch (error) {
    if (error instanceof ApiError) {
      throw error;
    }
    if (options.signal?.aborted) {
      throw error;
    }
    if (timedOut) {
      throw new ApiError(
        0,
        `Request timed out after ${REQUEST_TIMEOUT_MS / 1000} seconds.`,
      );
    }
    throw new ApiError(
      0,
      `Network error: could not reach ${baseUrl}. Check the base URL, that the API is running, and CORS if the console is served from another origin.`,
    );
  } finally {
    window.clearTimeout(timer);
    options.signal?.removeEventListener("abort", forwardAbort);
  }
}

export function toUiError(error: unknown): UiError {
  if (error instanceof ApiError) {
    return { message: error.detail, requestId: error.requestId };
  }
  if (error instanceof Error) {
    return { message: error.message, requestId: null };
  }
  return { message: "An unexpected error occurred.", requestId: null };
}

export function getWhoAmI(config: ApiConfig, signal?: AbortSignal): Promise<WhoAmI> {
  return request<WhoAmI>(config, "/v1/whoami", { signal });
}

export function getStats(
  config: ApiConfig,
  days: number,
  signal?: AbortSignal,
): Promise<StatsResponse> {
  return request<StatsResponse>(config, `/v1/stats?days=${days}`, { signal });
}

export function getOpenConflicts(
  config: ApiConfig,
  signal?: AbortSignal,
): Promise<ConflictList> {
  return request<ConflictList>(config, "/v1/conflicts?status=open&limit=100", {
    signal,
  });
}

export function resolveConflict(
  config: ApiConfig,
  conflictId: string,
  action: ResolutionAction,
  reason: string,
  signal?: AbortSignal,
): Promise<ConflictResolved> {
  return request<ConflictResolved>(
    config,
    `/v1/conflicts/${encodeURIComponent(conflictId)}/resolve`,
    {
      method: "POST",
      body: { action, reason },
      signal,
    },
  );
}

export interface HistoryQuery {
  entity: string;
  entityType: string;
}

export function getEntityHistory(
  config: ApiConfig,
  query: HistoryQuery,
  signal?: AbortSignal,
): Promise<EntityHistory> {
  const params = new URLSearchParams();
  if (query.entityType.trim()) {
    params.set("entity_type", query.entityType.trim());
  }
  const paramsText = params.toString();
  const suffix = paramsText ? `?${paramsText}` : "";
  return request<EntityHistory>(
    config,
    `/v1/entities/${encodeURIComponent(query.entity.trim())}/history${suffix}`,
    { signal },
  );
}

const STORAGE_BASE = "memorymesh.admin.baseUrl";
const STORAGE_KEY = "memorymesh.admin.apiKey";

export function loadStoredConfig(): ApiConfig {
  const fallback: ApiConfig = {
    baseUrl: window.location.origin,
    apiKey: "",
  };
  try {
    const storedBase = window.localStorage.getItem(STORAGE_BASE)?.trim();
    const storedKey = window.localStorage.getItem(STORAGE_KEY)?.trim();
    let baseUrl = storedBase || fallback.baseUrl;
    if (storedBase) {
      try {
        baseUrl = normalizeBaseUrl(storedBase);
      } catch {
        baseUrl = storedBase;
      }
    }
    return { baseUrl, apiKey: storedKey || "" };
  } catch {
    return fallback;
  }
}

export function saveStoredConfig(config: ApiConfig): void {
  try {
    window.localStorage.setItem(STORAGE_BASE, config.baseUrl);
    window.localStorage.setItem(STORAGE_KEY, config.apiKey);
  } catch {
    // Storage can be unavailable (private mode, quota). The app still works
    // for the current page session.
  }
}

export function clearStoredApiKey(): void {
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignore storage failures.
  }
}
