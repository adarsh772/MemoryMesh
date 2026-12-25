import http from "k6/http";
import { check, sleep } from "k6";

const BASE = (__ENV.BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const API_KEY = __ENV.API_KEY;
const ENTITY = __ENV.ENTITY || "load-srv";
const ATTRIBUTE = __ENV.ATTRIBUTE || "python_version";
const RATE = Number(__ENV.RATE || 1000);
const DURATION = __ENV.DURATION || "60s";

if (!API_KEY) {
  throw new Error("API_KEY is required (read+write scope for setup)");
}

const auth = { Authorization: `Bearer ${API_KEY}` };

export const options = {
  scenarios: {
    read: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: Math.min(100, Math.max(10, Math.ceil(RATE / 20))),
      maxVUs: Math.max(100, Math.ceil(RATE)),
      gracefulStop: "10s",
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{name:query}": ["p(95)<50", "p(99)<100"],
  },
};

export function setup() {
  if (__ENV.SKIP_SEED === "true") {
    return { entity: ENTITY, attribute: ATTRIBUTE };
  }
  const payload = JSON.stringify({
    entity: ENTITY,
    entity_type: "server",
    attribute: ATTRIBUTE,
    value: "3.12",
    raw_text: `${ENTITY} runs Python 3.12`,
  });
  const response = http.post(`${BASE}/v1/facts`, payload, {
    headers: {
      ...auth,
      "Content-Type": "application/json",
      "Idempotency-Key": `load-${Date.now()}`,
    },
    tags: { name: "seed-write" },
  });
  check(response, { "seed accepted": (r) => r.status === 202 });
  if (response.status !== 202) {
    throw new Error(`seed failed: ${response.status} ${response.body}`);
  }

  const query = `${BASE}/v1/query?entity=${encodeURIComponent(ENTITY)}&attribute=${encodeURIComponent(ATTRIBUTE)}`;
  for (let attempt = 0; attempt < 100; attempt += 1) {
    const result = http.get(query, { headers: auth, tags: { name: "seed-read" } });
    if (result.status === 200) {
      try {
        if (result.json("facts").length > 0) {
          return { entity: ENTITY, attribute: ATTRIBUTE };
        }
      } catch (_error) {
        // Keep polling while the worker is still resolving the seed fact.
      }
    }
    sleep(0.2);
  }
  throw new Error("seed fact did not become queryable; is a worker running?");
}

export default function (data) {
  const url = `${BASE}/v1/query?entity=${encodeURIComponent(data.entity)}&attribute=${encodeURIComponent(data.attribute)}`;
  const response = http.get(url, { headers: auth, tags: { name: "query" } });
  check(response, { "query ok": (r) => r.status === 200 });
}
