import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { PublicRoundSession, readPublicHistory } from './public-round.mjs';

const snapshot = number => ({
  state: { move_number: number, round: 2, round_starts: { 2: 10 }, phase: 'Action Phase',
    next_move_choice: 'Which action?', next_move_options: ['Buy', 'Pass'], growth_allowances: { A: 2, B: 2 } },
  log: 'Beginning of Round 2A!\n' + 'An action.\n'.repeat(number - 10),
});

test('public replay waits for the initial live position and restores contiguous positions', async () => {
  class Socket extends EventEmitter {
    constructor() { super(); queueMicrotask(() => this.emit('open')); }
    send(payload) {
      const request = JSON.parse(payload);
      if (!request) {
        this.emit('message', JSON.stringify({ visitor: 'connected' }));
        this.emit('message', JSON.stringify({ ...snapshot(12), move_number: 12, replaying: false }));
        return;
      }
      const position = request.replay.to;
      this.emit('message', JSON.stringify({ ...snapshot(position), move_number: 12, replay_position: position, replaying: true }));
    }
    terminate() { this.emit('close'); }
  }
  assert.deepEqual(await readPublicHistory('3310', 10, 12, { Socket }), [snapshot(10), snapshot(11)]);
  await assert.rejects(readPublicHistory('3310', 10, 13, { Socket }), /Match changed/);
});

test('cold reconnect and continuous observation supply the same state and history to the scorer', async () => {
  const warm = new PublicRoundSession(), cold = new PublicRoundSession(), incomplete = new PublicRoundSession();
  const root = snapshot(12);
  root.state.next_move_choice = 'Which action? (2 remaining)';
  warm.observe(snapshot(10));
  warm.observe(snapshot(11));
  for (const session of [warm, cold, incomplete]) session.observe(root);
  const score = request => request;
  const recover = async () => [snapshot(10), snapshot(11)];
  assert.deepEqual(await cold.decide('3310', root.state, {}, { recover, score }),
    await warm.decide('3310', root.state, {}, { recover: () => assert.fail('Already observed'), score }));
  assert.equal((await incomplete.decide('3310', root.state, {},
    { recover: async () => [snapshot(11)], score: () => assert.fail('Unverified continuity') })).compared, false);
});

test('planned placements need the matching board and stop at an opponent decision', () => {
  const session = new PublicRoundSession();
  const root = { ...snapshot(10).state, next_move_player: 'A' };
  const next = { ...root, move_number: 11, next_move_choice: 'Place card where?', next_move_options: ['BM1', 'BM2', 'UNDO'],
    players: { A: { slots: { BM1: 'Mne' } } } };
  const position = { next_move_choice: next.next_move_choice, next_move_options: ['BM2', 'BM1'], players: next.players };
  const step = { move: 'BM2', position };
  session.rememberPlan(root, [step]);
  assert.equal(session.plannedMove(next), 'BM2');
  assert.equal(session.plannedMove(next), null);
  session.rememberPlan(root, [step]);
  assert.equal(session.plannedMove({ ...next, players: { A: { slots: { BM1: 'Other' } } } }), null);
  assert.equal(session.plannedMove(next), null);
  session.rememberPlan(root, [step]);
  session.observe({ ...snapshot(11), state: { ...next, next_move_player: 'B' } });
  assert.equal(session.plannedMove(next), null);
});

test('a spent action refreshes the next planned main prompt but keeps placement and a timed-out plan', async () => {
  const session = new PublicRoundSession();
  const first = snapshot(10);
  first.state = { ...first.state, next_move_player: 'A' };
  const place = snapshot(11);
  place.state = { ...place.state, next_move_player: 'A', next_move_choice: 'Place card where?',
    next_move_options: ['BM1', 'BM2'] };
  const next = snapshot(12);
  next.state = { ...next.state, next_move_player: 'A' };
  const last = snapshot(13);
  last.state = { ...last.state, next_move_player: 'A' };
  const plan = [
    { move: 'BM1', position: place.state },
    { move: 'Buy', position: next.state },
    { move: 'Buy', position: last.state },
  ];
  session.observe(first);
  session.rememberPlan(first.state, plan);
  session.recordAction(first.state, 'Buy');
  session.observe(place);
  assert.equal(await session.chooseCuratedMove('3310', place.state, {}, () => assert.fail('Placement keeps plan')), 'BM1');
  session.observe(next);
  assert.equal(await session.chooseCuratedMove('3310', next.state, {}, payload => {
    assert.equal(payload.main_action_refresh, true);
    return { trusted: true, compared: false, move: 'Pass' };
  }), 'Buy');
  session.recordAction(next.state, 'Buy');
  session.observe(last);
  assert.equal(await session.chooseCuratedMove('3310', last.state, {}, payload => {
    assert.equal(payload.main_action_refresh, true);
    return { trusted: true, compared: true, move: 'Pass' };
  }), 'Pass');
});

test('a free undeployment does not refresh the following main action', async () => {
  const session = new PublicRoundSession();
  const first = snapshot(10);
  first.state = { ...first.state, next_move_player: 'A' };
  const next = snapshot(11);
  next.state = { ...next.state, next_move_player: 'A' };
  session.observe(first);
  session.rememberPlan(first.state, [{ move: 'Buy', position: next.state }]);
  session.recordAction(first.state, 'Undeploy from BM1');
  session.observe(next);
  assert.equal(await session.chooseCuratedMove('3310', next.state, {}, () => assert.fail('Free move keeps plan')), 'Buy');
});
