import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import {
  ApiError,
  clearStoredApiKey,
  getWhoAmI,
  loadStoredConfig,
  saveStoredConfig,
  toUiError,
  type ApiConfig,
} from "./api";
import {
  ConnectionBar,
  type ConnectionState,
} from "./components/ConnectionBar";
import { useEntityHistory } from "./hooks/useEntityHistory";
import { StatsPage } from "./pages/StatsPage";
import { ReviewQueuePage } from "./pages/ReviewQueuePage";
import { TimelinePage } from "./pages/TimelinePage";
import { GraphPage } from "./pages/GraphPage";

const TABS = [
  { id: "stats", label: "Stats" },
  { id: "review", label: "Review Queue" },
  { id: "timeline", label: "Entity Timeline" },
  { id: "graph", label: "Graph View" },
] as const;

type TabId = (typeof TABS)[number]["id"];

export default function App() {
  const [config, setConfig] = useState<ApiConfig>(() => loadStoredConfig());
  const [connection, setConnection] = useState<ConnectionState>({
    status: "idle",
  });
  const [checkToken, setCheckToken] = useState(0);
  const [tab, setTab] = useState<TabId>("stats");
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const history = useEntityHistory(config);

  useEffect(() => {
    if (!config.apiKey) {
      setConnection({ status: "idle" });
      return;
    }

    const controller = new AbortController();
    setConnection({ status: "checking" });

    getWhoAmI(config, controller.signal)
      .then((whoami) => {
        if (!controller.signal.aborted) {
          setConnection({ status: "connected", whoami });
        }
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        const message =
          caught instanceof ApiError && caught.status > 0
            ? `${caught.status} · ${caught.detail}`
            : toUiError(caught).message;
        setConnection({ status: "error", message });
      });

    return () => controller.abort();
  }, [config, checkToken]);

  function handleConnect(next: ApiConfig) {
    saveStoredConfig(next);
    setConfig(next);
  }

  function handleClearKey() {
    clearStoredApiKey();
    const next: ApiConfig = { baseUrl: config.baseUrl, apiKey: "" };
    saveStoredConfig(next);
    clearStoredApiKey();
    setConfig(next);
  }

  function selectTab(next: TabId) {
    setTab(next);
  }

  function handleTabKeyDown(
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) {
    let targetIndex: number | null = null;
    if (event.key === "ArrowRight") {
      targetIndex = (index + 1) % TABS.length;
    } else if (event.key === "ArrowLeft") {
      targetIndex = (index - 1 + TABS.length) % TABS.length;
    } else if (event.key === "Home") {
      targetIndex = 0;
    } else if (event.key === "End") {
      targetIndex = TABS.length - 1;
    }

    if (targetIndex === null) {
      return;
    }
    event.preventDefault();
    const target = TABS[targetIndex];
    if (!target) {
      return;
    }
    selectTab(target.id);
    tabRefs.current[targetIndex]?.focus();
  }

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="app-header">
        <div className="brand">
          <BrandMark />
          <div>
            <p className="brand-line">
              <span className="brand-name">MemoryMesh</span>
              <span className="brand-badge">Admin</span>
            </p>
            <p className="brand-tagline">
              Conflict-aware long-term memory control plane
            </p>
          </div>
        </div>
        <p className="header-note">
          Append-only facts · tenant-scoped reads · audited resolutions
        </p>
      </header>

      <ConnectionBar
        config={config}
        connection={connection}
        onConnect={handleConnect}
        onClearKey={handleClearKey}
        onRetry={() => setCheckToken((value) => value + 1)}
      />

      <nav className="tabs" role="tablist" aria-label="Admin sections">
        {TABS.map((item, index) => (
          <button
            key={item.id}
            ref={(element) => {
              tabRefs.current[index] = element;
            }}
            type="button"
            role="tab"
            id={`tab-${item.id}`}
            aria-selected={tab === item.id}
            aria-controls={`panel-${item.id}`}
            tabIndex={tab === item.id ? 0 : -1}
            className={`tab ${tab === item.id ? "is-active" : ""}`}
            onClick={() => selectTab(item.id)}
            onKeyDown={(event) => handleTabKeyDown(event, index)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <main className="app-main" id="main-content">
        {TABS.map((item) => {
          const active = tab === item.id;
          return (
            <div
              key={item.id}
              id={`panel-${item.id}`}
              role="tabpanel"
              aria-labelledby={`tab-${item.id}`}
              tabIndex={0}
              hidden={!active}
              className="tab-panel"
            >
              {item.id === "stats" ? (
                <StatsPage config={config} active={active} />
              ) : null}
              {item.id === "review" ? (
                <ReviewQueuePage config={config} active={active} />
              ) : null}
              {item.id === "timeline" ? (
                <TimelinePage config={config} history={history} />
              ) : null}
              {item.id === "graph" ? (
                <GraphPage config={config} history={history} />
              ) : null}
            </div>
          );
        })}
      </main>

      <footer className="app-footer">
        <p>
          Connection details stay in this browser. Conflict resolutions require
          a human reason and are written to the audit log.
        </p>
      </footer>
    </div>
  );
}

function BrandMark() {
  return (
    <svg
      className="brand-mark"
      viewBox="0 0 48 48"
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M11 15 L24 9 L37 16 L35 33 L20 39 Z"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.4"
      />
      <path
        d="M11 15 L35 33 M24 9 L20 39 M37 16 L35 33 M11 15 L20 39"
        stroke="currentColor"
        strokeWidth="1.2"
        opacity="0.45"
      />
      <circle cx="11" cy="15" r="3.4" className="brand-node-1" />
      <circle cx="24" cy="9" r="2.6" className="brand-node-2" />
      <circle cx="37" cy="16" r="2.6" className="brand-node-2" />
      <circle cx="35" cy="33" r="2.6" className="brand-node-3" />
      <circle cx="20" cy="39" r="3.4" className="brand-node-1" />
    </svg>
  );
}
