import { useId, useMemo } from "react";
import type { EntityHistory, HistoryFact } from "../types";
import {
  buildGraphLayout,
  edgeClass,
  edgeKind,
  nodeLabel,
  nodeStatusClass,
  NODE_HEIGHT,
  NODE_WIDTH,
  type GraphEdge,
} from "../graph";
import {
  formatDateTime,
  formatLabel,
  shortId,
  truncate,
  valueToCompactText,
} from "../format";
import { StatusChip } from "./StatusChip";

const shortDateFormatter = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
});

function shortDate(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? ""
    : shortDateFormatter.format(parsed);
}

export function FactGraph({ history }: { history: EntityHistory }) {
  const rawId = useId();
  const svgId = rawId.replace(/[^a-zA-Z0-9_-]/g, "");
  const layout = useMemo(
    () => buildGraphLayout(history.facts),
    [history.facts],
  );

  const statuses = useMemo(
    () => [...new Set(history.facts.map((fact) => fact.status))].sort(),
    [history.facts],
  );
  const relationTypes = useMemo(
    () => [...new Set(layout.edges.map((edge) => edge.type))].sort(),
    [layout.edges],
  );
  const laneCount = layout.lanes.length;

  return (
    <section className="graph-block" aria-labelledby={`${svgId}-heading`}>
      <div className="graph-toolbar">
        <div>
          <h2 id={`${svgId}-heading`}>Fact graph</h2>
          <p className="muted">
            {history.facts.length} facts in {laneCount}{" "}
            {laneCount === 1 ? "attribute lane" : "attribute lanes"} ·{" "}
            {layout.edges.length}{" "}
            {layout.edges.length === 1 ? "relation" : "relations"}
          </p>
        </div>
      </div>

      <div className="graph-scroll" role="group" aria-label="Scrollable fact graph">
        <svg
          className="fact-graph"
          width={layout.width}
          height={layout.height}
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          role="img"
          aria-labelledby={`${svgId}-title ${svgId}-desc`}
        >
          <title id={`${svgId}-title`}>Fact relationship graph</title>
          <desc id={`${svgId}-desc`}>
            {history.facts.length} fact nodes in {laneCount} attribute lanes,
            with {layout.edges.length} drawn relations. Each node shows its
            attribute, value, status, and observation date.
          </desc>

          <defs>
            <marker
              id={`${svgId}-arrow-supersedes`}
              viewBox="0 0 8 8"
              markerWidth="8"
              markerHeight="8"
              refX="7"
              refY="4"
              orient="auto-start-reverse"
            >
              <path d="M0,0 L8,4 L0,8 z" className="arrow-supersedes" />
            </marker>
            <marker
              id={`${svgId}-arrow-contradicts`}
              viewBox="0 0 8 8"
              markerWidth="8"
              markerHeight="8"
              refX="7"
              refY="4"
              orient="auto-start-reverse"
            >
              <path d="M0,0 L8,4 L0,8 z" className="arrow-contradicts" />
            </marker>
            <marker
              id={`${svgId}-arrow-other`}
              viewBox="0 0 8 8"
              markerWidth="8"
              markerHeight="8"
              refX="7"
              refY="4"
              orient="auto-start-reverse"
            >
              <path d="M0,0 L8,4 L0,8 z" className="arrow-other" />
            </marker>
          </defs>

          <g className="graph-lanes">
            {layout.lanes.map((lane, index) => (
              <g key={lane.attribute}>
                <rect
                  className={`graph-lane-bg ${
                    index % 2 === 0 ? "lane-even" : "lane-odd"
                  }`}
                  x={0}
                  y={lane.top}
                  width={layout.width}
                  height={lane.contentHeight}
                />
                <line
                  className="lane-separator"
                  x1={0}
                  y1={lane.top}
                  x2={layout.width}
                  y2={lane.top}
                />
                <text
                  className="lane-label"
                  x={18}
                  y={lane.labelY - 3}
                >
                  {truncate(lane.attribute, 20)}
                </text>
                <text
                  className="lane-count"
                  x={18}
                  y={lane.labelY + 14}
                >
                  {lane.count} {lane.count === 1 ? "fact" : "facts"}
                </text>
              </g>
            ))}
          </g>

          <g className="graph-edges">
            {layout.edges.map((edge) => (
              <path
                key={edge.id}
                d={edge.path}
                className={edgeClass(edge.type)}
                markerEnd={`url(#${svgId}-arrow-${edgeKind(edge.type)})`}
              >
                <title>{edgeTitle(edge)}</title>
              </path>
            ))}
          </g>

          <g className="graph-nodes">
            {layout.nodes.map((node) => {
              const labels = nodeLabel(node.fact);
              return (
                <g
                  key={node.fact.id}
                  className={`graph-node ${nodeStatusClass(node.fact.status)}`}
                  transform={`translate(${node.x} ${node.y})`}
                >
                  <title>{nodeTitle(node.fact)}</title>
                  <rect
                    className="node-box"
                    width={NODE_WIDTH}
                    height={NODE_HEIGHT}
                    rx={10}
                  />
                  <text className="node-attribute" x={14} y={18}>
                    {labels.attribute}
                  </text>
                  <text className="node-value" x={14} y={39}>
                    {labels.value}
                  </text>
                  <text className="node-status-text" x={14} y={58}>
                    {formatLabel(labels.status)}
                  </text>
                  <text
                    className="node-time"
                    x={NODE_WIDTH - 14}
                    y={58}
                    textAnchor="end"
                  >
                    {shortDate(node.fact.observed_at)}
                  </text>
                </g>
              );
            })}
          </g>
        </svg>
      </div>

      <div className="graph-legend" aria-label="Graph legend">
        <span className="legend-label">Facts</span>
        <div className="legend-items">
          {statuses.map((status) => (
            <span className={`legend-status status-${status}`} key={status}>
              <span className="legend-dot" aria-hidden="true" />
              {formatLabel(status)}
            </span>
          ))}
        </div>
        <span className="legend-label">Relations</span>
        <div className="legend-items">
          {relationTypes.length === 0 ? (
            <span className="muted">None</span>
          ) : (
            relationTypes.map((type) => (
              <span className="legend-relation" key={type}>
                <span
                  className={`legend-line edge-${edgeKind(type)}`}
                  aria-hidden="true"
                />
                {formatLabel(type)}
              </span>
            ))
          )}
        </div>
      </div>

      {layout.edges.length > 0 ? (
        <div className="table-wrap">
          <table className="relation-table">
            <caption className="sr-only">
              Relations drawn in the fact graph
            </caption>
            <thead>
              <tr>
                <th scope="col">Relation</th>
                <th scope="col">From fact</th>
                <th scope="col">To fact</th>
              </tr>
            </thead>
            <tbody>
              {layout.edges.map((edge) => (
                <tr key={edge.id}>
                  <td>
                    <StatusChip value={edge.type} />
                  </td>
                  <td>
                    <FactRef fact={edge.from.fact} />
                  </td>
                  <td>
                    <FactRef fact={edge.to.fact} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="inline-note">
          No relations were recorded between these facts. Nodes are grouped by
          attribute and ordered by observation time.
        </p>
      )}
    </section>
  );
}

function FactRef({ fact }: { fact: HistoryFact }) {
  return (
    <span className="fact-ref">
      <span className="fact-ref-attribute">{fact.attribute}</span>
      <span className="fact-ref-value">
        {truncate(valueToCompactText(fact.value), 40)}
      </span>
      <code title={fact.id}>{shortId(fact.id, 8)}</code>
    </span>
  );
}

function nodeTitle(fact: HistoryFact): string {
  const observed = formatDateTime(fact.observed_at);
  const validUntil = fact.valid_to
    ? formatDateTime(fact.valid_to)
    : "open";
  return [
    `${fact.attribute} = ${truncate(valueToCompactText(fact.value), 160)}`,
    `Status: ${fact.status}`,
    `Observed: ${observed}`,
    `Valid until: ${validUntil}`,
    `Fact: ${fact.id}`,
  ].join("\n");
}

function edgeTitle(edge: GraphEdge): string {
  return `${formatLabel(edge.type)}: ${edge.from.fact.attribute} (${shortId(
    edge.from.fact.id,
    8,
  )}) → ${edge.to.fact.attribute} (${shortId(edge.to.fact.id, 8)})`;
}
