import http from 'k6/http';
import exec from 'k6/execution';
import { Counter, Trend } from 'k6/metrics';
import { conBearer, conCookie, leerJson } from './lib/comun.js';

const workload = __ENV.P4_WORKLOAD;
const rate = Number(__ENV.P4_RATE);
const duration = Number(__ENV.P4_DURATION);
const timeout = 10;
const session = JSON.parse(open(__ENV.P4_SESSION));
const games = workload === 'movement' ? JSON.parse(open(__ENV.P4_GAMES)) : [];
const creating = workload === 'creation';
const origin = creating ? __ENV.P4_ORIGIN : __ENV.P4_ORIGIN.replace(/:30443$/, ':30444');
const route = creating ? '/api/games' : '/games/{id}/moves';
const payload = JSON.stringify(creating
  ? { mode: 'local', visibility: 'private', timeControl: null }
  : { uci: 'e2e4', expectedVersion: 0 });
const results = new Counter('throttling_requests');
const elapsed = new Trend('throttling_elapsed_ms', true);

export const options = {
  scenarios: {
    throttling: {
      executor: 'constant-arrival-rate', timeUnit: '1m', rate, duration: duration + 's',
      preAllocatedVUs: Math.ceil(rate * timeout / 60) + 2, gracefulStop: (timeout + 2) + 's',
    },
  },
  insecureSkipTLSVerify: false,
  maxRedirects: 0,
  systemTags: ['scenario', 'method', 'name', 'status', 'error_code', 'expected_response'],
  summaryTrendStats: ['count', 'min', 'med', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    'throttling_requests{outcome:unexpected}': ['count==0'],
    'throttling_requests{outcome:security_limited}': ['count==0'],
    'throttling_elapsed_ms{outcome:accepted}': ['max<500'],
    'throttling_elapsed_ms{outcome:limited}': ['max<500'],
    dropped_iterations: ['count==0'],
  },
};

export function setup() {
  if (!creating && (workload !== 'movement' || games.length !== rate * duration / 60)) {
    throw new Error('Movement requires one fresh game per offered iteration');
  }
  if (!Array.isArray(session) || session.length === 0 || session.some((token) => typeof token !== 'string' || !token)) {
    throw new Error('Private benchmark sessions are required');
  }
}

export default function () {
  const index = exec.scenario.iterationInTest;
  const game = games[index];
  const path = creating ? route : '/games/' + game.id + '/moves';
  const tags = { name: 'POST ' + route };
  const auth = creating ? conCookie(session[index % session.length], tags) : conBearer(session[game.owner], tags);
  const start = exec.instance.currentTestRunDuration;
  const res = http.post(origin + path, payload, { ...auth, timeout: timeout + 's' });
  const duration = exec.instance.currentTestRunDuration - start;
  const code = res.status === 429 ? leerJson(res, 'error.code') : undefined;
  const outcome = res.status === (creating ? 201 : 200) ? 'accepted'
    : code === 'TOO_MANY_REQUESTS' ? 'limited'
    : code === 'RATE_LIMIT_EXCEEDED' ? 'security_limited' : 'unexpected';
  results.add(1, { outcome });
  elapsed.add(duration, { outcome });
}

export function handleSummary(data) {
  return { [__ENV.P4_SUMMARY]: JSON.stringify(data, null, 2) + '\n' };
}
