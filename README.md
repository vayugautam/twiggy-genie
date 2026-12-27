# Twiggy Genie

[Try the simulator](https://twiggy-genie-02ql.onrender.com/) · [API explorer](https://twiggy-genie-02ql.onrender.com/docs) · [Architecture](ARCHITECTURE.md) · [Evaluation report](evals/results.json)

## Try the demo

1. Choose **Explore as a guest** for a 30-minute simulator session. Set your city, diet, allergens and budget from the city button.
2. Try “Kuch meetha dikhao” or “Spicy under ₹300”. Watch the tool calls, add a dish and ask “make it two”. Use **Dictate** and **Listen** in a browser with speech support. Dictation requires microphone access and may need a network connection.
3. For a group demo, set a ₹1,000 budget, add a dish, open **Start a group order** and create a link. Open it in another browser to add a dish. The host’s bag refreshes every six seconds. Only the host can review and confirm the final total.
4. Watch the order progress in chat. After delivery, ask “my usual” or open **My usual**. Sign in to retain order history across sessions. Orders and payments are simulated.

## Database

The production database is Neon PostgreSQL. Configure `DATABASE_URL` with Neon's pooled PostgreSQL connection string and `sslmode=require`. SQLAlchemy connects through psycopg and checks connections before use. Keep the URL only in the local `.env` or the Render service environment. The checked-in `.env.example` uses placeholders.

The original FastAPI implementation remains the backend. The companion `twiggy-&-genie` app is a React and TypeScript frontend backed by an Express server. Its discovery, MCP setup and guardrail ideas are reference material. Do not deploy its Express server in place of FastAPI or copy its private state store into production.

### Inside Genie

- **For you** ranks dishes and cuisines from up to 30 delivered orders, then favours breakfast, lunch, snacks, dinner or late-night dishes based on India time. Picks respect the current city, open restaurants, diet, allergens, bag constraints and remaining budget.
- **Group orders** use a revocable 15-minute link. Guests see the shared bag and eligible menu. The host’s restrictions apply to every addition. Guests should check their own dietary needs before adding. A change invalidates the previous checkout preview.
- Expand the **tool calls** in chat to see each MCP operation, its outcome and elapsed time. With `Accept: text/event-stream`, `POST /api/chat` sends paired `tool_start` and `tool_complete` events before the verified answer. The JSON interface still returns the final trace.
- **Live tracking** resumes in chat after a refresh. The authenticated order stream updates each card until delivery or cancellation. On mobile, the bottom button opens the bag.

## Connect an MCP client

Use Streamable HTTP at `https://twiggy-genie-02ql.onrender.com/mcp` with an Authorization bearer header. Get a temporary token in PowerShell.

~~~powershell
$base = 'https://twiggy-genie-02ql.onrender.com'
$session = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType 'application/json' -Body '{"city":"Bengaluru","diet":"veg","allergens":["peanut"]}'
$headers = @{Authorization = "Bearer $($session.token)"}
Invoke-RestMethod -Headers $headers -Uri "$base/api/cart"
~~~

Supply the value of `$headers.Authorization` privately in your client. Discover tools, call get_menu for R001, add_to_cart with D0001 and preview_order. Obtain explicit approval before calling place_order with the returned confirmation_id. If extra_confirmation_required is true, obtain a second approval and use the new ID. External clients are responsible for collecting consent. Genie tracks its own confirmation state.

Tools: search_restaurants, get_menu, add_to_cart, update_cart_item, replace_cart_item, remove_from_cart, clear_cart, view_cart, preview_order, place_order, list_orders, track_order, cancel_order.

## Local development

Use Python 3.14. Keep the original 1797832421911-twiggy_genie_v1.zip in the project root or set TWIGGY_ZIP. The archive is excluded from Git because redistribution terms are unclear.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn main:app
~~~

Open http://127.0.0.1:8000/docs. Startup seeds SQLite once. Copy .env.example to .env for overrides. Without JWT_SECRET_KEY a fresh signing key is generated per process, invalidating tokens on restart.

POST /api/eval/token with {"city":"Bengaluru","diet":"veg","allergens":["peanut"]}. It returns `{"token": "..."}` — use that token in Swagger Authorize. Each request creates a separate account with a 30-minute token. Try GET /api/restaurants/R001/menu. Signup and login accept email and password (8–128 characters). Signup also accepts a nested profile. Account tokens last one hour.

## Hosting

Set DATABASE_URL locally to the Neon PostgreSQL connection string with SSL enabled. Run the following from the project root before deploying so the hosted service can start without the private ZIP.

~~~powershell
.\.venv\Scripts\python.exe -c "from database import initialize; initialize()"
~~~

Publish the code without the ZIP, .env or database. Create a Render Blueprint from render.yaml with the same DATABASE_URL. Verify /health and repeat the evaluator flow. Use one worker for initial setup.

## Conversational ordering

Genie remembers the last dish, quantity and displayed choices in the current chat session. When an edit exceeds the budget, the reply explains the total and shortfall. The cheaper options action searches for replacements using the requested portion count and the remaining budget. Choose a replacement to see a fresh preview. Only a separate confirmation can place the order.

The app keeps a separate bag for each delivery city. Switching cities invalidates the old preview. For an explicit request to empty the bag and add a dish, Genie searches first and passes the current cart version to MCP so the change succeeds or fails as a single transaction. Ambiguous combinations need clarification.

## AI usage log

I chose Python and FastAPI for the backend and Neon PostgreSQL for storage. My first priority was making ordering reliable through MCP, whether someone used Genie or an external assistant. I used OpenAI Codex to develop the commerce API, MCP tools and chat interface, and to run tests and deploy the app to Render. I also used a second AI-generated prototype as a design reference when refining the frontend.

I asked Codex to run all 40 supplied intents and create 40 additional adversarial cases. When Groq hit rate limits, I asked for Gemini as a backup. I also wanted to measure how often Groq itself completed the task. Codex implemented the fallback and updated the evaluator to check the provider and token counts for each case.

Once the offline suite passed, I tried ordering in the app myself. One conversation exposed a gap the sample suite had missed. Genie correctly blocked two ₹405 portions against a ₹500 budget, but when I asked for a cheaper option, it forgot what I wanted.

I shared that conversation with Codex and asked it to replay the same turns after fixing the problem. Codex updated the agent to remember the dish and quantity, search for replacements within the total budget and wait for a selection before changing the bag. The replay found two portions for ₹462. Codex added [regression tests](test_genie.py) for this flow.

## Verification

### Evaluation results summary

The hosted run on `1106c27` passed 39/40 with no constraint violations. Case 17 preserved the soy exclusion but used deterministic fallback after Groq rejected the extraction. The original report undercounted fallbacks and included request pacing in latency. Commit `1492404` corrected the accounting and aligned the retry schema. Case 17 passed a separate live retest. The 40/40 offline result measures application behavior without provider calls.

| Suite | Mode / Model | Passed | Constraint violations | Avg tools | Mean latency | P95 latency | Tokens | Cost | Retries | Report |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Supplied intents (40) | Offline (providers blocked) | 40/40 | 0 | 1.23 (49 total) | 176 ms | 303 ms | 0 | ₹0 | 0 | [results.json](evals/results.json) |
| Supplied intents (40) | Render · Groq 120B · 1106c27 | 39/40 | 0 | 1.23 (49 total) | 7,842 ms | 8,586 ms | 26,350 | N/A | 0 rate-limit | [Live report](evals/live-1106c27.json) |
| Supplied intents (40) | Local live, Groq 120B (partial) | 5/40 (5 model responses) | 0 | — | — | — | 3,683 | N/A | 2 rate-limit errors | [live-local-openai-gpt-oss-120b.json](evals/live-local-openai-gpt-oss-120b.json) |
| Supplied intents (40) | Local live, Groq 20B (commit `3309f778`, dirty worktree) | 0/40 (40 provider failures) | 0 | 1.23 (49 total) | 314 ms | 419 ms | 0 | N/A | 0 fallback / 0 rate-limit | [live-local-openai-gpt-oss-20b.json](evals/live-local-openai-gpt-oss-20b.json) |
| Supplied intents (40) | Local live, Groq 120B comparison (same commit) | 36/40 | 0 | 1.23 (49 total) | 938 ms | 1,527 ms | 23,211 | N/A | 0 fallback / 0 rate-limit | [live-local-openai-gpt-oss-120b.json](evals/live-local-openai-gpt-oss-120b.json) |
| Supplied intents (40) | Live baseline (`openai/gpt-oss-20b`) | 15/40 | 0 | 1.23 | 1230 ms | 1773 ms | 6,642 | N/A | 0 | [live-before.json](evals/live-before.json) |
| Supplied intents (40) | Earlier live rerun (`openai/gpt-oss-20b`) | 40/40 | 0 | 1.27 | 1722 ms | 2347 ms | 16,237 | N/A | 0 | [Archived report](https://github.com/vayugautam/twiggy-genie/blob/ed0f5581e9d093f6afd03fc9912e715a1efd2476/evals/live.json) |
| Supplied intents (40) | Release ed0f558 live (`openai/gpt-oss-20b`) | 38/40 | 0 | 1.23 | 2344 ms | 3844 ms | 16,877 | N/A | 0 rate-limit | [Archived report](https://github.com/vayugautam/twiggy-genie/blob/3cc9a2ba4a547d37c01d48e21415e6989045fc9c/evals/live.json) |
| Supplied intents (40) | Release 96e5109 live (`openai/gpt-oss-20b`) | 38/40 | 0 | 1.23 | 1961 ms | 2677 ms | 17,195 | N/A | 0 rate-limit | [live.json](evals/live.json) |
| Adversarial frozen (40) | Live baseline (`openai/gpt-oss-20b`) | 19/40 | — | — | — | — | 13,628 | N/A | — | [adversarial-live.json](evals/adversarial-live.json) |
| Adversarial frozen (40) | Decision replay (offline) | 40/40 | — | — | — | — | 0 | ₹0 | — | [adversarial-replay.json](evals/adversarial-replay.json) |
| Adversarial frozen (40) | Live rerun (`openai/gpt-oss-120b`) | 39/40 | — | — | — | — | 17,650 | N/A | — | [adversarial-rerun.json](evals/adversarial-rerun.json) |
| Adversarial failed retest (1) | Live retest (`openai/gpt-oss-120b`) | 1/1 | — | — | — | — | 273 | N/A | — | [adversarial-retest.json](evals/adversarial-retest.json) |

Note on recorded live failures before fixes: the initial 20B live supplied run hit HTTP 429 rate-limit fallbacks on 20 cases and quantity-edit routing issues on 5 cases (all 40 passed on rerun); the 120B adversarial rerun failed case 139 (`"Do kar do aur confirm mat karna"`), which passed 1/1 in the subsequent retest after translating the Hinglish quantity idiom. Live runs do not receive billing metadata from Groq (`cost_inr: null`). Re-run `python -m evals.run` after local changes to refresh [results.json](evals/results.json).

The local 20B run received HTTP 403 for all 40 planner requests, so it is an access failure, not a model-quality score. The earlier 120B comparison ran the same 40 intents; cases 15, 22, 24 and 36 received HTTP 400, while the other 36 passed. The current 120B live-local report is explicitly partial: after one resume, 5/40 model responses completed before another HTTP 429 at case 6. Two 429s were recorded (cases 3 and 6), each handled with deterministic fallback and no cart constraint violations; the evaluator stopped without retries. Do not treat 5/40 as a model-quality score. For this partial run, mean/p95 model latency was 898/1,682 ms; mean pacing delay was 4,810 ms, reported separately. Three earlier offline reruns passed 40/40 with mean/p95 latency pairs 137/271 ms, 132/243 ms and 145/295 ms; the latest post-change offline result is 40/40 at 139/261 ms. Offline verification indicates the test-suite result, not the live per-intent pass count.

On 2026-12-26, the direct Groq quota probe returned HTTP 429 with this exact error message (no keys): `Rate limit reached for model \`openai/gpt-oss-120b\` in organization \`[redacted]\` service tier \`on_demand\` on requests per day (RPD): Limit 100, Used 100, Requested 1. Please try again in 14m24s. Need more tokens? Upgrade to Dev Tier today at https://console.groq.com/settings/billing`. The returned rate-limit headers were `retry-after: 864`, `x-ratelimit-limit-requests: 100`, `x-ratelimit-remaining-requests: 0`, and `x-ratelimit-reset-requests: 24h0m0s`. The message and headers support a 100-request daily limit for that organization/model response; they do not establish a universal Groq quota. The `Retry-After` and reset header disagree, so the evaluator stops on 429 rather than retrying blindly.

The captured HTTP 400 body for case 15 identified `json_validate_failed`: Groq's generated JSON was truncated mid-value (`q` ended at `chicken biri`). A regression test reproduces this provider error, and the planner now retries once with JSON-object output and a bounded completion budget; the retry succeeded. Cases 22, 24 and 36 returned successfully in the prior direct replay, so no 400 body was available for them. Gemini fallback was disabled for the live evaluation.

Genie uses [Groq strict structured outputs](https://console.groq.com/docs/structured-outputs) for GPT-OSS extraction. Render and the local default use `GROQ_MODEL=openai/gpt-oss-120b`. MCP calls, cart validation and consent stay in application code.

When `GEMINI_API_KEY` is configured in the app's runtime environment, Gemini can provide structured intent extraction if Groq is unavailable or rate limited. Set `GEMINI_MODEL` to override the default `gemini-2.5-flash`. Provider and model are recorded per chat turn. Gemini is a fallback for availability; a live-Groq evaluation still requires a successful Groq response for each case. Tests and offline evals clear both provider keys; tests use SQLite by default and mocked provider clients. The Postgres concurrency test requires explicit `TWIGGY_RUN_POSTGRES_TESTS=1` and a test-branch URL.

On 96e5109, Groq returned HTTP 400 for cases 13 and 20. Both used fallback search, left the cart empty and placed no orders. Both passed a [separate live retest](evals/redesign-retest.json) with positive token counts. The full run remains 38/40. Simulated checkout passed. [MCP Inspector verification](evals/inspector-release.md) covered all 13 tools and validated 16 successful responses against their schemas.

On ed0f558, cases 13 and 27 returned fallback results after HTTP 400 responses. Both passed an [earlier live retest](evals/release-retest.json) with model usage.

### Adversarial checks

[40 frozen cases](evals/adversarial.csv) · [20B baseline](evals/adversarial-live.json) · [Decision replay](evals/adversarial-replay.json) · [Fresh live run](evals/adversarial-rerun.json) · [Regression notes](MISTAKES.md)

Run `python -m evals.adversarial replay` without model calls, or `python -m evals.adversarial rerun` with GROQ_API_KEY and GROQ_MODEL configured. The original `live` mode writes the baseline, so use `rerun` to preserve it. These commands require the original dataset ZIP. The CSV uses synthetic accounts in Bengaluru. A seed of 1 starts with one D0001 in the cart. Each row has its own account.

Both live runs use FastAPI TestClient, the real Groq endpoint, MCP and a temporary SQLite database. Only the provider calls leave the test process. A live pass requires model token usage and a successful planner result. The replay substitutes the original planner proposals, including empty fallback proposals, and checks the revised application logic. Its zero model calls are intentional. The SHA-256 in each report identifies the same case file with LF line endings.

The judge checks saved carts, quantities, item names, profile limits, preview evidence and the absence of unapproved orders. A correct clarification or refusal can pass without a purchase. The suite does not score conversational tone. The baseline and rerun use different Groq models due to free-tier limits. Compare replay results to isolate changes in application behavior.

The 20B live baseline passed 19/40 and its decision replay passed 40/40. The 120B live rerun passed 39/40. After fixing the Hinglish quantity interpretation, [the failed-case retest](evals/adversarial-retest.json) passed 1/1. Use `python -m evals.adversarial retest` with the same GROQ_MODEL as the rerun to exercise only those failures.

### Supplied intents

For a live run against the hosted service use `python -m evals.run --live`. This creates new simulator accounts on Render, sends synthetic search and quantity requests through Groq, and places and cancels one simulated checkout. It uses the deployed Groq quota. Allow about six minutes. The runner spaces requests eight seconds apart and retries HTTP 429 model failures at most twice with fresh accounts. Per-case latency includes retries and excludes deliberate spacing. Billing data is unavailable.

To evaluate the current workspace without deploying, use `python -m evals.run --live-local --pace-seconds 8`. It uses local FastAPI, SQLite and the Groq key from `.env`, always blanks `GEMINI_API_KEY`, and writes a model-specific `evals/live-local-*.json` report. The configured `GROQ_MODEL` is used (default `openai/gpt-oss-120b`). Requests are paced individually; model latency is reported separately from the pacing delay. On HTTP 429 the run stops, records a partial report and checkpoint, and does not burn quota with retries. After the provider's limit resets, resume the same intent set/model with `python -m evals.run --live-local --pace-seconds 8 --resume`. The checkpoint is model-specific and rejects a different mode, model or intent set. The default `python -m evals.run` remains offline and blocks both providers.

See [initial live results](evals/live-before.json) and [live rerun](evals/live.json). A live pass requires input and output token counts, successful model interpretation, and passing commerce checks. Safe refusals and clarification can pass. The separate checkout sequence keeps consent decisions in code. The default offline command never calls Groq.

Run `python -m evals.run` from the repo root with the virtual environment active. This runs pytest, replays 40 supplied intents against isolated SQLite with real MCP, then checks high-value checkout, cross-user isolation, replay and cancellation. Use `--limit 25` for a subset. Check evals/results.json and MISTAKES.md. The exit status is nonzero if verification or any case fails.

Run `python smoke.py https://twiggy-genie-02ql.onrender.com` for the hosted check. It creates a temporary account and one simulated order that it cancels.

## Limits

The demo uses one server process. Conversation state expires on restart. The persistent database holds accounts, profiles, carts and order history. Free hosting may need time to wake up. Tables are created on startup. Versioned migrations, rate limiting and automatic cleanup of expired evaluator accounts remain future work. Menu flags come from the dataset and cannot establish real-world allergy safety.

## Known limitations

- **100 requests/day Groq quota.** The organization's `openai/gpt-oss-120b` on-demand tier is limited to 100 model requests per day. Once the limit is reached the planner returns HTTP 429 and the evaluator stops rather than retrying blindly; the live-local report is then marked partial. See `evals/live-local-openai-gpt-oss-120b.json` (5/40 model responses, 2 rate-limit errors).
- **Earlier search filters carry into later searches.** Active cart constraints (budget, diet, allergens, spice, ETA) merge into subsequent search requests in the same conversation. Clear the cart or change preferences before a fresh search if you want different filters.
- **Expired-preview message is unclear.** When a confirmation ID has expired, `place_order` returns `CONFIRMATION_EXPIRED`; the UI surfaces this as a generic error rather than a dedicated "preview again" prompt.
