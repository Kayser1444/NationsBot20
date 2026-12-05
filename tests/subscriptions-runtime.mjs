// Exercise the real monitor and dashboard in an isolated folder, with game traffic mocked.
import assert from 'node:assert/strict';
import { mkdtempSync, readdirSync, copyFileSync, cpSync, writeFileSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
const root = fileURLToPath(new URL('../', import.meta.url));
const dir = mkdtempSync(join(tmpdir(), 'nations-subscriptions-'));
for (const name of readdirSync(root)) if (name.endsWith('.mjs') || ['dashboard.html', 'player-dashboard.html'].includes(name)) copyFileSync(join(root, name), join(dir, name));
cpSync(join(root, 'live-player', 'chat-limits.mjs'), join(dir, 'live-player', 'chat-limits.mjs'));
for (const name of ['cards', 'faq', 'question']) cpSync(join(root, 'data', name), join(dir, 'data', name), { recursive: true });
writeFileSync(join(dir, 'sm-season.json'), JSON.stringify({ season: 11, divisions: {} }));
writeFileSync(join(dir, 'friends.json'), JSON.stringify({ subscriptions: {}, matches: [], discord: {} }));
const nativeFetch = globalThis.fetch, originalLog = console.log;
let origin, searches = 0;
const sockets = [];
console.log = (...values) => { const found = values.join(' ').match(/Statusfönster: (http:\/\/127\.0\.0\.1:\d+)/); if (found) origin = found[1]; };
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  readyState = 1;
  constructor(url) { super(); this.url = url; sockets.push(this); queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send() { this.dispatchEvent(new MessageEvent('message', { data: JSON.stringify({ replaying: false, move_number: 1, state: { game_over: 0, next_move_player: 'Tester' } }) })); }
  close() { this.readyState = 3; this.dispatchEvent(new Event('close')); }
};
globalThis.fetch = async (url, options) => {
  if (String(url).startsWith('http://127.0.0.1:')) return nativeFetch(url, options);
  assert.ok(String(url).startsWith('https://games.tabony.net/'), 'no Discord or other external calls');
  searches++;
  const archive = String(url).includes('/archive/');
  return new Response(`<h1>${archive ? 'Archived Ongoing Nations Matches' : 'Ongoing Nations Matches'}</h1>${archive ? '<li>None.</li>' : '<div class="card my-2"><div>Title: <span>Test match</span></div><div>Players: <span>Tester</span></div><a href="/nations/999001/"></a></div>'}`);
};
delete process.env.NATIONS_DISCORD_WEBHOOK;
delete process.env.NATIONS_DISCORD_BOT_TOKEN;
process.env.NATIONS_DATA_DIR = join(dir, 'data');
process.argv = [process.execPath, 'watch-kayser.mjs', '--config', 'friends.json', '--port', '0'];
try {
  await import(pathToFileURL(join(dir, 'watch-kayser.mjs')));
  const html = await (await fetch(origin)).text();
  const token = html.match(/const token='([a-f0-9]+)'/)[1];
  const initial = await (await fetch(origin + '/api/status')).json();
  assert.deepEqual(initial.playerNames, ['Tester'], 'names are collected even with no subscribers');
  assert.equal(initial.matches.length, 0, 'listing all players must not open unrelated match sockets');
  const headers = { origin, 'x-nations-token': token, 'content-type': 'application/json' };
  const added = await fetch(origin + '/api/subscriptions', { method: 'POST', headers, body: JSON.stringify({ username: 'Tester', userId: '229311536827465728' }) });
  assert.equal(added.status, 200);
  const state = await (await fetch(origin + '/api/status')).json();
  assert.equal(state.subscribers[0].username, 'Tester');
  assert.equal(state.users[0].username, 'Tester');
  assert.equal(state.users[0].userId, '229311536827465728');
  assert.equal(state.users[0].dm, true); assert.equal(state.users[0].language, 'en-US');
  assert.equal(state.users[0].matches[0].player, 'Tester');
  assert.equal(state.matches.length, 1);
  assert.equal(state.matches[0].connected, true);
  assert.deepEqual(state.playerNames, ['Tester']);
  assert.ok(searches >= 2, 'adding triggers immediate discovery of both listings');
  assert.equal((await fetch(origin + '/api/subscriptions/Tester', { method: 'DELETE', headers })).status, 200);
  const removed = await (await fetch(origin + '/api/status')).json();
  assert.equal(removed.subscribers.length, 0); assert.equal(removed.matches.length, 0);
  assert.equal(sockets[0].readyState, 3);
  assert.deepEqual(JSON.parse(readFileSync(join(dir, 'friends.json'), 'utf8')).subscriptions, {});
  const add = userId => fetch(origin + '/api/subscriptions', { method: 'POST', headers, body: JSON.stringify({ username: 'Tester', userId }) });
  const userId = '229311536827465728';
  assert.equal((await add(userId)).status, 200);
  assert.equal((await fetch(origin + '/api/bans/' + userId, { method: 'POST', headers })).status, 200);
  const banned = await (await fetch(origin + '/api/status')).json();
  assert.equal(banned.subscribers.length, 0); assert.equal(banned.matches.length, 0);
  assert.equal(banned.bannedUsers[0].userId, userId);
  assert.equal(banned.bannedUsers[0].nationsName, 'Tester');
  assert.equal(banned.users[0].banned, true); assert.equal(banned.users[0].username, null);
  assert.equal(sockets.at(-1).readyState, 3);
  assert.equal((await add(userId)).status, 400, 'admin cannot recreate a banned subscription');
  assert.equal((await add('821001820309815368')).status, 200, 'released name is available to its rightful owner');
  assert.equal((await fetch(origin + '/api/bans/' + userId, { method: 'DELETE', headers })).status, 200);
  const unbanned = await (await fetch(origin + '/api/status')).json();
  assert.equal(unbanned.bannedUsers.length, 0);
  assert.equal(unbanned.subscribers.length, 1);
  assert.equal(unbanned.subscribers[0].userId, '821001820309815368', 'unban never restores an old claim');
  const beforeShared = sockets.length;
  assert.equal((await add(userId)).status, 200, 'two accounts may watch the same player');
  const shared = await (await fetch(origin + '/api/status')).json();
  assert.equal(shared.subscribers.length, 2); assert.equal(shared.matches.length, 1);
  assert.equal(sockets.length, beforeShared, 'sharing a player opens no extra game connections');
  assert.equal((await fetch(origin + '/api/subscriptions/Tester', { method: 'DELETE', headers })).status, 400, 'ambiguous old admin deletion must not remove both subscribers');
  assert.equal((await fetch(origin + '/api/subscriptions/Tester?userId=' + userId, { method: 'DELETE', headers })).status, 200);
  const remaining = await (await fetch(origin + '/api/status')).json();
  assert.equal(remaining.subscribers.length, 1); assert.equal(remaining.matches.length, 1);
  assert.equal(remaining.subscribers[0].userId, '821001820309815368');
  const configFile = join(dir, 'friends.json'), withReminders = JSON.parse(readFileSync(configFile, 'utf8'));
  withReminders.reminderPreferences = {
    [userId]: { enabled: true, name: 'Tester', time: null, timezone: 'GMT' },
    '821001820309815368': { enabled: true, name: 'Tester', time: null, timezone: 'GMT' },
  };
  writeFileSync(configFile, JSON.stringify(withReminders));
  const combined = await (await fetch(origin + '/api/status')).json();
  assert.equal(combined.subscribers.length, 2, 'count both services once per Discord user');
  assert.equal(combined.subscribers.find(user => user.userId === userId).notifications, false);
  assert.equal(combined.subscribers.find(user => user.userId === userId).reminders, true);
  assert.equal((await fetch(origin + '/api/subscriptions/Tester?userId=' + userId, { method: 'DELETE', headers })).status, 200);
  const afterReminder = await (await fetch(origin + '/api/status')).json();
  assert.equal(afterReminder.subscribers.length, 1); assert.equal(afterReminder.matches.length, 1);
  assert.equal(JSON.parse(readFileSync(configFile, 'utf8')).reminderPreferences[userId].enabled, false);
  assert.equal((await fetch(origin + '/api/subscriptions/Tester?userId=821001820309815368', { method: 'DELETE', headers })).status, 200);
  const afterBoth = await (await fetch(origin + '/api/status')).json();
  assert.equal(afterBoth.subscribers.length, 0); assert.equal(afterBoth.matches.length, 0);
  assert.equal(JSON.parse(readFileSync(configFile, 'utf8')).reminderPreferences['821001820309815368'].enabled, false);
} finally {
  process.emit('SIGTERM'); console.log = originalLog;
  rmSync(dir, { recursive: true, force: true });
}
console.log('PASS: live subscription edits persist, discover matches immediately, and close unused sockets.');
