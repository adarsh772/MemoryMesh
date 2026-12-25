import http from "k6/http";
import { check, sleep } from "k6";

const BASE = (__ENV.BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const API_KEY = __ENV.API_KEY;
const ENTITY = __ENV.ENTITY || "load-mixed-srv";
const RATE = Number(__ENV.RATE || 250);
const WRITE_RATE = Number(__ENV.WRITE_RATE || 25);
const DURATION = __ENV.DURATION || "60s";

if (!API_KEY) {
  throw new Error("API_KEY is required (read+write)");
}

const auth = { Authorization: `Bearer ${API_KEY}` };

export const options = {
  scenarios: {
    read: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: 50,
      maxVUs: Math.max(100, RATE),
      exec: "read",
      tags: { scenario: "read" },
    },
    write: {
      executor: "constant-arrival-rate",
      rate: WRITE_RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: 20,
      maxVUs: Math.max(50, WRITE_RATE * 2),
      exec: "write",
      tags: { scenario: "write" },
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{name:query}": ["p(95)<50", "p(99)<100"],
    "http_req_duration{name:fact-write}": ["p(95)<200"],
  },
};

export function setup() {
  const payload = JSON.stringify({
    entity: ENTITY,
    entity_type: "server",
    attribute: "python_version",
    value: "3.12",
    raw_text: `${ENTITY} runs Python 3.12`,
  });
  const response = http.post(`${BASE}/v1/facts`, payload, {
    headers: {
      ...auth,
      "Content-Type": "application/json",
      "Idempotency-Key": `mixed-${Date.now()}`,
    },
    tags: { name: "seed-write" },
  });
  check(response, { "seed accepted": (r) => r.status === 202 });

  const query = `${BASE}/v1/query?entity=${encodeURIComponent(ENTITY)}&attribute=python_version`;
  for (let attempt = 0; attempt < 100; attempt += 1) {
    const result = http.get(query, { headers: auth, tags: { name: "seed-read" } });
    if (result.status === 200) {
      try {
        if (result.json("facts").length > 0) return { entity: ENTITY };
      } catch (_error) {
        // still resolving
      }
    }
    sleep(0.2);
  }
  throw new Error("seed fact did not become queryable; is a worker running?");
}

export function read(data) {
  const url = `${BASE}/v1/query?entity=${encodeURIComponent(data.entity)}&attribute=python_version`;
  const response = http.get(url, { headers: auth, tags: { name: "query" } });
  check(response, { "query ok": (r) => r.status === 200 });
}

export function write(data) {
  const payload = JSON.stringify({
    entity: data.entity,
    entity_type: "server",
    attribute: "last_seen",
    value: new Date().toISOString(),
    raw_text: `${data.entity} was seen`,
  });
  const response = http.post(`${BASE}/v1/facts`, payload, {
    headers: {
      ...auth,
      "Content-Type": "application/json",
      "Idempotency-Key": `mixed-write-${__VU}-${__ITER}-${Date.now()}`,
    },
    tags: { name: "fact-write" },
  });
  check(response, { "write accepted": (r) => r.status === 202 });
}
