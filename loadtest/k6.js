// Ramp-up load: 95% GET (hot set of 100 pastes), 5% POST.
// Run:  k6 run -e BASE=http://localhost:8080 loadtest/k6.js
import http from 'k6/http';
import { check } from 'k6';

const BASE = __ENV.BASE || 'http://localhost:8000';

export const options = {
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
  stages: [
    { duration: '30s', target: 20 },
    { duration: '1m',  target: 100 },
    { duration: '1m',  target: 300 },
    { duration: '30s', target: 0 },
  ],
  thresholds: { http_req_duration: ['p(95)<150'], http_req_failed: ['rate<0.01'] },
};

export function setup() {
  const ids = [];
  for (let i = 0; i < 100; i++) {
    const r = http.post(`${BASE}/pastes`, JSON.stringify({ content: 'x'.repeat(1000) }));
    ids.push(r.json('id'));
  }
  return { ids };
}

export default function (data) {
  if (Math.random() < 0.05) {
    const r = http.post(`${BASE}/pastes`, JSON.stringify({ content: 'new paste' }));
    check(r, { 'created': (x) => x.status === 201 });
  } else {
    const id = data.ids[Math.floor(Math.random() * data.ids.length)];
    const r = http.get(`${BASE}/pastes/${id}`);
    check(r, { 'ok': (x) => x.status === 200 });
  }
}
