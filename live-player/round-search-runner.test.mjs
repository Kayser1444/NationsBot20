import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { createRoundSearchRunner } from './round-search-runner.mjs';

function harness() {
  const children = [], timers = new Map();
  const runner = createRoundSearchRunner({
    python: 'python', script: 'runtime.py', idleMs: 120000,
    setTimer(fn, ms) { const id = Symbol(); timers.set(id, { fn, ms }); return id; },
    clearTimer(id) { timers.delete(id); },
    spawnProcess() {
      const child = new EventEmitter();
      child.stdin = new EventEmitter();
      child.stdout = new EventEmitter();
      child.stdout.setEncoding = () => {};
      child.requests = [];
      child.stdin.write = line => child.requests.push(JSON.parse(line));
      child.stdin.end = () => { child.ended = true; };
      child.kill = () => { child.killed = true; };
      child.reply = result => child.stdout.emit('data', JSON.stringify(result) + '\n');
      children.push(child);
      return child;
    },
  });
  return {
    runner, children, timers,
    advance(ms) {
      const match = [...timers].find(([, timer]) => timer.ms === ms);
      assert.ok(match, `No pending ${ms} ms timer`);
      timers.delete(match[0]);
      match[1].fn();
    },
  };
}

test('one worker serializes requests, stays warm, releases on idle and restarts on demand', async () => {
  const { runner, children, timers, advance } = harness();
  assert.equal(children.length, 0);
  const first = runner.run({ move: 1 }, 4500);
  const second = runner.run({ move: 2 }, 4500);
  const [child] = children;
  assert.deepEqual(child.requests, [{ move: 1 }]);
  child.stdout.emit('data', '{"valid"');
  child.stdout.emit('data', ':1}\n');
  assert.deepEqual(await first, { valid: 1 });
  assert.deepEqual(child.requests, [{ move: 1 }, { move: 2 }]);
  assert.ok(![...timers.values()].some(timer => timer.ms === 120000));
  child.reply({ valid: 2 });
  assert.deepEqual(await second, { valid: 2 });
  advance(120000);
  assert.equal(child.ended, true);
  const third = runner.run({ move: 3 }, 4500);
  assert.equal(children.length, 1, 'Only one worker may be resident while the old worker exits');
  child.emit('close', 0);
  assert.equal(children.length, 2);
  children[1].reply({ valid: 3 });
  assert.deepEqual(await third, { valid: 3 });
  runner.close();
  assert.equal(children[1].ended, true);
  children[1].emit('close', 0);
  assert.equal(timers.size, 0);
});

test('timed out work cannot feed a late response to the next request', async () => {
  const { runner, children, advance } = harness();
  const slow = runner.run({ move: 'slow' }, 1000);
  const expired = runner.run({ move: 'expired' }, 500);
  const next = runner.run({ move: 'next' }, 4500);
  const timeout = assert.rejects(slow, /timed out/);
  const queuedTimeout = assert.rejects(expired, /timed out/);
  advance(500);
  await queuedTimeout;
  advance(1000);
  await timeout;
  assert.equal(children[0].killed, true);
  children[0].reply({ stale: true });
  children[0].emit('close', null);
  assert.deepEqual(children[1].requests, [{ move: 'next' }]);
  children[1].reply({ valid: true });
  assert.deepEqual(await next, { valid: true });
  runner.close();
  children[1].emit('close', 0);
});
