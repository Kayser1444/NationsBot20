import { isMainAction } from './action-prompt.mjs';
import WebSocket from 'ws';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { origin, safeOption } from './tabony.mjs';
import { createRoundSearchRunner } from './round-search-runner.mjs';

export const publicRoundId = 'public-round-100k';
export const direct100kId = 'rl-556d1e2a9f9d1fcf2422791c';
const runtime = fileURLToPath(new URL('./round-search/runtime.py', import.meta.url));
const maxDecisions = 120;
const defaultPython = process.env.NATIONS_PUBLIC_ROUND_PYTHON ?? 'python3';
const configuredIdleMs = Number(process.env.NATIONS_PUBLIC_ROUND_IDLE_MS?.trim() || NaN);
const idleMs = Number.isSafeInteger(configuredIdleMs) && configuredIdleMs >= 0 && configuredIdleMs <= 300000
  ? configuredIdleMs : 120000;
let warmRunner;

function entry(message) {
  if (typeof message.log !== 'string') throw new Error('Public history has no log');
  const state = message.state;
  // Only this round's log is needed for the action counter and temporary effects.
  const start = message.log.lastIndexOf('Beginning of Round ');
  return {state, log: message.log.slice(Math.max(0, start))};
}

export function readPublicHistory(matchId, start, latest, { Socket = WebSocket, timeoutMs = 6500 } = {}) {
  if (!/^\d{1,10}$/.test(matchId) || !Number.isSafeInteger(start) || start < 0 ||
      !Number.isSafeInteger(latest) || latest - start < 0 || latest - start > maxDecisions) {
    return Promise.reject(new Error('Public replays are outside the recovery window'));
  }
  if (start === latest) return Promise.resolve([]);
  return new Promise((resolve, reject) => {
    const socket = new Socket(`wss://games.tabony.net/ws/nations/${matchId}/`, {
      origin, handshakeTimeout: timeoutMs, maxPayload: 4 * 1024 * 1024,
    });
    const history = [];
    let next = start;
    let settled = false;
    let started = false;
    function finish(error) {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      socket.terminate();
      if (error) reject(error); else resolve(history);
    }
    const timeout = setTimeout(() => finish(new Error('Public replay recovery timed out')), timeoutMs);
    socket.on('error', finish);
    socket.on('close', () => finish(new Error('Public replay connection closed')));
    const request = () => socket.send(JSON.stringify({replay: {to: next}}));
    socket.on('open', () => socket.send('null'));
    socket.on('message', bytes => {
      try {
        const reply = JSON.parse(bytes);
        if (!started && reply.replaying === false && reply.state) {
          if (reply.move_number !== latest) return finish(new Error('Match changed before public replay recovery'));
          started = true;
          request();
          return;
        }
        if (!reply.replaying) return;
        if (reply.move_number !== latest || reply.replay_position !== next || reply.state?.move_number !== next) {
          return finish(new Error('Match changed during public replay recovery'));
        }
        history.push(entry(reply));
        if (++next === latest) finish(); else request();
      } catch (error) { finish(error); }
    });
  });
}

export function runPublicRound(request, { python = defaultPython,
                                         timeoutMs = 4500 } = {}) {
  if (idleMs && python === defaultPython) {
    warmRunner ??= createRoundSearchRunner({ python, script: runtime, idleMs, report: message => console.log(message) });
    return warmRunner.run(request, timeoutMs);
  }
  return new Promise((resolve, reject) => {
    const child = spawn(python, ['-B', runtime], {
      env: {...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1'},
      stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true,
    });
    const timeout = setTimeout(() => { child.kill(); reject(new Error('Round search timed out')); }, timeoutMs);
    child.on('error', error => { clearTimeout(timeout); reject(error); });
    child.stdin.on('error', () => {});
    let output = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      output += chunk;
      if (output.length > 512 * 1024) child.kill();
    });
    child.on('close', code => {
      clearTimeout(timeout);
      try {
        if (code !== 0) throw new Error('Round search process failed');
        resolve(JSON.parse(output));
      } catch (error) { reject(error); }
    });
    child.stdin.end(JSON.stringify(request) + '\n');
  });
}

export function closePublicRoundSearch() {
  warmRunner?.close();
  warmRunner = undefined;
}

export class PublicRoundSession {
  history = [];
  previous = null;
  attempted = null;
  plan = null;
  refreshPending = false;

  clearPlan() { this.plan = null; }

  recordAction(state, move) {
    if (isMainAction(state.next_move_choice) && move !== 'Pass' && !move.startsWith('Undeploy from ')) {
      this.refreshPending = true;
    }
  }

  async chooseCuratedMove(matchId, state, rules, score = runPublicRound) {
    const planned = this.plannedMove(state);
    const main = isMainAction(state.next_move_choice);
    const refresh = main && this.refreshPending && safeOption(state, planned) && process.env.NATIONS_PUBLIC_ROUND_REFRESH !== '0';
    if (main) this.refreshPending = false;
    if (safeOption(state, planned) && !refresh) return planned;
    try {
      const result = await this.decide(matchId, state, rules, {
        score: payload => score({ ...payload, curated: true, ...(refresh ? { main_action_refresh: true } : {}) }),
      });
      if (result.trusted && safeOption(state, result.move) && (!refresh || result.compared)) {
        this.rememberPlan(state, result.plan);
        return result.move;
      }
    } catch (error) {
      if (!refresh) throw error;
    }
    return planned;
  }

  rememberPlan(state, steps) {
    this.plan = steps?.length ? { round: state.round, moveNumber: state.move_number + 1,
      actor: state.next_move_player, steps: [...steps] } : null;
  }

  plannedMove(state) {
    const plan = this.plan;
    if (!plan) return null;
    const { move, position } = plan.steps[0];
    const legal = choices => choices.filter(choice => choice !== 'UNDO' && choice !== 'Resign').sort();
    if (state.round !== plan.round || state.move_number !== plan.moveNumber || state.next_move_player !== plan.actor ||
        !state.next_move_options.includes(move) || !isDeepStrictEqual(legal(state.next_move_options), legal(position.next_move_options)) ||
        Object.entries(position).some(([key, value]) => key !== 'next_move_options' && !isDeepStrictEqual(state[key], value))) {
      this.clearPlan();
      return null;
    }
    plan.steps.shift();
    if (plan.steps.length) plan.moveNumber += 1;
    else this.clearPlan();
    return move;
  }

  observe(message) {
    const current = entry(message);
    const previous = this.previous;
    if (previous?.state.round !== current.state.round || previous.state.next_move_player !== current.state.next_move_player ||
        current.state.move_number > previous.state.move_number + 1 || current.state.move_number < previous.state.move_number ||
        (current.state.move_number === previous.state.move_number && current.log !== previous.log) ||
        !current.log.startsWith(previous.log)) this.refreshPending = false;
    if (this.plan && (current.state.round !== this.plan.round || current.state.next_move_player !== this.plan.actor ||
        current.state.move_number > this.plan.moveNumber || (previous && !current.log.startsWith(previous.log)))) this.clearPlan();
    if (previous?.state.round !== current.state.round) {
      this.history = [];
      this.attempted = null;
    } else if (current.state.move_number === previous.state.move_number + 1 &&
               current.log.startsWith(previous.log)) {
      this.history.push(previous);
    } else if (current.state.move_number !== previous.state.move_number || current.log !== previous.log) {
      this.history = [];
      this.attempted = null;
    }
    this.previous = current;
  }

  async decide(matchId, state, rules, { recover = readPublicHistory, score = runPublicRound } = {}) {
    const start = state.round_starts?.[state.round];
    if (!this.previous || this.previous.state.move_number !== state.move_number ||
        !Number.isSafeInteger(start) || state.phase !== 'Action Phase' || !isMainAction(state.next_move_choice) ||
        state.next_move_options.length < 2 || !rules || !state.growth_allowances || state.move_number - start > maxDecisions) {
      return {move: null, compared: false, reason: 'ineligible'};
    }
    const first = this.history[0]?.state.move_number ?? this.previous.state.move_number;
    if (first !== start) {
      if (this.attempted === state.round) return {move: null, compared: false, reason: 'history unavailable'};
      this.attempted = state.round;
      const recovered = await recover(matchId, start, state.move_number);
      if (recovered.length !== state.move_number - start ||
          recovered.some((item, index) => item.state.round !== state.round ||
            item.state.move_number !== start + index ||
            !(recovered[index + 1] ?? this.previous).log.startsWith(item.log))) {
        return {move: null, compared: false, reason: 'inconsistent public history'};
      }
      this.history = recovered;
    }
    return score({history: this.history, root: this.previous, state: {
      ...state, resource_tiebreak: Boolean(rules.resource_remainder_tiebreaker),
      weighted_card_draw: Boolean(rules.weighted_card_draw),
    }, rules});
  }
}
