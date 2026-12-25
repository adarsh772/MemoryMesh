import type { HistoryFact } from "./types";
import { valueToCompactText } from "./format";

export const NODE_WIDTH = 236;
export const NODE_HEIGHT = 66;
const COL_GAP = 48;
const ROW_GAP = 14;
const LANE_GAP = 26;
const LEFT = 176;
const TOP = 38;
const RIGHT = 52;
const BOTTOM = 34;
const MIN_WIDTH = 860;
const MAX_PER_ROW = 5;

export interface GraphNode {
  fact: HistoryFact;
  x: number;
  y: number;
  width: number;
  height: number;
  row: number;
  column: number;
}

export interface GraphEdge {
  id: string;
  type: string;
  from: GraphNode;
  to: GraphNode;
  path: string;
}

export interface GraphLane {
  attribute: string;
  top: number;
  height: number;
  contentHeight: number;
  count: number;
  labelY: number;
}

export interface GraphLayout {
  width: number;
  height: number;
  nodes: GraphNode[];
  edges: GraphEdge[];
  lanes: GraphLane[];
}

function observedTime(fact: HistoryFact): number {
  const parsed = Date.parse(fact.observed_at);
  return Number.isNaN(parsed) ? 0 : parsed;
}

function compareFacts(a: HistoryFact, b: HistoryFact): number {
  const byTime = observedTime(a) - observedTime(b);
  if (byTime !== 0) {
    return byTime;
  }
  return a.id.localeCompare(b.id);
}

function edgePath(from: GraphNode, to: GraphNode): string {
  const fromCenterX = from.x + from.width / 2;
  const fromCenterY = from.y + from.height / 2;
  const toCenterX = to.x + to.width / 2;
  const toCenterY = to.y + to.height / 2;

  if (Math.abs(toCenterX - fromCenterX) < 1) {
    const downward = toCenterY >= fromCenterY;
    const fromY = fromCenterY + (downward ? from.height / 2 : -from.height / 2);
    const toY = toCenterY - (downward ? to.height / 2 : -to.height / 2);
    const midY = (fromY + toY) / 2;
    return `M ${fromCenterX} ${fromY} C ${fromCenterX} ${midY}, ${toCenterX} ${midY}, ${toCenterX} ${toY}`;
  }

  const direction = toCenterX >= fromCenterX ? 1 : -1;
  const startX = fromCenterX + direction * (from.width / 2);
  const endX = toCenterX - direction * (to.width / 2);
  if (Math.abs(toCenterY - fromCenterY) < 1) {
    return `M ${startX} ${fromCenterY} L ${endX} ${toCenterY}`;
  }
  const controlX = (startX + endX) / 2;
  return `M ${startX} ${fromCenterY} C ${controlX} ${fromCenterY}, ${controlX} ${toCenterY}, ${endX} ${toCenterY}`;
}

/**
 * Deterministic lane layout: one lane per attribute (alphabetical), facts in
 * chronological order, wrapping after five nodes. No external graph library.
 */
export function buildGraphLayout(facts: HistoryFact[]): GraphLayout {
  const groups = new Map<string, HistoryFact[]>();
  for (const fact of facts) {
    const existing = groups.get(fact.attribute);
    if (existing) {
      existing.push(fact);
    } else {
      groups.set(fact.attribute, [fact]);
    }
  }

  const attributes = [...groups.keys()].sort((a, b) => a.localeCompare(b));
  const lanes: GraphLane[] = [];
  const nodes: GraphNode[] = [];
  const nodeByFact = new Map<string, GraphNode>();
  let laneTop = TOP;
  let maxColumn = 0;

  for (const attribute of attributes) {
    const group = groups.get(attribute) ?? [];
    const sorted = [...group].sort(compareFacts);
    const rows = Math.ceil(sorted.length / MAX_PER_ROW);
    const contentHeight =
      rows * NODE_HEIGHT + Math.max(0, rows - 1) * ROW_GAP;
    lanes.push({
      attribute,
      top: laneTop,
      height: contentHeight + LANE_GAP,
      contentHeight,
      count: sorted.length,
      labelY: laneTop + contentHeight / 2,
    });

    sorted.forEach((fact, index) => {
      const column = index % MAX_PER_ROW;
      const row = Math.floor(index / MAX_PER_ROW);
      const node: GraphNode = {
        fact,
        x: LEFT + column * (NODE_WIDTH + COL_GAP),
        y: laneTop + row * (NODE_HEIGHT + ROW_GAP),
        width: NODE_WIDTH,
        height: NODE_HEIGHT,
        row,
        column,
      };
      nodes.push(node);
      nodeByFact.set(fact.id, node);
      maxColumn = Math.max(maxColumn, column);
    });

    laneTop += contentHeight + LANE_GAP;
  }

  const width = Math.max(
    MIN_WIDTH,
    LEFT + (maxColumn + 1) * (NODE_WIDTH + COL_GAP) - COL_GAP + RIGHT,
  );
  const height = laneTop + BOTTOM;

  const edges: GraphEdge[] = [];
  const seen = new Set<string>();
  for (const node of nodes) {
    for (const relation of node.fact.relations) {
      if (relation.direction !== "outgoing") {
        continue;
      }
      const target = nodeByFact.get(relation.other_fact_id);
      if (!target || target.fact.id === node.fact.id) {
        continue;
      }
      const key = `${node.fact.id}|${relation.other_fact_id}|${relation.type}`;
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);
      edges.push({
        id: key,
        type: relation.type,
        from: node,
        to: target,
        path: edgePath(node, target),
      });
    }
  }

  return { width, height, nodes, edges, lanes };
}

export function nodeLabel(fact: HistoryFact): {
  attribute: string;
  value: string;
  status: string;
} {
  const attribute =
    fact.attribute.length > 26
      ? `${fact.attribute.slice(0, 25)}…`
      : fact.attribute;
  const value = valueToCompactText(fact.value);
  return {
    attribute,
    value: value.length > 30 ? `${value.slice(0, 29)}…` : value,
    status: fact.status,
  };
}

const KNOWN_STATUSES = new Set([
  "active",
  "historical",
  "pending",
  "disputed",
  "rejected",
]);

export function nodeStatusClass(status: string): string {
  return KNOWN_STATUSES.has(status) ? `node-${status}` : "node-unknown";
}

export type EdgeKind = "supersedes" | "contradicts" | "other";

export function edgeKind(type: string): EdgeKind {
  if (type === "supersedes" || type === "contradicts") {
    return type;
  }
  return "other";
}

export function edgeClass(type: string): string {
  return `graph-edge edge-${edgeKind(type)}`;
}
