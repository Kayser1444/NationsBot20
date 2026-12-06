import test from 'node:test';
import assert from 'node:assert/strict';
import { createDiscordAuth, adminSettings } from '../admin-auth.mjs';
import { createChatLimitSettings } from '../chat-limit-settings.mjs';
import { startDashboard } from '../dashboard.mjs';
import { request as httpRequest } from 'node:http';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const owner = '229311536827465728';
const settings = { origin: 'https://admin.example.test', clientId: '1558936899446374570', clientSecret: 'synthetic-client-secret', ownerId: owner };
async function fixture(t) {
  let clock = 0, identity = owner, calls = 0, snapshots = 0, edits = 0;
  const resets = [], globalResets = [], modelChanges = [], playerActions = [];
  let billingReads = 0, creditReads = 0, connectionTests = 0;
  const auth = createDiscordAuth(settings, { now: () => clock, fetcher: async (url, options) => {
    calls++;
    if (url.endsWith('/oauth2/token')) {
      const body = new URLSearchParams(options.body);
      assert.equal(body.get('client_secret'), settings.clientSecret);
      assert.equal(body.get('redirect_uri'), settings.origin + '/auth/callback');
      return Response.json({ access_token: 'synthetic-access-token', token_type: 'Bearer', scope: 'identify' });
    }
    assert.equal(options.headers.authorization, 'Bearer synthetic-access-token');
    return Response.json({ id: identity, username: 'Owner' });
  } });
  const directory = mkdtempSync(join(tmpdir(), 'admin-chat-limits-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const chatLimits = createChatLimitSettings({ directory });
  const dashboard = await startDashboard({ port: 0, auth, chatLimits, snapshot: () => { snapshots++; return { private: 'owner-only' }; },
    playerAdmin: async (action, input, actor) => { playerActions.push({ action, input, actor }); return { ok: true }; },
    railwayBilling: async () => { billingReads++; return { available: true, remainingCreditUsd: 4.66 }; },
    openAiCredit: async () => { creditReads++; return { configured: true, available: true, remainingCreditUsd: 4.7 }; },
    openAiTest: async () => { connectionTests++; return { ok: true, model: 'gpt-6.1-sol' }; },
    questionQuota: userId => ({ userId, used: 5, remaining: 0 }),
    resetQuestionQuota: (userId, actorId) => { resets.push({ userId, actorId }); return { userId, used: 0, remaining: 5 }; },
    globalQuestionQuota: () => ({ total: 20, totalLimit: 20, requests: 120, requestLimit: 120 }),
    resetGlobalQuestionQuota: actorId => { globalResets.push(actorId); return { total: 0, totalLimit: 20, requests: 0, requestLimit: 120 }; },
    questionModelSettings: () => ({ model: 'gpt-6.1-sol', models: [{id:'gpt-6.1-sol'}] }),
    setQuestionModel: (model,actorId) => { if (!['gpt-6.1-sol','gpt-6.1-terra','gpt-6-luna'].includes(model)) throw new Error('Unsupported model'); modelChanges.push({model,actorId}); return {model}; },
    subscribe: async () => { edits++; }, unsubscribe: async () => { edits++; }, setBan: async () => { edits++; } });
  t.after(() => dashboard.close());
  // Emulate the TLS proxy with an explicit Host header (fetch derives Host from URL).
  const request = (path, options = {}) => new Promise((resolve, reject) => {
    const req = httpRequest('http://127.0.0.1:' + dashboard.port + path, {
      method: options.method ?? 'GET', headers: { host: 'admin.example.test', 'x-forwarded-proto': 'https', ...options.headers },
    }, response => {
      const chunks = [], headers = new Headers();
      for (const [name, value] of Object.entries(response.headers)) {
        for (const item of Array.isArray(value) ? value : [value]) if (item !== undefined) headers.append(name, item);
      }
      response.on('data', chunk => chunks.push(chunk));
      response.on('end', () => resolve(new Response(Buffer.concat(chunks), { status: response.statusCode, headers })));
    });
    req.on('error', reject); req.end(options.body);
  });
  async function login() {
    const response = await request('/auth/login');
    assert.equal(response.status, 303);
    const authorize = new URL(response.headers.get('location'));
    assert.equal(authorize.origin, 'https://discord.com');
    assert.equal(authorize.searchParams.get('scope'), 'identify');
    assert.equal(authorize.searchParams.get('prompt'), 'none');
    const cookie = response.headers.getSetCookie()[0].split(';')[0];
    const callback = '/auth/callback?code=synthetic-code&state=' + authorize.searchParams.get('state');
    return { cookie, callback };
  }
  return { request, login, reloadChatLimits: () => createChatLimitSettings({ directory }).read(), setIdentity: value => { identity = value; }, setClock: value => { clock = value; },
    playerActions: () => playerActions,
    resets: () => resets, globalResets: () => globalResets, modelChanges: () => modelChanges, billingReads: () => billingReads, creditReads: () => creditReads, connectionTests: () => connectionTests,
    counts: () => ({ calls, snapshots, edits }) };
}

test('Player Bot sub-page and controls share owner OAuth and CSRF protection', async t => {
  const f = await fixture(t);
  assert.equal((await f.request('/api/player/status')).status, 401);
  assert.equal((await f.request('/api/player/chat-limits')).status, 401);
  assert.equal((await f.request('/api/player/poll', { method: 'POST' })).status, 401);
  assert.equal((await f.request('/api/player/match-model', { method: 'POST' })).status, 401);
  assert.equal((await f.request('/api/player/account', { method: 'POST' })).status, 401);
  const attempt = await f.login();
  const callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  const page = await f.request('/player', { headers: { cookie } });
  assert.equal(page.status, 200);
  const html = await page.text();
  assert.match(html, /name="tabonyDailyQuestions" type="number" min="0" max="50"/);
  const csrf = html.match(/const token='([a-f0-9]+)'/)[1];
  assert.equal((await f.request('/api/player/status', { headers: { cookie } })).status, 200);
  const headers = { cookie, origin: settings.origin, 'x-nations-token': csrf, 'content-type': 'application/json' };
  for (const route of ['/api/player/settings', '/api/player/poll', '/api/player/match-model', '/api/player/account', '/api/player/chat-limits']) {
    assert.equal((await f.request(route, { method: 'POST', headers: { ...headers, 'x-nations-token': 'forged' } })).status, 403);
    assert.equal((await f.request(route, { method: 'POST', headers: { ...headers, origin: 'https://evil.test' } })).status, 403);
  }
  const path = '/api/player/chat-limits';
  const defaults = await (await f.request(path, { headers: { cookie } })).json();
  assert.deepEqual(defaults, { revision: 0, limits: {
    tabonyDailyQuestions: 50, sharedDailyQuestions: 200, sharedDailyApiRequests: 1200,
    followUpMinutes: 100, maxPendingChat: 10, maxChatLineCharacters: 255,
  } });
  const update = limits => f.request(path, { method: 'POST', headers,
    body: JSON.stringify({ revision: defaults.revision, limits }) });
  for (const [name, maximum] of Object.entries(defaults.limits)) {
    assert.equal((await update({ ...defaults.limits, [name]: maximum + 1 })).status, 400);
  }
  const limits = { ...defaults.limits, tabonyDailyQuestions: 25, maxPendingChat: 0, maxChatLineCharacters: 140 };
  const saved = await update(limits);
  assert.equal(saved.status, 200);
  assert.deepEqual(await saved.json(), { revision: 1, limits });
  assert.deepEqual(f.reloadChatLimits().limits, limits);
  assert.equal((await update(defaults.limits)).status, 409);
  assert.equal((await f.request('/api/player/poll', { method: 'POST', headers })).status, 200);
  assert.equal((await f.request('/api/player/settings', { method: 'POST', headers, body: JSON.stringify({ settings: {}, revision: 0, actor: 'forged' }) })).status, 200);
  assert.equal(f.playerActions().at(-1).actor, owner);
  const modelChange = { matchId: '4000', modelId: 'initial', previousModel: 'human-baseline-v2', actor: 'forged' };
  assert.equal((await f.request('/api/player/match-model', { method: 'POST', headers, body: JSON.stringify(modelChange) })).status, 200);
  assert.deepEqual(f.playerActions().at(-1), { action: 'match-model', input: modelChange, actor: owner });
});

test('question quota reset requires owner authentication, matching origin and CSRF and records the actor', async t => {
  const f = await fixture(t), path = '/api/question-quotas/' + owner;
  assert.equal((await f.request(path)).status, 401);
  assert.equal((await f.request(path, { method: 'POST' })).status, 401);
  const attempt = await f.login(), callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  const html = await (await f.request('/', { headers: { cookie } })).text();
  assert.ok(html.includes('value="' + owner + '"'), 'Owner can inspect their own quota without copying an ID');
  const csrf = html.match(/const token='([a-f0-9]+)'/)[1];
  assert.equal((await f.request(path, { headers: { cookie } })).status, 200);
  const headers = { cookie, origin: settings.origin, 'x-nations-token': csrf };
  assert.equal((await f.request(path, { method: 'POST', headers: { cookie } })).status, 403);
  assert.equal((await f.request(path, { method: 'POST', headers: { ...headers, origin: 'https://evil.test' } })).status, 403);
  assert.equal((await f.request(path, { method: 'POST', headers: { ...headers, 'x-nations-token': 'forged' } })).status, 403);
  assert.equal(f.resets().length, 0);
  assert.equal((await f.request('/api/question-quotas/not-an-id', { method: 'POST', headers })).status, 400);
  const response = await f.request(path, { method: 'POST', headers });
  assert.equal(response.status, 200); assert.equal((await response.json()).remaining, 5);
  assert.deepEqual(f.resets(), [{ userId: owner, actorId: owner }]);
  assert.equal((await f.request(path, { method: 'DELETE', headers })).status, 404);
});

test('global question quota reset requires owner HTTPS, POST, matching origin and CSRF and records the actor', async t => {
  const f = await fixture(t), path = '/api/question-quotas/global';
  assert.equal((await f.request(path)).status, 401);
  assert.equal((await f.request(path, { method: 'POST' })).status, 401);
  const attempt = await f.login(), callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  const html = await (await f.request('/', { headers: { cookie } })).text();
  const csrf = html.match(/const token='([a-f0-9]+)'/)[1];
  assert.equal((await (await f.request(path, { headers: { cookie } })).json()).total, 20);
  const headers = { cookie, origin: settings.origin, 'x-nations-token': csrf };
  for (const rejected of [{ cookie }, { ...headers, origin: 'https://evil.test' }, { ...headers, 'x-nations-token': 'forged' }, { ...headers, 'x-forwarded-proto': 'http' }]) {
    assert.equal((await f.request(path, { method: 'POST', headers: rejected })).status, 403);
  }
  assert.deepEqual(f.globalResets(), []);
  assert.equal((await f.request(path, { method: 'DELETE', headers })).status, 404);
  const response = await f.request(path, { method: 'POST', headers });
  assert.equal(response.status, 200); assert.equal(response.headers.get('cache-control'), 'no-store');
  assert.deepEqual(await response.json(), { total: 0, totalLimit: 20, requests: 0, requestLimit: 120 });
  assert.deepEqual(f.globalResets(), [owner]); assert.deepEqual(f.resets(), []);
});

test('model discovery and changes require owner HTTPS; mutations require POST, exact origin and CSRF', async t => {
  const f=await fixture(t),path='/api/question-model';
  assert.equal((await f.request(path)).status,401); assert.equal((await f.request(path,{method:'POST'})).status,401);
  const attempt=await f.login(),callback=await f.request(attempt.callback,{headers:{cookie:attempt.cookie}});
  const cookie=callback.headers.getSetCookie().find(value=>value.startsWith('__Host-nations-admin=')).split(';')[0];
  const html=await(await f.request('/',{headers:{cookie}})).text(),csrf=html.match(/const token='([a-f0-9]+)'/)[1];
  const headers={cookie,origin:settings.origin,'x-nations-token':csrf,'content-type':'application/json'};
  assert.equal((await(await f.request(path,{headers:{cookie}})).json()).model,'gpt-6.1-sol');
  for(const rejected of [{cookie},{...headers,origin:'https://evil.test'},{...headers,'x-nations-token':'forged'},{...headers,'x-forwarded-proto':'http'}])assert.equal((await f.request(path,{method:'POST',headers:rejected,body:JSON.stringify({model:'gpt-6.1-terra'})})).status,403);
  assert.deepEqual(f.modelChanges(),[]);
  assert.equal((await f.request(path,{method:'POST',headers,body:JSON.stringify({model:'unsupported'})})).status,400);
  assert.equal((await f.request(path,{method:'POST',headers,body:'{broken'})).status,400);
  const response=await f.request(path,{method:'POST',headers,body:JSON.stringify({model:'gpt-6.1-terra'})});
  assert.equal(response.status,200);assert.equal(response.headers.get('cache-control'),'no-store');
  assert.deepEqual(f.modelChanges(),[{model:'gpt-6.1-terra',actorId:owner}]);assert.equal(f.connectionTests(),0);
  assert.equal((await f.request(path,{method:'DELETE',headers})).status,404);
});

test('OpenAI connection test requires owner HTTPS, POST, exact origin and CSRF; reads never invoke it', async t => {
  const f = await fixture(t), path = '/api/openai-test';
  assert.equal((await f.request(path, { method: 'POST' })).status, 401);
  const attempt = await f.login(), callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  const html = await (await f.request('/', { headers: { cookie } })).text();
  const csrf = html.match(/const token='([a-f0-9]+)'/)[1];
  const headers = { cookie, origin: settings.origin, 'x-nations-token': csrf };
  assert.equal((await f.request(path, { headers })).status, 404);
  await f.request('/api/status', { headers });
  await f.request('/api/openai-credit', { headers });
  assert.equal((await f.request(path, { method: 'POST', headers: { cookie } })).status, 403);
  assert.equal((await f.request(path, { method: 'POST', headers: { ...headers, origin: 'https://evil.test' } })).status, 403);
  assert.equal((await f.request(path, { method: 'POST', headers: { ...headers, 'x-nations-token': 'forged' } })).status, 403);
  assert.equal((await f.request(path, { method: 'POST', headers: { ...headers, 'x-forwarded-proto': 'http' } })).status, 403);
  assert.equal((await f.request(path, { method: 'DELETE', headers })).status, 404);
  assert.equal(f.connectionTests(), 0);
  const result = await f.request(path, { method: 'POST', headers });
  assert.equal(result.status, 200); assert.equal(result.headers.get('cache-control'), 'no-store');
  assert.equal((await result.json()).ok, true);
  assert.equal(f.connectionTests(), 1);
});

test('public admin pages disclose no state; APIs require authentication and HTTPS', async t => {
  const f = await fixture(t);
  const landing = await f.request('/');
  const html = await landing.text();
  assert.ok(html.includes('Logga in med Discord'));
  assert.equal(html.includes('owner-only'), false);
  assert.equal((await f.request('/api/status')).status, 401);
  assert.equal((await f.request('/api/thinking')).status, 401);
  assert.equal((await f.request('/api/railway-billing')).status, 401);
  assert.equal((await f.request('/api/openai-credit')).status, 401);
  assert.equal((await f.request('/api/subscriptions', { method: 'POST' })).status, 401);
  for (const method of ['POST', 'DELETE']) assert.equal((await f.request('/api/bans/' + owner, { method })).status, 401);
  assert.equal((await f.request('/api/status', { headers: { host: 'evil.test' } })).status, 403);
  assert.equal((await f.request('/', { headers: { 'x-forwarded-proto': 'http' } })).status, 403);
  assert.deepEqual(f.counts(), { calls: 0, snapshots: 0, edits: 0 });
  assert.equal(f.billingReads(), 0);
  assert.equal(f.creditReads(), 0);
});

test('OpenAI credit is only fetched for an authenticated owner over HTTPS and does not block normal status', async t => {
  const f = await fixture(t), attempt = await f.login();
  const callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  assert.equal((await f.request('/api/status', { headers: { cookie } })).status, 200);
  assert.equal(f.creditReads(), 0);
  assert.equal((await f.request('/api/openai-credit', { headers: { cookie, 'x-forwarded-proto': 'http' } })).status, 403);
  assert.equal(f.creditReads(), 0);
  const response = await f.request('/api/openai-credit', { headers: { cookie } });
  assert.equal(response.status, 200); assert.equal(response.headers.get('cache-control'), 'no-store');
  assert.equal((await response.json()).remainingCreditUsd, 4.7); assert.equal(f.creditReads(), 1);
});

test('Railway billing requires an owner session and returns no-store data independently of normal status', async t => {
  const f = await fixture(t), attempt = await f.login();
  const callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  assert.equal((await f.request('/api/status', { headers: { cookie } })).status, 200);
  const html = await (await f.request('/', { headers: { cookie } })).text();
  assert.match(html, /Railway · kvarvarande kreditsaldo/);
  assert.match(html, /platform\.openai\.com\/settings\/organization\/billing\/credit-grants/);
  assert.doesNotMatch(html, /fetch\('\/api\/openai-credit'|Beräknad kredit/);
  assert.equal(f.billingReads(), 0);
  assert.equal((await f.request('/api/railway-billing', { headers: { cookie, 'x-forwarded-proto': 'http' } })).status, 403);
  assert.equal(f.billingReads(), 0);
  const response = await f.request('/api/railway-billing', { headers: { cookie } });
  assert.equal(response.status, 200); assert.equal(response.headers.get('cache-control'), 'no-store');
  assert.equal((await response.json()).remainingCreditUsd, 4.66);
  assert.equal(f.billingReads(), 1);
});

test('OAuth state is browser-bound, expires, is single-use and cannot authorize another user', async t => {
  const f = await fixture(t);
  let attempt = await f.login();
  assert.equal((await f.request(attempt.callback)).status, 400);
  assert.equal(f.counts().calls, 0);
  f.setClock(300001);
  assert.equal((await f.request(attempt.callback, { headers: { cookie: attempt.cookie } })).status, 400);
  attempt = await f.login(); f.setIdentity('111111111111111111');
  const rejected = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  assert.equal(rejected.status, 403);
  assert.equal(rejected.headers.getSetCookie().some(value => value.startsWith('__Host-nations-admin=')), false);
  assert.equal((await f.request(attempt.callback, { headers: { cookie: attempt.cookie } })).status, 400);
  assert.equal((await f.request('/api/status')).status, 401);
});

test('owner session protects page and edits, rejects forged CSRF, and ends on logout', async t => {
  const f = await fixture(t), attempt = await f.login();
  const callback = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  assert.equal(callback.status, 303);
  const sessionCookie = callback.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin='));
  for (const flag of ['Secure', 'HttpOnly', 'SameSite=Lax', 'Path=/']) assert.ok(sessionCookie.includes(flag));
  const cookie = sessionCookie.split(';')[0];
  const page = await f.request('/', { headers: { cookie } });
  const html = await page.text(), csrf = html.match(/const token='([a-f0-9]+)'/)[1];
  assert.ok(html.includes('Logga ut'));
  assert.equal(html.includes(settings.clientSecret), false); assert.equal(html.includes('synthetic-access-token'), false);
  assert.equal((await f.request('/api/status', { headers: { cookie } })).status, 200);
  const headers = { cookie, origin: settings.origin, 'content-type': 'application/json', 'x-nations-token': csrf };
  const body = JSON.stringify({ username: 'Kayser', userId: owner });
  assert.equal((await f.request('/api/subscriptions', { method: 'POST', body, headers: { ...headers, origin: 'https://evil.test' } })).status, 403);
  assert.equal((await f.request('/api/subscriptions', { method: 'POST', body, headers: { ...headers, 'x-nations-token': 'forged' } })).status, 403);
  assert.equal((await f.request('/api/subscriptions', { method: 'POST', body, headers })).status, 200);
  assert.equal(f.counts().edits, 1);
  assert.equal((await f.request('/api/subscriptions/Kayser', { method: 'DELETE', headers })).status, 200);
  for (const method of ['POST', 'DELETE']) {
    assert.equal((await f.request('/api/bans/' + owner, { method, headers: { ...headers, 'x-nations-token': 'forged' } })).status, 403);
    assert.equal((await f.request('/api/bans/' + owner, { method, headers })).status, 200);
  }
  assert.equal(f.counts().edits, 4);
  assert.equal((await f.request('/auth/logout', { headers })).status, 403);
  assert.equal((await f.request('/auth/logout', { method: 'POST', headers })).status, 303);
  assert.equal((await f.request('/api/status', { headers: { cookie } })).status, 401);
});

test('owner sessions expire and OAuth failures do not expose secrets', async t => {
  const f = await fixture(t), attempt = await f.login();
  const response = await f.request(attempt.callback, { headers: { cookie: attempt.cookie } });
  const cookie = response.headers.getSetCookie().find(value => value.startsWith('__Host-nations-admin=')).split(';')[0];
  f.setClock(3600001);
  assert.equal((await f.request('/api/status', { headers: { cookie } })).status, 401);
  const auth = createDiscordAuth(settings, { fetcher: async () => { throw new Error(settings.clientSecret); } });
  let headers = {}, body = '';
  const res = { setHeader: (key, value) => { headers[key] = value; }, writeHead: (status, values) => { res.status = status; Object.assign(headers, values); }, end: value => { body = value ?? ''; } };
  await auth.handle({ method: 'GET', headers: {} }, res, new URL(settings.origin + '/auth/login'));
  const state = new URL(headers.location).searchParams.get('state');
  await auth.handle({ method: 'GET', headers: { cookie: '__Host-nations-login=' + state } }, res, new URL(settings.origin + '/auth/callback?code=code&state=' + state));
  assert.equal(res.status, 502); assert.equal(body.includes(settings.clientSecret), false);
});

test('cloud admin settings are opt-in and reject incomplete or unsafe setup', () => {
  assert.equal(adminSettings({}), null);
  assert.throws(() => adminSettings({ NATIONS_ADMIN_ENABLED: '1' }));
  assert.throws(() => createDiscordAuth({ ...settings, origin: 'http://admin.example.test' }));
  assert.throws(() => createDiscordAuth({ ...settings, origin: 'https://admin.example.test/path' }));
  assert.throws(() => createDiscordAuth({ ...settings, ownerId: 'not-an-id' }));
});

function persistentFixture(t) {
  const dir = mkdtempSync(join(tmpdir(), 'nations-session-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'admin-sessions.json'); let clock = 1000;
  const open = (custom = settings) => createDiscordAuth(custom, { sessionPath: path, now: () => clock, fetcher: async url =>
    url.endsWith('/oauth2/token') ? Response.json({ access_token: 'private-oauth-token', token_type: 'Bearer', scope: 'identify' }) : Response.json({ id: owner }) });
  const call = async (auth, path, headers = {}, method = 'GET') => {
    const res = { status: 0, headers: {}, body: '', setHeader(key, value) { this.headers[key] = value; },
      writeHead(status, values) { this.status = status; Object.assign(this.headers, values); }, end(value = '') { this.body = value; } };
    await auth.handle({ method, headers }, res, new URL(path, settings.origin)); return res;
  };
  const login = async (auth, remember) => {
    const start = await call(auth, '/auth/login' + (remember ? '?remember=1' : ''));
    const state = new URL(start.headers.location).searchParams.get('state');
    const done = await call(auth, '/auth/callback?code=test&state=' + state, { cookie: start.headers['set-cookie'].split(';')[0] });
    assert.equal(done.status, 303);
    const cookie = done.headers['set-cookie'].find(value => value.startsWith('__Host-nations-admin='));
    return { cookie: cookie.split(';')[0], rawCookie: cookie };
  };
  return { path, open, call, login, setClock: value => { clock = value; } };
}

test('remembered owner sessions survive restart, store only token hashes, and expire after 30 days', async t => {
  const f = persistentFixture(t); let auth = f.open();
  const { cookie, rawCookie } = await f.login(auth, true);
  assert.ok(rawCookie.includes('Max-Age=2592000'));
  const saved = readFileSync(f.path, 'utf8');
  assert.equal(saved.includes(cookie.split('=')[1]), false);
  for (const secret of ['private-oauth-token', settings.clientSecret]) assert.equal(saved.includes(secret), false);
  const csrf = auth.session({ headers: { cookie } }).csrf;
  auth.close(); auth = f.open();
  f.setClock(86400000); assert.equal(auth.session({ headers: { cookie } }).csrf, csrf);
  assert.equal((await f.call(auth, '/auth/login', { cookie })).headers.location, '/');
  assert.equal(f.open({ ...settings, ownerId: '111111111111111111' }).session({ headers: { cookie } }), null);
  assert.equal(f.open({ ...settings, origin: 'https://other.example.test' }).session({ headers: { cookie } }), null);
  f.setClock(1000 + 30 * 86400000); assert.equal(auth.session({ headers: { cookie } }), null);
  assert.deepEqual(JSON.parse(readFileSync(f.path)).sessions, []);
});

test('logout revokes remembered sessions on disk; unchecked sessions last one hour and do not survive restart', async t => {
  const f = persistentFixture(t); let auth = f.open();
  const { cookie } = await f.login(auth, true), csrf = auth.session({ headers: { cookie } }).csrf;
  assert.equal((await f.call(auth, '/auth/logout', { cookie, origin: settings.origin, 'x-nations-token': csrf }, 'POST')).status, 303);
  auth.close(); auth = f.open(); assert.equal(auth.session({ headers: { cookie } }), null);
  const short = await f.login(auth, false); assert.ok(short.rawCookie.includes('Max-Age=3600'));
  assert.deepEqual(JSON.parse(readFileSync(f.path)).sessions, []);
  auth.close(); assert.equal(f.open().session({ headers: { cookie: short.cookie } }), null);
});

test('silent OAuth falls back once to consent and keeps remember choice without accepting a forged callback', async t => {
  const f = persistentFixture(t), auth = f.open();
  const start = await f.call(auth, '/auth/login?remember=1');
  const state = new URL(start.headers.location).searchParams.get('state');
  assert.equal((await f.call(auth, '/auth/callback?error=consent_required&state=' + state)).status, 400);
  const fallback = await f.call(auth, '/auth/callback?error=consent_required&state=' + state, { cookie: start.headers['set-cookie'].split(';')[0] });
  assert.equal(fallback.headers.location, '/auth/login?consent=1&remember=1');
  const next = await f.call(auth, fallback.headers.location);
  const url = new URL(next.headers.location); assert.equal(url.searchParams.get('prompt'), 'consent');
  const denied = await f.call(auth, '/auth/callback?error=consent_required&state=' + url.searchParams.get('state'), { cookie: next.headers['set-cookie'].split(';')[0] });
  assert.equal(denied.status, 400);
});

test('corrupt persistent session storage fails closed', t => {
  const f = persistentFixture(t); writeFileSync(f.path, '{broken');
  assert.throws(() => f.open());
});

test('login form CSP permits its Discord OAuth redirect and does not allow arbitrary origins', async t => {
  const f = await fixture(t);
  const landing = await f.request('/');
  const login = await f.request('/auth/login?remember=1');
  const destination = new URL(login.headers.get('location'));
  const csp = landing.headers.get('content-security-policy');
  const formAction = csp.split(';').map(s => s.trim()).find(s => s.startsWith('form-action ')).split(/\s+/).slice(1);
  assert.ok(formAction.includes(destination.origin), 'browser blocks form redirect unless Discord is an allowed form destination');
  assert.deepEqual(formAction, ["'self'", 'https://discord.com']);
});
