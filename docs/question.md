# Local Nations questions

`/question question:…` investigates Nations rules and the Tabony implementation.
This is an experimental feature. The command is registered alongside other commands but
does not perform AI requests until explicitly enabled. These changes are local;
deployment and a real-model smoke test are separate steps.

## Railway staging

Keep the `OPENAI_API_KEY` secret. Add `NATIONS_QUESTION_ENABLED=1` and
an `OPENAI_API_KEY`. When enabled, questions are available to all users who pass
the bot's existing Discord membership and ban checks. The legacy
`NATIONS_QUESTION_USER_IDS` setting is ignored; the admin owner ID controls only
administration, not access to questions. The API key alone never enables the feature.

Use the existing single replica and persistent `/data` volume. Cloud startup
prepares `NATIONS_CONFIG_DIR`; the question service stores its data in a `questions`
subdirectory. Local development uses its own configuration directory.

Default model: **`gpt-6.1-sol`**, with no fallback or automatic API retry.
The administration panel offers the models returned by OpenAI's `GET /v1/models`
for this service's question API key. After enabling a new model in the OpenAI
project, refresh the panel's model list. Discovery is cached for one minute and
never invokes a paid response. The list can include models that cannot answer
`/question`. Save the model, then use the connection test to check whether it can
respond. A test question verifies the full investigation.

The selection is saved atomically in `questions/model.json`, independently in
each environment. Changes apply to new investigations; all rounds of an accepted
question keep the model selected at admission. The connection-test cooldown is
shared across models, and a cached result for one model cannot pass another model.
Corrupt selection disables investigations until the owner saves a valid choice;
it never silently falls back to Sol. Model changes require the owner session,
same-origin POST and CSRF token, and are audited without exposing credentials.
Model administration and the connection test also work while questions are
disabled, without starting investigations or changing their quota ledger.

### Comparing models

Select a model, ask a question, select another model and repeat the same question.
Open either conversation and choose **Jämför körningar av samma fråga**. Select
runs A and B from up to twelve recent investigations with that exact question.
The view shows total/API time, API attempts, input/output/cached/reasoning tokens,
estimated USD cost, delivery/status and both complete answers. Quality is judged
by the owner; delivery success is not an accuracy score. It warns when sources,
prompts, reasoning/retrieval settings or requested languages differ or are unknown.
Comparisons only read saved conversations; they never run or charge new questions.

All models receive the same local tools, strict answer format, `low` reasoning,
Standard service tier and existing request/token/context limits. Logs retain the
requested model, provider-reported model, source and prompt fingerprints, actual
service tier and granular usage. New telemetry has room for all six rounds.

Cost is an estimate from published Standard short-context prices verified
2026-10-30: Sol $2/$0.10/$10, Terra $1/$0.05/$5 and Luna $0.10/$0.01/$0.50 per
million input/cached-input/output tokens. Reported 30-minute/12-hour cache writes
are charged at 1.25x/2.5x the input rate; they are not also counted as ordinary
input. Reasoning is already included in output tokens. Missing cache details,
unknown tiers, incomplete call histories or unsupported pricing produce an
unavailable estimate, never zero. Estimates and their pricing date are stored per
request, so later price changes do not rewrite historical costs. Invoice rates,
discounts and unreported attempts can differ. Historical records lacking these
details remain explicitly unknown.

References: [model discovery](https://developers.openai.com/api/reference/resources/models/methods/list),
[Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol),
[Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra),
[Luna](https://developers.openai.com/api/docs/models/gpt-6-luna),
[pricing](https://developers.openai.com/api/docs/pricing),
[cache accounting](https://developers.openai.com/api/docs/guides/prompt-caching).
The question and selected source excerpts are sent to OpenAI. The investigation
has no web search, MCP, shell, code execution or ongoing-match tools. Existing
turn monitoring and image delivery keep their existing network connections.

## Owner connection test

The OpenAI panel has a **Testa OpenAI-anslutning** button. It makes one small
Responses request using the same `OPENAI_API_KEY` and model as `/question`, asks
for `OK`, uses low reasoning effort and caps output (including reasoning) at 512
tokens. There is a small API cost. It never runs automatically on page load,
refresh or deployment. It requires the owner session, HTTPS in cloud mode, exact
Origin and CSRF token, through `POST /api/openai-test`.

Concurrent tests share one request, and results (including failures) are reused
for one minute per process. Each request times out after 20 seconds, with no
automatic retry or alternative model. The result shows time, model, HTTP status,
sanitized provider diagnostics and request ID when available. Credentials and
raw response bodies are not returned. No game data or user question is sent.

The test works independently of question sources, Discord delivery and subscriber
quotas; it does not count as a subscriber question. It also reports whether
`NATIONS_QUESTION_ENABLED` is set. A passing test confirms only the small model
request, not the full `/question` investigation. The separate
`NATIONS_OPENAI_ADMIN_KEY` still serves only the credit estimate.

## Source copies

### Inofficial FAQ amendments

`data/question/inofficial-faq-amendments.json` contains 28 English editorial summaries of
[Logitude's Nations FAQ += 2 post](https://boardgamegeek.com/thread/3605801/article/46844956#46844956),
published November 5, 2025 and read in Chrome on October 17, 2026. Logitude reports answers
from Rustan and Robert, rewritten in his own words as proposed additions to the official FAQ.
The canonical source label is **Inofficial FAQ amendments**. This is separate from published
FAQ++ 1.11 and the Tabony owner's implementation-difference notes.

All entries are available to `/question` through bounded local search/read tools under
`faq-amendments/…`; reading one appends the fixed BGG thread link to the answer.
Relevant named cards, their nations and private-architect providers also show these summaries
in a separately cited section of `/card` and `/nation`, with existing pagination and language
selection retained. All 28 summaries and their general headings have AI translations into
Swedish, German, French, Spanish and simplified Chinese in
`data/question/inofficial-faq-amendments-translations.json`. Printed card and nation names remain
English. Translated sections use one short “Machine translated. Source: …” footer and the
original BGG post link. English sections show just the source link. `/question` continues to
read the English source and explain it in the requested language.
General clarifications without specific card links remain searchable in `/question`.

This is a bundled, manually maintained snapshot: no BGG requests or CAPTCHA interaction happen
at bot runtime. To update it, reread the post, revise the summaries and capture date, check
named card references, update the source-bound translations, and run
`tests/question-amendments.test.mjs` and the full test suite. Translations must match both the
exact English heading and text; changed or missing translations fall back to a labelled
English summary instead of displaying outdated text.

The packaged seed in `data/question/tabony-snapshot.json` preserves the Python
source, LICENSE, copyright notice, commit ID and per-file SHA-256 hashes from the
unmodified local `Logitude/nations` clone at
`11f2554b58b647a6d517c810e473d769c349daff`. This JSON is reference data, never executed.

A separate updater attempts a fetch at startup when due, then checks the schedule
hourly. A persisted attempt timestamp limits it to once per 24 hours, including
after restarts and failed attempts. It resolves a fixed public GitHub `main` to a
commit, then downloads a fixed list of source files from that commit. It sends no
GitHub token. Redirects, arbitrary repositories and question-supplied URLs are not
allowed. Downloads have time and size limits.

Only a complete, validated snapshot is atomically published to
`questions/tabony-snapshot.json`. Failure retains the previous version or bundled
seed. Each question holds one immutable in-memory snapshot throughout. Answers
end with the last successful fetch date and time in Europe/Stockholm and the
12-character commit, e.g. `AI-tolkning · Tabony-kod hämtad: 2026-10-15 22:00
(9c344205b180)`. This is the source-copy refresh time, not the upstream commit date
or the answer generation time. No routine deployed-version disclaimer is appended.

The Tabony owner's [Rules Differences post](https://games.tabony.net/forum/viewtopic.php?p=4#p4)
is also captured locally. The bundled seed and [readable review copy](../data/question/tabony-rules-differences.md)
retain eight separate snippets: two comparing Tabony with official rules and six
comparing Tabony with historical MaBiWeb behavior. These are implementation notes,
not official board-game errata. Context supplied by the bot owner identifies
MaBiWeb as a discontinued earlier implementation by another creator; only mention
it when relevant.

A separate updater downloads only that fixed public post URL, anonymously, with
redirects refused, a 15-second timeout and a 250 KB bound. It extracts post `p4`
by Logitude and validates the two comparison sections before publishing. The
24-hour attempt marker survives restarts; an hourly check refreshes when due.
Failed downloads or parsing retain the last complete copy, with the bundled seed
as fallback. Questions read an immutable local snapshot, never the live forum.
The cache is `questions/tabony-rules-differences.json` with a separate sync marker.
The Discord bot shares one daily updater between `/question`, `/card` and `/nation`;
card/nation replies show the relevant notes immediately alongside expanded FAQ,
including when paid questions are disabled. Card replies show FAQ first and a
separately counted Tabony errata section second. The reviewed translation bundle
`data/question/tabony-rules-differences-translations.json` covers all captured notes
in the five non-English bot languages. Each translation matches exact English
source text: newly changed notes temporarily show labelled English until their
translations are updated. Original English evidence remains unchanged for `/question`.

Notes have `tabony-rules-differences/official-N` or `mabiweb-N` IDs, owner attribution,
capture time and the exact post URL. If the investigator reads a note, the
application appends the fixed URL to its answer, before the final code-capture
stamp. Model-generated external links are still stripped. No forum credentials,
other posts, house-rule links or live games are fetched by this updater.

The corpus includes Python code, original English FAQ++ 1.11 entries, and the
English base-game and Dynasties rulebooks in [page-addressable Markdown](../data/rules/README.md).
Each page has an edition, PDF page number and source checksum. The importer fixes
overlapping text and ligature spacing, uses explicit reading regions and labels
visual annotations separately. Full independent proofreading is pending; tiny
card/board artwork is not a complete card catalogue. The prompt distinguishes
rulebook/FAQ evidence from implementation and flags gaps or unreviewed extraction.
Website code is not included. Generated answers do not modify `/card` summaries.

The [English card effect library](../data/cards/library/README.md) adds all 526
catalogue identities, 99 image-reviewed event effects on 50 event cards, and
implementation-derived descriptions/fields for other cards where available.
Unreviewed printed text and metadata-only records are explicitly labeled.
Use `search_cards` for remembered effects and forgotten names, then read the
candidate source. The initial prompt lists a compact card index rather than all
575 card/effect records, reducing repeated context cost.

Card lookup accepts `card_type=event` (or `all`); event wording also narrows the
lookup to events. Gain/take/give and lose/return synonyms are normalized. Ranking
prefers an action tied to its resource, so taking Workers ranks ahead of gaining
Stone for undeploying them. Scores remain relevance, not proof or completeness.
The investigator is instructed to retry empty card lookups with shorter English
terms and read candidate cards before concluding that their effects are missing.

## Limits and isolation

### Optional local hybrid retrieval experiment

Set `NATIONS_QUESTION_RETRIEVAL=hybrid` to augment the existing literal search with
local semantic retrieval. Omit it (the default) to retain the existing behavior.
This does not change the answer model, access checks, question quotas, evidence-read
requirement, or Discord delivery. No vector database service or embedding API is used.

The Docker image includes a pinned, quantized `Xenova/bge-small-en-v1.5` embedding
model. For local development, run `npm run question:model` once; it downloads the
fixed model revision into ignored `.data/question-models`. `NATIONS_QUESTION_MODEL_DIR`
can point to another prepared model-cache directory (Docker uses `/app/models`).
Only the explicit setup/build command downloads model files. Runtime embedding and
search are offline, including embedding the user's query. The English search-query
requirement still applies. This small general retrieval model is an experimental
CPU baseline, not a model specifically trained on the Nations implementation.

Python is parsed with Lezer, never executed. Functions, methods, nested definitions
and class-level declarations are indexed separately with enclosing signatures and
identifier words. Passages retain original source IDs, lines, commit, and evidence
metadata. Long passages split within the embedding token window. Rulebooks, FAQ,
amendments, implementation notes and card effects are also indexed; their existing
review/authority distinctions remain attached. Generated summaries are not used.
There is no resolved call graph: the investigator still follows definitions and
called functions using the original search/read tools.

A subprocess performs CPU embedding, BM25 keyword ranking and cosine vector
search. Hybrid results combine BM25 and vector rankings using reciprocal rank
fusion, while reserving the first four existing source hits (three for card lookup).
Card-type filters and the existing eight-card/fourteen-source result limits remain.
Scores identify candidates, not proof or complete lists. Original source reads are
still required. For this bounded corpus, vectors are scanned directly in memory;
there is no approximate index or database daemon.

The subprocess starts when a question is accepted and exits after two minutes
without retrieval work. The bot acknowledges the question while the index warms
in parallel with the initial model call. The first search can wait up to five
seconds for the matching index. If the index is still rebuilding or retrieval
fails, literal search stays available. The disposable
`questions/vector-index/vectors.json` cache reuses embeddings by enriched passage
content and pinned model/chunk version. Changed and deleted sources are reflected
in a newly published complete index. Reminder work continues in the notifier.
Removing the environment variable disables hybrid retrieval.

Existing question telemetry records `retrieval` events with phases `hybrid`,
`warming` or `fallback`, plus search timing/result counts when available.
No question text or query vectors are persisted in the vector cache.

Run `npm run question:evaluate` after model setup for an offline comparison of
existing literal search, BM25 alone, vectors alone and the actual hybrid wrapper.
Results and timings are saved under ignored `.data/question-retrieval-evaluation/`.
Use `-- --directory=... --model-directory=...` for alternate cache locations.
The curated smoke cases require the expected source and, for code, a relevant
function or line range. They measure evidence retrieval, not final answer accuracy
or total model-response latency. They make no Discord or paid API calls.
See the [initial measurements and limitations](research/local-question-retrieval-experiment.md).

The normal tests use synthetic vectors and exercise fallback and async-tool handling.
To additionally test real offline embeddings, cache reuse and snapshot invalidation,
set `NATIONS_VECTOR_TEST_MODEL_DIR` to the prepared model directory when running
`tests/question-retrieval.test.mjs`.

Only `search_cards`, `search_sources` and `read_source` are exposed to the model. They resolve
in-memory source IDs; they cannot read arbitrary paths, credentials, subscriptions
or game state. The AI transport calls only the fixed OpenAI Responses endpoint,
rejects redirects and sets `store:false`. External links in generated text are
removed; Discord previews and mentions are suppressed. Accuracy and instruction
compliance still require evaluation even though tool access is restricted.

- One investigation at a time; a 120-second API deadline.
- Discord allows one question per user per minute and five per UTC day. Tabony allows 50 per account per UTC day with no minute cooldown. Both share a limit of 200 per UTC day.
- Six API requests per question, with 1,200 shared per UTC day.
- Quota rejections list every blocking limit: remaining minute cooldown,
  personal daily count, shared daily question count and/or shared API count.
  A new investigation needs room for up to six API requests; if fewer remain,
  the rejection explains that reservation even before 1,200 requests are used.
- 5,000 output tokens/request, including reasoning and administrator translations.
- 90,000 bytes maximum serialized context/request. Both search modes send compact
  candidate previews; under context pressure, older previews are removed while
  retaining candidate IDs, locations and every original `read_source` result.
  An unavoidable overflow is logged as `context_limit` before another paid request.
  The selected search mode and a SHA-256 fingerprint of the full source corpus
  are logged per question, allowing matched-source staging comparisons.
- Eight local tools/API response, 100 lines or 10,000 characters/read, 14 hits/search.
- Card lookup returns at most eight ranked candidates per search.

`questions/usage.json` persists counts and last-use times before spending. Failures
and timeouts count as attempts. It stores no questions, answers or keys. Corrupt
accounting disables questions rather than resetting counters. Missing/corrupt
sources disable questions without stopping reminders. These are application work
limits, not an exact dollar-denominated billing cap. Use one replica and do not
reset the ledger to bypass limits.

## Answers and administrator log

Accepted questions first receive a quick acknowledgement with a tentative local
search hint (rulebook, FAQ, card library and/or Tabony code). This uses local
language templates and keyword routing, with no extra API request; it does not
promise which source will actually settle the question. Access/quota rejections
receive just the rejection. The acknowledgement is retained as its own message
with delivery status, timing and a local English rendering for administrator review.
The receipt includes the original question in a labeled Discord embed, which
remains visible when answer follow-ups arrive. Channels without Embed Links
permission receive the question in the acknowledgement's plain text instead.

The actual answer uses one or two follow-ups: at most three messages including
the acknowledgement. When both perspectives matter, the prompt prefers official
rulebook/FAQ/verified card evidence first, then the Tabony implementation and any
differences. This is guidance, not a required two-part answer.
Each original part is limited to 1,800 UTF-16 code units and the complete Discord
payload (numbering and source footer included) to 2,000. Overlong or malformed
answers fail validation rather than being silently truncated. Channel questions,
receipts and answer follow-ups are public in that channel; questions asked in DM
are answered only in that DM. Discord.js handles REST rate limits; failed or uncertain
deliveries are not retried and a delivered first part is never overwritten.

The existing owner panel exposes a searchable, paginated question log, protected
by its existing Discord owner session on Railway. It stores user ID/name,
server/channel IDs/names or DM, original question, original answer parts, delivery
status, total/acknowledgement/first-answer/investigation times, safe local tool
diagnostics, model, API attempt count and reported token usage. It also stores
bounded provider rejection diagnostics (HTTP status, request ID, error code,
type, parameter and a credential-redacted message). Raw error bodies and headers
are discarded; non-JSON or oversized errors retain only status and request ID.
Token totals cover only responses
that supplied usage, so failed calls may still cost money. No keys, authorization
headers or interaction tokens are logged. Conversation details are fetched
separately and are not included in the frequently polled status response.

`questions/conversations.json` is stored atomically on the data volume, retaining
at most 500 conversations for 30 days. Retention is applied on startup and new
questions; expired records are immediately excluded from reads. Interrupted work
is marked after restart. An unreadable or unwritable log blocks new investigations
without stopping reminders. Keep one replica.

The owner panel can inspect and reset a user's question quota by Discord ID,
including the signed-in owner (prefilled). A conversation detail also links to
that user's quota. The user-reset button clears only the user's five-per-day
count and minute cooldown, preserving both shared counters and other users' quotas.
A separate button resets **both the global 200-question count and the shared
1,200-request API counter** atomically, preserving every user's personal quota
and cooldown. Both actions record the administrator and cleared counters in
the event log, persist across restarts, and leave bans
and conversation history intact. Resets are rejected during an investigation.
Both quota reads and resets require the owner session on Railway; POST resets
also require the existing same-origin and CSRF checks.

Structured model output includes detected question/answer languages and English
translations for text in languages other than Swedish or English. These are
generated in the same completion (extra output tokens, no separate API request),
shown separately with a machine-translation label, and never sent to Discord.
Originals are always retained. Missing translations are explicitly incomplete;
rejected questions or failed investigations can have no translation available.
Translation accuracy and language detection still need live evaluation.

## Validation

Run `npm test`. Tests use simulated HTTP: daily updates, upstream failures,
atomic publication, quota persistence, local-only tools, model/endpoint pinning,
context bounds and Discord handling. No paid API request is made by these tests.

### Later staging test

Local automated checks currently pass (171 tests). The feature has not been
deployed or tested against the real model. The next steps are:

1. Deploy this feature to staging with questions enabled and a persistent data
   volume. Keep the key in Railway variables.
2. Ask the question below. Check that the acknowledgement arrives before the
   investigation finishes, names a tentative search path, and is followed by at
   most two answer messages. Each message must fit 2,000 characters.
3. Open the owner panel's question log. Check identity, channel/DM, exact messages,
   acknowledgement time, first-answer time, final duration and delivery status.
4. Try a French or German question. Check the original conversation and its
   separately labeled English translation, including the acknowledgement.
5. Try a remembered card effect, a FAQ-only question and insufficient evidence.
   Check the distinction between verified card text, official rules and code.
6. Request an ongoing-match lookup: the investigation must explain that its
   local sources cannot inspect live games. Check cooldown and quota rejections
   without spending extra model requests.
7. Check reported tokens and actual project usage before widening access. Verify
   that a restart retains logs, usage counters and the last good source snapshot.

First live staging question:

`/question question:Can another player buy Poland's advisor on Porcelain Tower for 3 gold with Polish-Lithuanian Commonwealth?`

Check citations, tracing of `wonderful_advisors` and Porcelain Tower placement,
separation of FAQ and implementation, and API project usage. Also test insufficient
evidence, a FAQ-only question and a request to inspect an ongoing match. Local
tests verify orchestration, not Sol's answer quality. Never put keys in Discord
or repository files.

## Railway tools

The Railway Docker image runs Node.js and includes these sources. The model does
not inherit Codex's workstation tools. OpenAI function calling lets it request our
application functions; the bot executes them locally and returns bounded results.

For this corpus, text search and card ranking run directly in Node over a local
in-memory index. No executable, vector service, Python or OCR is needed at
question time. `ripgrep` could be installed in the Dockerfile later, but merely
installing it would not expose a tool to the model. Any wrapper would still need
to restrict source roots, arguments, output and duration. The current tools cannot
invoke a shell or read live games, arbitrary URLs, secrets or subscription files.

References: [Railway Dockerfiles](https://docs.railway.com/builds/dockerfiles),
[GPT-6.1 Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol),
[function calling](https://developers.openai.com/api/docs/guides/function-calling).
