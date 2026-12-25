import { useCallback, useEffect, useRef, useState } from "react";
import {
  getEntityHistory,
  toUiError,
  type ApiConfig,
  type HistoryQuery,
  type UiError,
} from "../api";
import type { EntityHistory } from "../types";

export interface EntityHistoryController {
  query: HistoryQuery | null;
  data: EntityHistory | null;
  loading: boolean;
  error: UiError | null;
  load: (query: HistoryQuery) => void;
  retry: () => void;
}

/**
 * Loads entity history once and shares the result between the Timeline and
 * Graph tabs, so the graph always renders exactly the data shown in the
 * timeline.
 */
export function useEntityHistory(config: ApiConfig): EntityHistoryController {
  const [query, setQuery] = useState<HistoryQuery | null>(null);
  const [data, setData] = useState<EntityHistory | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<UiError | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(
    (next: HistoryQuery) => {
      abortRef.current?.abort();
      setQuery(next);

      if (!config.apiKey) {
        abortRef.current = null;
        setData(null);
        setLoading(false);
        setError({
          message: "Connect an API key before loading entity history.",
          requestId: null,
        });
        return;
      }

      const controller = new AbortController();
      abortRef.current = controller;
      setData(null);
      setError(null);
      setLoading(true);

      getEntityHistory(config, next, controller.signal)
        .then((result) => {
          if (abortRef.current !== controller) {
            return;
          }
          setData(result);
          setLoading(false);
        })
        .catch((caught: unknown) => {
          if (controller.signal.aborted || abortRef.current !== controller) {
            return;
          }
          setError(toUiError(caught));
          setData(null);
          setLoading(false);
        });
    },
    [config],
  );

  const retry = useCallback(() => {
    if (query) {
      load(query);
    }
  }, [load, query]);

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setQuery(null);
    setData(null);
    setError(null);
    setLoading(false);
  }, [config]);

  useEffect(
    () => () => {
      abortRef.current?.abort();
    },
    [],
  );

  return { query, data, loading, error, load, retry };
}
