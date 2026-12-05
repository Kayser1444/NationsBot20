import { setTimeout as sleep } from 'node:timers/promises';
import { createHash } from 'node:crypto';
import { readFile, writeFile, rename, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import WebSocket from 'ws';
import metadata from './package.json' with { type: 'json' };
import { origin, login, readPosition, safeOption, StopPlayer } from './tabony.mjs';
import { chooseMove } from './policy.mjs';
import { validateModel } from './scorer.mjs';
import { chatLimitMaximums } from './chat-limits.mjs';
import { chatLine, chatQuestion, createTabonyQuestionClient, createTabonyChatLimitsClient, createTabonyLanguageClient, participantOnlyMessage, publicMatchContext } from './chat-questions.mjs';
import { closePublicRoundSearch, PublicRoundSession, runPublicRound } from './public-round.mjs';

function configuration(env, managed) {
  const config = {
    matchId: env.TABONY_MATCH_ID,
    username: env.TABONY_USERNAME,
    opponent: env.TABONY_OPPONENT,
    password: env.TABONY_PASSWORD,
    dataDir: env.NATIONS_PLAYER_DATA_DIR ?? '/data',
    play: env.TABONY_PLAY === '1' && Boolean(env.TABONY_PASSWORD),
    encryptionKey: managed ? env.NATIONS_PLAYER_CREDENTIAL_ENCRYPTION_KEY : undefined,
  };
  if (managed && config.encryptionKey) return config;
  if (!/^\d{1,10}$/.test(config.matchId ?? '') ||
      ![config.username, config.opponent].every(name => /^[a-zA-Z0-9_]{1,20}$/.test(name ?? '')) ||
      config.opponent === config.username) {
    throw new StopPlayer('Set TABONY_MATCH_ID, TABONY_USERNAME, and TABONY_OPPONENT for one two-player test match.');
  }
  return config;
}

export async function journal(config) {
  const namespace = config.storageId ? `${config.storageId}-` : '';
  const path = join(config.dataDir, `match-${namespace}${config.matchId}.json`);
  let pending = null;
  if (!config.play) return { pending, async save() {} };
  try {
    if (!(await stat(config.dataDir)).isDirectory()) throw new Error();
    try {
      pending = JSON.parse(await readFile(path, 'utf8')).pending;
      if (pending !== null && (!Number.isSafeInteger(pending) || pending < 0)) throw new Error();
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  } catch {
    throw new StopPlayer('The player cannot read its persistent move journal.');
  }
  return {
    pending,
    async save(next) {
      await writeFile(`${path}.tmp`, JSON.stringify({ pending: next }), { mode: 0o600 });
      await rename(`${path}.tmp`, path);
      this.pending = next;
    },
  };
}

export function subscribe(config, session, moves, Socket = WebSocket) {
  return new Promise((resolve, reject) => {
    const url = `wss://games.tabony.net/ws/nations/${config.matchId}/`;
    const socket = new Socket(url, {
      origin,
      headers: session ? { Cookie: session } : {},
      handshakeTimeout: 12_000,
      maxPayload: 4 * 1024 * 1024,
    });
    let chain = Promise.resolve();
    let policyContext = {}, lastPolicy;
    let newest;
    const publicRound = new PublicRoundSession();
    const currentModel = () => config.getModel?.() ?? config.model;
    const policyId = (state, model) => model?.playerPolicies?.[Object.keys(state.players ?? {}).length === 2 ? '2' : '4'] ?? model?.name;
    function planMove(state, model) {
      const id = policyId(state, model);
      if (id !== lastPolicy) { policyContext = {}; lastPolicy = id; }
      const move = chooseMove(state, config.username, config.opponent, model, policyContext);
      if (!safeOption(state, move)) throw new StopPlayer('No safe legal option was selected.');
      return move;
    }
    async function selectMove(state, model) {
      const direct = planMove(state, model);
      if (!model?.publicRound || Object.keys(state.players).length !== 2 || !config.roundRules) return direct;
      try {
        if (process.env.NATIONS_CURATED_PUBLIC_ROUND !== '0') {
          const searched = await publicRound.chooseCuratedMove(config.matchId, state, config.roundRules);
          if (safeOption(state, searched)) return searched;
          const prompt = state.next_move_choice;
          if (state.next_move_options.some(move => move === 'Confirm' || move === 'Confirm and complete the turn now')) return direct;
          if (['Draft which nation?', 'Take what for growth?', 'Which action?', 'Which benefit?', 'Play which dynasty?',
            'Place wonder where?', 'Place natural wonder where?'].includes(prompt)
              || /^Which action\? \(\d+ remaining\)$/.test(prompt)) {
            const fallback = await runPublicRound({ state, curated: true, direct_only: true });
            if (fallback.trusted && safeOption(state, fallback.move)) return fallback.move;
          }
          return direct;
        }
        const result = await publicRound.decide(config.matchId, state, config.roundRules);
        if (result.compared && result.trusted && safeOption(state, result.move)) return result.move;
      } catch (error) {
        console.log(`Match ${config.matchId}: public round search fell back to direct play (${error.message}).`);
      }
      return direct;
    }
    let lastValid = Date.now();
    let hasPosition = false;
    let lastLog;
    let finished = false;
    let fatal;
    const chatLife = new AbortController();
    const enabled = () => config.play && (!config.canPlay || config.canPlay());
    let answering = false;
    const pendingChat = [];
    const chatLimits = config.getChatLimits ?? (() => chatLimitMaximums);
    const conversation = new Map();
    const chatHistory = new Map();

    function rememberChat(chat) {
      if (typeof chat?.player !== 'string' || typeof chat.message !== 'string' || typeof chat.timestamp !== 'string') return true;
      const { player, message, timestamp } = chat;
      const key = JSON.stringify([timestamp, player, message]);
      if (chatHistory.has(key)) return false;
      chatHistory.set(key, { player, message, timestamp });
      return true;
    }

    function sendChat(reply) {
      const line = chatLine(reply, chatLimits().maxChatLineCharacters);
      if (line && !chatLife.signal.aborted && !newest.state.game_over && enabled() && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ chat: line }));
        return true;
      }
      return false;
    }

    function answerChat(chat) {
      if (!config.askQuestion || !session || !newest || newest.state.game_over ||
          !enabled() || chatLife.signal.aborted) return;
      const { players } = newest;
      const continuing = Date.now() - (conversation.get(chat?.player) ?? 0) < chatLimits().followUpMinutes * 60_000;
      const message = chatQuestion(chat, players, config.username, continuing);
      if (message?.spectator) {
        void Promise.resolve().then(() => config.getPlayerLanguage?.(chat.player, chatLife.signal))
          .catch(() => null).then(language => sendChat(participantOnlyMessage(language, chat.message)));
        return;
      }
      if (!message) return;
      if (answering) {
        pendingChat.push(chat);
        pendingChat.splice(0, Math.max(0, pendingChat.length - chatLimits().maxPendingChat));
        return;
      }
      answering = true;
      const asker = chat.player;
      const snapshot = newest;
      conversation.set(asker, Date.now());
      void Promise.resolve().then(() => config.askQuestion({
        asker, question: message.question, signal: chatLife.signal,
        matchContext: publicMatchContext(snapshot, players, config.username, asker,
          [...chatHistory.values()].sort((a, b) => a.timestamp.localeCompare(b.timestamp))),
      })).then(reply => {
        if (sendChat(reply)) conversation.set(asker, Date.now());
      }).catch(() => {
        if (!chatLife.signal.aborted) console.warn(`Match ${config.matchId}: Tabony chat question could not be answered.`);
      }).finally(() => {
        answering = false;
        pendingChat.splice(0, Math.max(0, pendingChat.length - chatLimits().maxPendingChat));
        while (!answering && pendingChat.length && !chatLife.signal.aborted) {
          answerChat(pendingChat.shift());
        }
      });
    }

    const timer = setInterval(() => {
      if (Date.now() - lastValid > 80_000) socket.terminate();
      else if (socket.readyState === WebSocket.OPEN) {
        // After the first snapshot, a null request only returns turn counts.
        // The site's "Live" replay command returns a full current position.
        socket.send(hasPosition ? JSON.stringify({ replay: { end: 0 } }) : 'null');
      }
    }, 30_000);
    socket.on('open', () => socket.send('null'));
    socket.on('error', () => socket.terminate());
    socket.on('close', () => {
      chatLife.abort();
      clearInterval(timer);
      config.signal?.removeEventListener('abort', abort);
      chain.finally(() => fatal ? reject(fatal) : resolve(finished));
    });
    const abort = () => socket.terminate();
    config.signal?.addEventListener('abort', abort, { once: true });
    if (config.signal?.aborted) abort();
    socket.on('message', data => {
      if (fatal || socket.readyState !== WebSocket.OPEN) return;
      let message;
      try { message = JSON.parse(data); } catch { return; }
      if (Array.isArray(message?.chat_log)) message.chat_log.forEach(rememberChat);
      let position;
      try { position = readPosition(message, config); }
      catch (error) {
        fatal = error;
        socket.terminate();
        return;
      }
      if (!position) {
        if (message?.chat && rememberChat(message.chat)) answerChat(message.chat);
        return;
      }
      newest = message;
      if (position.game_over) chatLife.abort();
      const stillCurrent = () => newest.state.move_number === position.move_number &&
        newest.state.next_move_player === position.next_move_player &&
        !newest.state.invalid_move && newest.log === message.log;
      chain = chain.then(async () => {
        if (fatal || socket.readyState !== WebSocket.OPEN) return;
        const state = { ...position, growth_allowances: message.growth_resources,
          weighted_card_draw: config.weightedCardDraw ?? position.weighted_card_draw };
        if (config.roundRules && typeof message.log === 'string') publicRound.observe({state, log: message.log});
        hasPosition = true;
        lastValid = Date.now();
        const number = state.move_number;
        if (moves.pending !== null && number > moves.pending) {
          console.log(`Match ${config.matchId}: Tabony advanced past bot decision ${moves.pending} to ${number}.`);
          await moves.save(null);
        }
        if (state.game_over) {
          console.log(`Match ${config.matchId}: game over.`);
          finished = true;
          socket.close();
          return;
        }
        const status = `${number}:${state.next_move_player}`;
        if (status !== lastLog) {
          const turn = config.accountId ? (state.next_move_player === config.username ? 'this account' : 'another seat') : state.next_move_player;
          console.log(`Match ${config.matchId}: decision ${number}, waiting for ${turn}.`);
          lastLog = status;
        }
        config.onState?.(state, moves.pending);
        if (!enabled() || state.next_move_player !== config.username) return;
        if (moves.pending !== null) {
          if (state.invalid_move) throw new StopPlayer('Tabony reported an invalid move. Inspect the match before resuming.');
          return;
        }
        if (state.invalid_move) return;
        const delay = config.delay?.() ?? 0;
        if (delay) await sleep(delay, undefined, { signal: config.signal });
        if (!enabled() || !stillCurrent() || socket.readyState !== WebSocket.OPEN) return;
        const model = currentModel();
        let move = await selectMove(state, model);
        if (!stillCurrent() || socket.readyState !== WebSocket.OPEN) return;
        // Save first. A reconnect at the same position cannot send a duplicate.
        await moves.save(number);
        if (!enabled() || !stillCurrent() || socket.readyState !== WebSocket.OPEN) { await moves.save(null); return; }
        const latest = currentModel();
        if (policyId(state, latest) !== policyId(state, model) ||
            Boolean(latest?.publicRound) !== Boolean(model?.publicRound)) {
          publicRound.clearPlan();
          try { move = planMove(state, latest); }
          catch (error) { await moves.save(null); throw error; }
        }
        socket.send(JSON.stringify({ move }));
        publicRound.recordAction(state, move);
        config.onMove?.(number, move);
        console.log(`Match ${config.matchId}: submitted bot decision ${number}: ${JSON.stringify(move)}.`);
      }).catch(error => {
        fatal = error;
        socket.terminate();
      });
    });
  });
}

async function run() {
  const managed = Boolean(process.env.NATIONS_PLAYER_CONTROL_TOKEN);
  const config = configuration(process.env, managed);
  try {
    config.askQuestion = createTabonyQuestionClient();
    config.getPlayerLanguage = createTabonyLanguageClient();
    const fetchLimits = createTabonyChatLimitsClient();
    if (fetchLimits) {
      let limits = chatLimitMaximums;
      config.getChatLimits = () => limits;
      const refreshLimits = async () => { limits = await fetchLimits() ?? limits; };
      await refreshLimits();
      setInterval(refreshLimits, 5000).unref();
    }
  } catch { console.warn('Invalid private Tabony chat service configuration.'); }
  if (managed) {
    const { startPlayerService } = await import('./service.mjs');
    await startPlayerService({ config, subscribe, journal, login });
    return;
  }
  if (process.env.NATIONS_PLAYER_WEIGHTS) {
    const contents = await readFile(process.env.NATIONS_PLAYER_WEIGHTS, 'utf8');
    config.model = validateModel(JSON.parse(contents));
    console.log(`Nations scoring model: ${config.model.name}; SHA256 ${createHash('sha256').update(contents).digest('hex')}; profiles ${Object.keys(config.model.profiles ?? {}).join(', ')}.`);
  }
  const moves = await journal(config);
  if (moves.pending !== null) console.log(`Waiting to verify prior Tabony decision ${moves.pending} before making another move.`);
  const session = config.play ? await login(config) : null;
  console.log(`Nations headless player v${metadata.version} for match ${config.matchId}: ${config.play ? 'authenticated player' : 'observer'}.`);
  try {
    for (;;) {
      const finished = await subscribe(config, session, moves);
      if (finished) return;
      console.log('Tabony WebSocket disconnected. Reconnecting in 10 seconds.');
      await sleep(10_000);
    }
  } finally {
    closePublicRoundSearch();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  run().catch(error => {
    console.error(error instanceof StopPlayer ? error.message : 'The Nations player stopped after a connection or storage error.');
    process.exitCode = 1;
  });
}
