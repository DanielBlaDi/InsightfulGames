import http from 'k6/http';
import exec from 'k6/execution';
import { Counter, Rate, Trend } from 'k6/metrics';
import { WebSocket } from 'k6/websockets';
import { setTimeout, clearTimeout } from 'k6/timers';
import { WEB, WS_WEB, conCookie, leerJson } from './lib/comun.js';

const run = __ENV.LB_RUN;
const mode = __ENV.LB_MODE;
const rate = Number(__ENV.LB_RATE);
const seconds = Number(__ENV.LB_SECONDS);
const session = JSON.parse(open(__ENV.LB_SESSION_FILE));
const gameId = session.gameId;

if (!/^https:\/\/[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443$/.test(WEB)
    || !/^[a-z0-9-]+$/.test(run || '') || !['reuse', 'fresh', 'wss'].includes(mode)
    || !Number.isSafeInteger(rate) || rate < 1 || !Number.isSafeInteger(seconds) || seconds < 1
    || !/^[\w-]+\.[\w-]+\.[\w-]+$/.test(session.token)) {
  throw new Error('Invalid Load Balancer run configuration or fixture');
}
if (mode === 'wss' && (typeof gameId !== 'string'
    || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(gameId))) {
  throw new Error('The WSS trial requires a fixture with a valid game UUID');
}

const HTTP_TIMEOUT = 15;
const WSS_TIMEOUT = 25;
const HOLD_MS = 12000;
const timeout = mode === 'wss' ? WSS_TIMEOUT : HTTP_TIMEOUT;

export const options = {
  insecureSkipTLSVerify: false,
  maxRedirects: 0,
  noConnectionReuse: mode === 'fresh',
  noVUConnectionReuse: false,
  systemTags: ['status', 'method', 'name', 'scenario', 'proto', 'error_code', 'expected_response'],
  scenarios: {
    measured: {
      executor: 'constant-arrival-rate',
      rate,
      timeUnit: '1s',
      duration: `${seconds}s`,
      gracefulStop: `${timeout + 5}s`,
      preAllocatedVUs: rate * timeout + 5,
    },
  },
  summaryTrendStats: ['min', 'med', 'p(95)', 'p(99)', 'max'],
};

const starts = new Counter('lb_started');
const good = new Counter('lb_success');
const failures = new Rate('lb_failed');
const wall = new Trend('lb_http_wall_ms', true);
const newTcp = new Rate('lb_client_tcp_connect');
const wsOpen = new Trend('lb_ws_open_ms', true);
const wsState = new Trend('lb_ws_initial_state_ms', true);
const pongs = new Counter('lb_ws_pongs');
const httpRoutes = [
  ['/api/games?limit=20', 'GET /api/games', 'items'],
  ['/api/profile/me', 'GET /api/profile/me', 'userId'],
  ['/api/games?limit=20', 'GET /api/games', 'items'],
  ['/api/stats/me', 'GET /api/stats/me', 'gamesPlayed'],
];

function marked(path, id) {
  return `${path}${path.includes('?') ? '&' : '?'}lb_run=${run}&lb_sample=${id}`;
}

function measureHttp(id) {
  const [path, name, field] = httpRoutes[id % httpRoutes.length];
  const tags = { name };
  starts.add(1, tags);
  const started = Date.now();
  const response = http.get(`${WEB}${marked(path, id)}`, {
    ...conCookie(session.token, tags), timeout: `${HTTP_TIMEOUT}s`,
  });
  const status = response.status;
  const value = status === 200 && leerJson(response, field);
  const valid = status === 200 && {
    items: Array.isArray(value), userId: typeof value === 'string', gamesPlayed: Number.isInteger(value),
  }[field];
  const outcome = valid ? 'ok' : status === 200 ? 'invalid_body' : status === 0 ? 'transport' : 'http_error';
  const resultTags = { ...tags, status: String(status), outcome };
  wall.add(Date.now() - started, resultTags);
  newTcp.add(response.timings.connecting > 0, tags);
  if (valid) good.add(1, tags);
  failures.add(!valid, resultTags);
}

function measureSocket(id) {
  const tags = { name: 'WSS /api/ws/games/{id}' };
  starts.add(1, tags);
  const started = Date.now();
  const socket = new WebSocket(`${WS_WEB}${marked(`/api/ws/games/${gameId}`, id)}`, null, {
    headers: { ...conCookie(session.token).headers, Origin: WEB }, tags,
  });
  const timers = [];
  let receivedState = false;
  let pongCount = 0;
  let finished = false;

  function finish(outcome) {
    if (finished) return;
    finished = true;
    timers.forEach((timer) => clearTimeout(timer));
    if (outcome === 'ok') good.add(1, tags);
    failures.add(outcome !== 'ok', { ...tags, outcome });
    if (socket.readyState < WebSocket.CLOSING) socket.close();
  }

  timers.push(setTimeout(() => finish('deadline'), WSS_TIMEOUT * 1000));
  socket.onopen = () => {
    wsOpen.add(Date.now() - started, tags);
    for (const delay of [1000, 4000]) {
      timers.push(setTimeout(() => {
        if (socket.readyState === WebSocket.OPEN) socket.ping();
      }, delay));
    }
    timers.push(setTimeout(() => {
      finish(!receivedState ? 'no_initial_state' : pongCount < 2 ? 'missing_pongs' : 'ok');
    }, HOLD_MS));
  };
  socket.onmessage = (event) => {
    try {
      if (!receivedState && JSON.parse(event.data).type === 'state') {
        receivedState = true;
        wsState.add(Date.now() - started, tags);
      }
    } catch (_) {
      finish('invalid_frame');
    }
  };
  socket.onpong = () => {
    pongCount += 1;
    pongs.add(1, tags);
  };
  socket.onerror = () => finish('socket_error');
  socket.onclose = () => finish('early_close');
}

export default function () {
  const id = exec.scenario.iterationInTest;
  if (mode === 'wss') measureSocket(id);
  else measureHttp(id);
}

export function handleSummary(data) {
  return { [__ENV.LB_SUMMARY]: JSON.stringify(data, null, 2) };
}
