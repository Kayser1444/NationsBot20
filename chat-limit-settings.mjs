import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { saveQuestionJson } from './question-sources.mjs';
import { chatLimitMaximums, validateChatLimits } from './live-player/chat-limits.mjs';

export function createChatLimitSettings({ directory, report = () => {} }) {
  const root = join(directory, 'questions');
  const path = join(root, 'chat-limits.json');
  let saved = { revision: 0, limits: chatLimitMaximums };
  let warning;

  try {
    const record = JSON.parse(readFileSync(path, 'utf8'));
    if (!Number.isSafeInteger(record.revision) || record.revision < 1) throw new Error();
    saved = { revision: record.revision, limits: validateChatLimits(record.limits) };
  } catch (error) {
    if (error.code !== 'ENOENT') {
      warning = 'Saved chat limits could not be read. Daily question budgets are paused until you save valid limits.';
      report(warning, 'error');
      saved = { revision: 0, limits: { ...chatLimitMaximums, sharedDailyQuestions: 0, sharedDailyApiRequests: 0 } };
    }
  }

  const current = () => ({ ...saved.limits });
  const read = () => ({ revision: saved.revision, limits: current(), warning });
  return {
    current,
    read,
    save(input, actorId) {
      if (input?.revision !== saved.revision) {
        throw Object.assign(new Error('Chat limits changed since you loaded them. Reload and try again.'), { status: 409 });
      }
      const next = { revision: saved.revision + 1, limits: validateChatLimits(input.limits) };
      try {
        mkdirSync(root, { recursive: true });
        saveQuestionJson(path, next);
      } catch {
        throw Object.assign(new Error('Chat limits could not be saved.'), { status: 503 });
      }
      saved = next;
      warning = undefined;
      report(`Tabony chat limits updated by ${actorId ?? 'local administrator'}.`);
      return read();
    },
  };
}
