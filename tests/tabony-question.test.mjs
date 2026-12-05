import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createQuestionService } from '../question-service.mjs';
import { startTabonyQuestionServer } from '../tabony-question-server.mjs';
import { readTabonyPlayerLanguage } from '../subscriptions.mjs';
import { chatLimitMaximums } from '../live-player/chat-limits.mjs';
import { createTabonyChatLimitsClient, createTabonyLanguageClient } from '../live-player/chat-questions.mjs';

test('the private language lookup uses the linked Discord preference without enabling questions', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'tabony-language-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const path = join(directory, 'friends.json');
  const kayser = '229311536827465728', other = '821001820309815368', shared = '163902453985577536';
  writeFileSync(path, JSON.stringify({
    subscriptions: { Kayser: kayser, Shared: [other, shared] },
    reminderPreferences: { [other]: { enabled: true, name: 'AnotherPlayer' } },
    userLocales: { [kayser]: 'en-US', [other]: 'fr' },
    languagePreferences: { [kayser]: 'sv-SE' },
  }));
  const token = 'a'.repeat(64);
  const server = await startTabonyQuestionServer({ getChatLimits: () => chatLimitMaximums, getPlayerLanguage: name => readTabonyPlayerLanguage(path, name),
    token, port: 0, host: '127.0.0.1' });
  t.after(() => new Promise(resolve => server.close(resolve)));
  const local = `http://127.0.0.1:${server.address().port}`;
  const language = createTabonyLanguageClient({
    NATIONS_TABONY_QUESTION_URL: 'http://notifier.railway.internal:8082',
    NATIONS_PLAYER_CONTROL_TOKEN: token,
  }, (url, options) => fetch(new URL(url.pathname + url.search, local), options));
  const readLimits = createTabonyChatLimitsClient({
    NATIONS_TABONY_QUESTION_URL: 'http://notifier.railway.internal:8082',
    NATIONS_PLAYER_CONTROL_TOKEN: token,
  }, (url, options) => fetch(new URL(url.pathname, local), options));
  assert.deepEqual(await readLimits(), chatLimitMaximums);
  assert.equal((await fetch(local + '/chat-limits')).status, 401);
  const signal = new AbortController().signal;
  assert.equal(await language('Kayser', signal), 'sv-SE');
  assert.equal(await language('AnotherPlayer', signal), 'fr');
  assert.equal(await language('Shared', signal), null);
  assert.equal(await language('kayser', signal), null);
  assert.equal((await fetch(local + '/player-language?player=Kayser')).status, 401);
  assert.equal((await fetch(local + '/question', { method: 'POST', headers: { authorization: `Bearer ${token}` } })).status, 404);
});

test('the private Tabony route uses the shared investigation and never needs a Discord user ID', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'tabony-question-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const token = 'a'.repeat(64);
  const question = 'Who has the most Military?';
  const matchContext = { asker: 'Kayser', bot: 'NationsBot20', decision: 5, players: {
    Kayser: { resources: { '[Military]': 8 } },
    NationsBot20: { resources: { '[Military]': 4 } },
  } };
  const line = 'You have the most Military with 8.';
  let calls = 0;
  const service = createQuestionService({ directory,
    env: { NATIONS_QUESTION_ENABLED: '1', NATIONS_TABONY_QUESTION_ENABLED: '1', OPENAI_API_KEY: 'test-only' },
    fetcher: async (url, options) => {
      if (url !== 'https://api.openai.com/v1/responses') return new Response('', { status: 503 });
      calls++;
      const body = JSON.parse(options.body);
      assert.deepEqual(JSON.parse(body.input[0].content), {
        question: calls === 1 ? question : 'What move should I take?', publicMatchSnapshot: matchContext,
      });
      assert.match(body.instructions, /one plain-text sentence/);
      return Response.json({ status: 'completed', output: [{ type: 'message', content: [{ type: 'output_text',
        text: JSON.stringify({ question_language: 'en', answer_language: 'en', english_question: null,
          parts: [{ text: line, english_text: null }] }),
      }] }] });
    },
  });
  t.after(() => service.close());
  const server = await startTabonyQuestionServer({ ask: service.askTabony, token, port: 0, host: '127.0.0.1' });
  t.after(() => new Promise(resolve => server.close(resolve)));
  const url = `http://127.0.0.1:${server.address().port}/question`;
  const ask = (asker, bearer = token, text = question) => fetch(url, { method: 'POST',
    headers: { authorization: `Bearer ${bearer}`, 'content-type': 'application/json' },
    body: JSON.stringify({ asker, question: text, matchContext: { ...matchContext, asker } }),
  });
  assert.equal((await ask('Kayser', 'wrong')).status, 401);
  assert.equal((await ask('Spectator')).status, 400);
  assert.equal(calls, 0);
  assert.deepEqual(await (await ask('Kayser')).json(), { reply: line });
  assert.equal(service.globalQuota().total, 1);
  for (let count = 2; count <= 50; count++) {
    assert.deepEqual(await (await ask('Kayser', token, 'What move should I take?')).json(), { reply: line });
  }
  assert.deepEqual(await (await ask('Kayser')).json(), { reply: 'I can’t chat more today.' });
  assert.equal(calls, 50);
  assert.equal(service.globalQuota().total, 50);
});
