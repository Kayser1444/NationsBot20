import { spawn } from 'node:child_process';

const maxReplyBytes = 512 * 1024;
const maxPending = 8;

export function createRoundSearchRunner({ python, script, idleMs, spawnProcess = spawn, setTimer = setTimeout,
                                         clearTimer = clearTimeout, report = () => {} }) {
  const queue = [];
  let processState, active, idleTimer, closed = false;

  function finish(item, error, reply) {
    clearTimer(item.timer);
    if (error) item.reject(error);
    else item.resolve(reply);
  }

  function retire(state, error, idle = false) {
    if (!state || state !== processState || state.retiring) return;
    clearTimer(idleTimer);
    state.retiring = true;
    state.idle = idle;
    if (active) {
      finish(active, error ?? new Error('Round search worker stopped'));
      active = undefined;
    }
    if (error) state.child.kill();
    else {
      state.child.stdin.end();
      state.stopTimer = setTimer(() => state.child.kill(), 1000);
    }
  }

  function start() {
    const child = spawnProcess(python, ['-B', script], {
      env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1' },
      stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true,
    });
    const state = { child, output: '', retiring: false };
    processState = state;
    report('Round search worker started.');
    const fail = error => retire(state, error);
    child.on('error', fail);
    child.stdin.on('error', fail);
    child.stdout.on('error', fail);
    child.on('close', () => {
      if (state !== processState) return;
      clearTimer(idleTimer);
      clearTimer(state.stopTimer);
      if (active) finish(active, new Error('Round search process stopped'));
      active = undefined;
      processState = undefined;
      if (state.idle) report('Round search worker released after inactivity.');
      pump();
    });
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      if (state !== processState || state.retiring) return;
      if (!active) return fail(new Error('Unexpected round search reply'));
      state.output += chunk;
      if (Buffer.byteLength(state.output) > maxReplyBytes) return fail(new Error('Round search reply too large'));
      const newline = state.output.indexOf('\n');
      if (newline === -1) return;
      if (newline !== state.output.length - 1) return fail(new Error('Unexpected extra round search output'));
      let reply;
      try { reply = JSON.parse(state.output); }
      catch { return fail(new Error('Invalid round search reply')); }
      state.output = '';
      finish(active, null, reply);
      active = undefined;
      pump();
    });
    return state;
  }

  function pump() {
    clearTimer(idleTimer);
    if (active || processState?.retiring || closed) return;
    if (!queue.length) {
      const idle = processState;
      if (idle) idleTimer = setTimer(() => retire(idle, null, true), idleMs);
      return;
    }
    active = queue.shift();
    try { (processState ?? start()).child.stdin.write(active.line); }
    catch (error) {
      if (processState) retire(processState, error);
      else {
        finish(active, error);
        active = undefined;
        pump();
      }
    }
  }

  return {
    run(request, timeoutMs) {
      if (closed) return Promise.reject(new Error('Round search worker closed'));
      if (queue.length >= maxPending) return Promise.reject(new Error('Round search is busy'));
      return new Promise((resolve, reject) => {
        const item = { resolve, reject, line: JSON.stringify(request) + '\n' };
        item.timer = setTimer(() => {
          const error = new Error('Round search timed out');
          if (item === active) retire(processState, error);
          else {
            const index = queue.indexOf(item);
            if (index >= 0) {
              queue.splice(index, 1);
              finish(item, error);
              pump();
            }
          }
        }, timeoutMs);
        queue.push(item);
        pump();
      });
    },
    close() {
      closed = true;
      const error = new Error('Round search worker closed');
      for (const item of queue.splice(0)) finish(item, error);
      if (processState) retire(processState, active ? error : null);
    },
  };
}
