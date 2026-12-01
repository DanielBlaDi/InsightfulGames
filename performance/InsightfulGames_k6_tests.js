import http from 'k6/http';
import ws from 'k6/ws';
import { check, group, sleep } from 'k6';
import { Rate, Trend } from 'k6/metrics';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

const HOST = (__ENV.HOST || 'https://localhost:8443').replace(/\/+$/, '');
const API_URL = (__ENV.API_URL || `${HOST}/api`).replace(/\/+$/, '');
const WS_URL = (__ENV.WS_URL || HOST.replace(/^http/, 'ws')).replace(/\/+$/, '');
const PASSWORD = __ENV.TEST_PASSWORD || 'K6-Test-Password-123!';
const POLL_INTERVAL = Number(__ENV.TUTOR_POLL_INTERVAL || 2);
const TUTOR_MAX_POLLS = Number(__ENV.TUTOR_MAX_POLLS || 60);
const WS_TIMEOUT = Number(__ENV.WS_TIMEOUT || 45000);

const securityRejectionRate = new Rate('ig_security_rejection_rate');
const wafBlockRate = new Rate('ig_waf_block_rate');
const rateLimitRate = new Rate('ig_rate_limit_rate');
const wsMoveLatency = new Trend('ig_ws_move_latency_ms');
const botResponseLatency = new Trend('ig_bot_response_latency_ms');
const tutorCompletionTime = new Trend('ig_tutor_completion_time_ms');

export const options = {
  insecureSkipTLSVerify: true,
  scenarios: {
    multiplayer_idempotency: {
      executor: 'constant-vus',
      exec: 'testMultiplayerIdempotency',
      vus: 5,
      duration: '45s',
    },
    single_player_bot: {
      executor: 'ramping-vus',
      exec: 'testSinglePlayerAndBot',
      startVUs: 5,
      stages: [
        { duration: '30s', target: 5 },
        { duration: '30s', target: 0 },
      ],
    },
    tutor_async_analysis: {
      executor: 'constant-vus',
      exec: 'testTutorAnalysisPipeline',
      vus: 5,
      duration: '90s',
    },
    security_waf_rate_limit: {
      executor: 'shared-iterations',
      exec: 'testSecurityLayer',
      vus:5,
      iterations: 200,
      startTime: '90s',
      maxDuration: '30s',
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<5000'],
    checks: ['rate>0.95'],
    ig_ws_move_latency_ms: ['p(95)<10000'],
    ig_bot_response_latency_ms: ['p(95)<45000'],
    ig_tutor_completion_time_ms: ['p(95)<120000'],
    ig_security_rejection_rate: ['rate>0'],
  },
  gracefulStop: '15s',
};

function headers(auth, extra = {}) {
  const result = { 'Content-Type': 'application/json', ...extra };
  if (auth && auth.token) result.Authorization = `Bearer ${auth.token}`;
  return result;
}

function jsonParams(auth, extraHeaders = {}, responseCallback) {
  const params = { headers: headers(auth, extraHeaders), tags: {} };
  if (responseCallback) params.responseCallback = responseCallback;
  return params;
}

function registerAndLogin() {
  const suffix = uuidv4().replace(/-/g, '').slice(0, 12);
  const username = `k6_${suffix}`;
  const register = http.post(
    `${API_URL}/auth/register`,
    JSON.stringify({ username, password: PASSWORD }),
    { headers: { 'Content-Type': 'application/json' }, tags: { name: 'auth_register' } },
  );

  const registered = check(register, {
    'registration returns 201': (r) => r.status === 201,
  });
  if (!registered) return null;

  const login = http.post(
    `${API_URL}/auth/login`,
    JSON.stringify({ username, password: PASSWORD }),
    { headers: { 'Content-Type': 'application/json' }, tags: { name: 'auth_login' } },
  );

  const token = login.json('accessToken');
  const sessionCookies = login.cookies && login.cookies.session;
  const session = sessionCookies && sessionCookies.length ? sessionCookies[0].value : null;
  const authenticated = check(login, {
    'login returns 200': (r) => r.status === 200,
    'login returns access token': () => typeof token === 'string' && token.length > 0,
    'login sets session cookie': () => typeof session === 'string' && session.length > 0,
  });

  if (!authenticated || !token || !session) return null;
  return { token, session, username };
}

function createGame(auth, mode, extra = {}) {
  const payload = {
    mode,
    timeControl: null,
    visibility: 'private',
    ...extra,
  };
  const response = http.post(
    `${API_URL}/games`,
    JSON.stringify(payload),
    jsonParams(auth, {}, undefined),
  );
  const valid = check(response, {
    'game creation returns 201': (r) => r.status === 201,
    'game creation returns gameId': (r) => {
      const id = r.json('gameId');
      return typeof id === 'string' && id.length > 0;
    },
  });
  if (!valid) return null;
  return response.json();
}

function playMoveOverWebSocket(auth, gameId, targetVersionIncrement, onTarget) {
  const url = `${WS_URL}/api/ws/games/${gameId}`;
  const startedAt = Date.now();
  let initialVersion = null;
  let moveVersion = null;
  let completed = false;

  const response = ws.connect(url, {
    headers: {
      Origin: HOST,
      Cookie: `session=${auth.session}`,
    },
    tags: { name: 'single_player_websocket' },
  }, (socket) => {
    socket.on('message', (message) => {
      let data;
      try {
        data = JSON.parse(message);
      } catch (_) {
        check(false, { 'WebSocket sends valid JSON': () => false });
        socket.close();
        return;
      }

      if (data.type !== 'state' || !data.state || typeof data.state.version !== 'number') return;

      if (initialVersion === null) {
        initialVersion = data.state.version;
        socket.send(JSON.stringify({
          type: 'move',
          uci: 'e2e4',
          expectedVersion: initialVersion,
        }));
        return;
      }

      if (data.state.version > initialVersion && moveVersion === null) {
        moveVersion = data.state.version;
        wsMoveLatency.add(Date.now() - startedAt);
      }

      if (data.state.version >= initialVersion + targetVersionIncrement) {
        completed = true;
        if (onTarget) onTarget(data.state);
        socket.close();
      }
    });

    socket.on('error', () => {
      check(false, { 'WebSocket connection remains healthy': () => false });
    });

    socket.setTimeout(() => {
      if (!completed) {
        check(false, { 'WebSocket receives expected game state': () => false });
        socket.close();
      }
    }, WS_TIMEOUT);
  });

  check(response, {
    'WebSocket handshake returns 101': (r) => r && r.status === 101,
  });
  check(true, {
    'WebSocket receives expected game state': () => completed,
  });
  return completed;
}

export function testMultiplayerIdempotency() {
  const auth = registerAndLogin();
  if (!auth) {
    sleep(1);
    return;
  }

  group('Multiplayer idempotency', () => {
    const key = uuidv4();
    const payload = {
      creatorColor: 'white',
      timeControl: { minutes: 5 },
      visibility: 'private',
    };
    const params = jsonParams(auth, { 'Idempotency-Key': key });
    const first = http.post(`${API_URL}/matches`, JSON.stringify(payload), params);
    const firstMatchId = first.json('matchId');

    check(first, {
      'first match creation returns 201': (r) => r.status === 201,
      'first response contains matchId': (r) => typeof r.json('matchId') === 'string',
    });

    const second = http.post(`${API_URL}/matches`, JSON.stringify(payload), params);
    check(second, {
      'replayed match creation returns 201': (r) => r.status === 201,
      'replay returns the same matchId': (r) => r.json('matchId') === firstMatchId,
      'replay is explicitly identified': (r) => r.headers['Idempotency-Replayed'] === 'true',
    });
  });

  sleep(1);
}

export function testSinglePlayerAndBot() {
  const auth = registerAndLogin();
  if (!auth) {
    sleep(1);
    return;
  }

  group('Single-player bot flow', () => {
    const game = createGame(auth, 'vs_bot', {
      playerColor: 'white',
      botLevel: 8,
    });
    if (!game) return;

    const startedAt = Date.now();
    const completed = playMoveOverWebSocket(auth, game.gameId, 2, () => {
      botResponseLatency.add(Date.now() - startedAt);
    });

    check(null, {
      'human move and bot response are both applied': () => completed,
    });
  });

  sleep(1);
}

export function testTutorAnalysisPipeline() {
  const auth = registerAndLogin();
  if (!auth) {
    sleep(1);
    return;
  }

  group('Tutor analysis pipeline', () => {
    const game = createGame(auth, 'local');
    if (!game) return;

    const moveApplied = playMoveOverWebSocket(auth, game.gameId, 1);
    if (!moveApplied) return;

    const resignation = http.post(
      `${API_URL}/games/${game.gameId}/resign`,
      JSON.stringify({ side: 'black' }),
      jsonParams(auth),
    );

    const finished = check(resignation, {
      'game resignation returns 200': (r) => r.status === 200,
      'game is finished before analysis': (r) => r.json('status') === 'finished',
    });
    if (!finished) return;

    const analysis = http.post(
      `${API_URL}/tutor/analyses`,
      JSON.stringify({
        gameId: game.gameId,
        language: 'en',
        detailLevel: 'brief',
        depth: 8,
      }),
      jsonParams(auth),
    );

    const analysisId = analysis.json('analysisId');
    const accepted = check(analysis, {
      'Tutor accepts analysis request': (r) => r.status === 202 || r.status === 200,
      'Tutor returns analysisId': () => typeof analysisId === 'string' && analysisId.length > 0,
    });
    if (!accepted || !analysisId) return;

    const pollingStarted = Date.now();
    let status = 'pending';
    let polls = 0;

    while (polls < TUTOR_MAX_POLLS && status !== 'completed' && status !== 'failed') {
      sleep(POLL_INTERVAL);
      const poll = http.get(
        `${API_URL}/tutor/analyses/${analysisId}`,
        jsonParams(auth),
      );
      const pollOk = check(poll, {
        'Tutor status request returns 200': (r) => r.status === 200,
      });
      if (!pollOk) break;
      status = poll.json('status');
      polls++;
    }

    if (status === 'completed') {
      tutorCompletionTime.add(Date.now() - pollingStarted);
      const result = http.get(
        `${API_URL}/tutor/analyses/${analysisId}/result`,
        jsonParams(auth),
      );
      check(result, {
        'Tutor result returns 200': (r) => r.status === 200,
        'Tutor result contains explanation': (r) => {
          const explanation = r.json('explanation');
          return typeof explanation === 'string' && explanation.length > 0;
        },
      });
    } else {
      check(true, {
        'Tutor analysis completes before timeout': () => false,
      });
    }
  });

  sleep(1);
}

export function testSecurityLayer() {
  const payload = JSON.stringify({
    username: "admin' OR '1'='1'--",
    password: 'invalid-password',
  });
  const response = http.post(
    `${API_URL}/auth/login`,
    payload,
    {
      headers: {
        'Content-Type': 'application/json',
        'User-Agent': 'k6-security-validation',
      },
      tags: { name: 'waf_sql_injection_probe' },
      responseCallback: http.expectedStatuses(403, 429),
    },
  );

  const wafBlocked = response.status === 403;
  const rateLimited = response.status === 429;
  const rejected = wafBlocked || rateLimited;

  wafBlockRate.add(wafBlocked);
  rateLimitRate.add(rateLimited);
  securityRejectionRate.add(rejected);

  check(response, {
    'malicious login request is rejected by WAF or rate limiter': () => rejected,
  });
}
