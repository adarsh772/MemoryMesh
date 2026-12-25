/** Response types mirroring app/api/schemas.py exactly. */

export interface FactSummary {
  id: string;
  entity_id: string;
  attribute: string;
  value: unknown;
  context: Record<string, unknown>;
  status: string;
  confidence: number;
  observed_at: string;
  valid_to: string | null;
  source_id: string | null;
  asserted_by: string | null;
}

export interface ConflictRead {
  id: string;
  entity_id: string;
  entity: string | null;
  attribute: string;
  status: string;
  reason: string;
  method: string;
  model: string | null;
  resolution: string | null;
  created_at: string;
  resolved_at: string | null;
  incoming: FactSummary;
  existing: FactSummary | null;
}

export interface ConflictList {
  items: ConflictRead[];
  total: number;
  limit: number;
  offset: number;
}

export type ResolutionAction = "replace" | "coexist" | "reject";

export interface ConflictResolved {
  conflict_id: string;
  status: string;
  resolution: string;
  resolved_at: string;
}

export interface DecisionRead {
  id: string;
  action: string;
  reason: string;
  method: string;
  model: string | null;
  created_at: string;
}

export interface RelationRead {
  direction: "outgoing" | "incoming";
  type: string;
  other_fact_id: string;
  created_at: string;
}

export interface HistoryFact extends FactSummary {
  decisions: DecisionRead[];
  relations: RelationRead[];
}

export interface EntityRead {
  id: string;
  type: string;
  name: string;
  external_ref: string | null;
  created_at: string;
}

export interface EntityHistory {
  entity: EntityRead;
  facts: HistoryFact[];
  total: number;
}

export interface StatsResponse {
  tenant_id: string;
  days: number;
  since: string;
  until: string;
  dau: number;
  active_api_keys: number;
  facts_added: number;
  queries: number;
  conflicts_resolved: number;
  total_requests: number;
}

export interface WhoAmI {
  tenant_id: string;
  key_id: string;
  scopes: string[];
  db_tenant_id: string;
}
