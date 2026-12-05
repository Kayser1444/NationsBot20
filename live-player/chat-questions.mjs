import { chatLimitMaximums, validateChatLimits } from './chat-limits.mjs';
import cards from './card-index.json' with { type: 'json' };

export function chatQuestion(chat, players, bot, continuing = false) {
  if (typeof chat?.player !== 'string' || chat.player === bot ||
      typeof chat.message !== 'string' || chat.message.length > 510) return null;
  const message = chat.message.trim();
  const addressed = message.match(/^(@?)([a-z0-9_]+)[,:]?\s+(.+)$/is);
  const toBot = addressed?.[2].toLowerCase() === bot.toLowerCase();
  if (!players.includes(chat.player)) return toBot ? { spectator: true } : null;
  if (!toBot && (message.startsWith('@') || !continuing && (players.length > 2 || !/[?？]\s*$/.test(message)))) return null;
  const question = toBot ? addressed[3].trim() : message;
  return question.length >= 5 ? { question } : null;
}

export function participantOnlyMessage(language, message) {
  const replies = {
    sv: 'Jag kan bara chatta med deltagare i partiet.',
    en: 'I can only chat with players in this match.',
    de: 'Ich kann nur mit den Teilnehmenden dieser Partie chatten.',
    fr: 'Je ne peux discuter qu’avec les participants à cette partie.',
    es: 'Solo puedo chatear con quienes participan en esta partida.',
    zh: '我只能与本局的玩家聊天。',
  };
  const inferred = /[åäö]|\b(?:jag|vad|varför|hur|vilken|kan du|hej)\b/i.test(message) ? 'sv' : 'en';
  return replies[language?.split('-')[0]] ?? replies[inferred];
}

export function publicMatchContext({ state, log }, players, bot, asker, chatHistory = []) {
  const nameOf = id => typeof id === 'string' ? cards[id]?.name ?? id : null;
  const board = slots => Object.fromEntries(Object.entries(slots ?? {}).map(([slot, id]) => [slot, nameOf(id)]));
  return {
    bot, asker, decision: state.move_number, round: state.round, phase: state.phase,
    nextPlayer: state.next_move_player, turnOrder: state.player_order,
    event: nameOf(state.event), war: nameOf(state.war), warStrength: state.war_value,
    architects: state.architects, turmoil: state.turmoil, market: board(state.progress_board),
    players: Object.fromEntries(players.map(name => {
      const player = state.players?.[name] ?? {};
      return [name, {
        nation: player.nation, score: player.score, resources: player.resources, production: player.production,
        passed: player.passed, workers: player.workers, board: board(player.slots),
        cardCounts: Object.fromEntries(Object.entries(player.cards ?? {}).map(([id, card]) =>
          [nameOf(id), { deployed: card?.deployed, architects: card?.architects, markers: card?.markers }])),
      }];
    })),
    recentGameLog: typeof log === 'string' ? log.slice(-1600) : '',
    chatHistory,
  };
}

function tabonyServiceUrl(env) {
  if (!env.NATIONS_TABONY_QUESTION_URL) return undefined;
  const url = new URL(env.NATIONS_TABONY_QUESTION_URL);
  if (url.protocol !== 'http:' || !url.hostname.endsWith('.railway.internal') || url.username || url.password ||
      url.pathname !== '/' || url.search || url.hash || !/^[a-f0-9]{64}$/.test(env.NATIONS_PLAYER_CONTROL_TOKEN ?? '')) {
    throw new Error('Invalid private Tabony question configuration.');
  }
  return url;
}

export function createTabonyLanguageClient(env = process.env, fetcher = fetch) {
  const url = tabonyServiceUrl(env);
  if (!url) return undefined;
  return async (player, signal) => {
    const endpoint = new URL('/player-language', url);
    endpoint.searchParams.set('player', player);
    try {
      const response = await fetcher(endpoint, {
        redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(2500)]),
        headers: { authorization: `Bearer ${env.NATIONS_PLAYER_CONTROL_TOKEN}` },
      });
      return response.ok ? (await response.json()).language : null;
    } catch { return null; }
  };
}

export function createTabonyChatLimitsClient(env = process.env, fetcher = fetch) {
  const url = tabonyServiceUrl(env);
  if (!url) return undefined;
  return async () => {
    try {
      const response = await fetcher(new URL('/chat-limits', url), {
        redirect: 'error', signal: AbortSignal.timeout(2500),
        headers: { authorization: `Bearer ${env.NATIONS_PLAYER_CONTROL_TOKEN}` },
      });
      return response.ok ? validateChatLimits(await response.json()) : null;
    } catch { return null; }
  };
}

export function createTabonyQuestionClient(env = process.env, fetcher = fetch) {
  const url = tabonyServiceUrl(env);
  if (!url) return undefined;
  return async ({ asker, question, matchContext, signal }) => {
    const body = { asker, question, matchContext };
    let payload = JSON.stringify(body);
    if (Buffer.byteLength(payload) > 32768 && matchContext.chatHistory?.length) {
      body.matchContext = { ...matchContext, chatHistory: [], chatHistoryTruncated: true };
      let bytes = Buffer.byteLength(JSON.stringify(body));
      for (let index = matchContext.chatHistory.length - 1; index >= 0; index--) {
        const row = matchContext.chatHistory[index];
        bytes += Buffer.byteLength(JSON.stringify(row)) + (body.matchContext.chatHistory.length ? 1 : 0);
        if (bytes > 32768) break;
        body.matchContext.chatHistory.push(row);
      }
      body.matchContext.chatHistory.reverse();
      payload = JSON.stringify(body);
    }
    const response = await fetcher(new URL('/question', url), {
      method: 'POST', redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(125_000)]),
      headers: { authorization: `Bearer ${env.NATIONS_PLAYER_CONTROL_TOKEN}`, 'content-type': 'application/json' },
      body: payload,
    });
    if (!response.ok) throw new Error('Tabony question service unavailable.');
    return (await response.json()).reply;
  };
}

export function chatLine(text, maxChatLineCharacters = chatLimitMaximums.maxChatLineCharacters) {
  if (typeof text !== 'string') return '';
  const line = text.replace(/[\s\p{Cc}]+/gu, ' ').trim();
  const chars = Array.from(line);
  return chars.length > maxChatLineCharacters ? chars.slice(0, maxChatLineCharacters - 1).join('').trimEnd() + '…' : line;
}
