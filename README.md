# Twiggy Genie

[Try the simulator](https://twiggy-genie-02ql.onrender.com/) · [API explorer](https://twiggy-genie-02ql.onrender.com/docs) · [Architecture](ARCHITECTURE.md) · [Evaluation report](evals/results.json)

## Try the demo

1. Choose **Explore as a guest** for a 30-minute simulator session. Set your city, diet, allergens and budget from the city button.
2. Try “Kuch meetha dikhao” or “Spicy under ₹300”. Watch the tool calls, add a dish and ask “make it two”. Use **Dictate** and **Listen** in a browser with speech support. Dictation requires microphone access and may need a network connection.
3. For a group demo, set a ₹1,000 budget, add a dish, open **Start a group order** and create a link. Open it in another browser to add a dish. The host’s bag refreshes every six seconds. Only the host can review and confirm the final total.
4. Watch the order progress in chat. After delivery, ask “my usual” or open **My usual**. Sign in to retain order history across sessions. Orders and payments are simulated.

**Test login** — Use **Explore as a guest** without credentials. To test saved preferences across sessions, select **Create an account**, register with a test email and an 8–128 character password, then sign back in with those credentials.

## Feature status

| Brief | What works in the simulator |
| --- | --- |
| M1–M2 | Sign-up, login, per-user profiles, filtered restaurant and menu search, carts and simulated order status |
| M3 | Authenticated Streamable HTTP at `/mcp`, eight required tools and five extensions. See the [tool list](ARCHITECTURE.md#mcp-contract) and [MCP Inspector checks on revision 96e5109](evals/inspector-release.md). |
| M4–M5 | Multi-turn edits, clarification, preview and approval. Commerce enforces diet, allergens and budget, checks restaurant availability and requires another approval above ₹2,000. Catalogue descriptions stay out of model input. |
| M6 | [Reproducible evaluations](#verification) with separate offline and live results |
| G1–G3 | Streaming replies and tool traces, recommendations from delivered orders and live order tracking in chat |
| Bonuses | Hinglish, shared group bags, time-of-day picks, dictation and spoken replies. Voice support depends on browser speech services and microphone permission. |

## Database

The production database is Neon PostgreSQL. Configure `DATABASE_URL` with Neon's pooled PostgreSQL connection string and `sslmode=require`. SQLAlchemy connects through psycopg and checks connections before use. Keep the URL only in the local `.env` or the Render service environment. The checked-in `.env.example` uses placeholders.

FastAPI serves both the web interface and the commerce API. See [Architecture](ARCHITECTURE.md) for the database schema, checkout flow and design trade-offs.

### Inside Genie

- **For you** ranks dishes and cuisines from up to 30 delivered orders, then favours breakfast, lunch, snacks, dinner or late-night dishes based on India time. Picks respect the current city, open restaurants, diet, allergens, bag constraints and remaining budget.
- **Group orders** use a revocable 15-minute link. Guests see the shared bag and eligible menu. The host’s restrictions apply to every addition. Guests should check their own dietary needs before adding. A change invalidates the previous checkout preview.
- Expand the **tool calls** in chat to see each MCP operation, its outcome and elapsed time. With `Accept: text/event-stream`, `POST /api/chat` sends paired `tool_start` and `tool_complete` events before the verified answer. The JSON interface still returns the final trace.
- **Live tracking** resumes in chat after a refresh. The authenticated order stream updates each card until delivery or cancellation. On mobile, the bottom button opens the bag.

## Connect an MCP client

Use Streamable HTTP at `https://twiggy-genie-02ql.onrender.com/mcp` with an Authorization bearer header. Get a temporary token in PowerShell.

~~~powershell
$base = 'https://twiggy-genie-02ql.onrender.com'
$session = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType 'application/json' -Body '{"city":"Bengaluru","diet":"veg","budget":500,"allergens":["peanut"]}'
$headers = @{Authorization = "Bearer $($session.token)"}
Invoke-RestMethod -Headers $headers -Uri "$base/api/cart"
~~~

Supply the value of `$headers.Authorization` privately in your client. Discover tools, call get_menu for R001, add_to_cart with D0001 and preview_order. Obtain explicit approval before calling place_order with the returned confirmation_id. If extra_confirmation_required is true, obtain a second approval and use the new ID. External clients are responsible for collecting consent. Genie tracks its own confirmation state.

Tools: search_restaurants, get_menu, add_to_cart, update_cart_item, replace_cart_item, remove_from_cart, clear_cart, view_cart, preview_order, place_order, list_orders, track_order, cancel_order.

## Local development

Use Python 3.14. Download the [challenge dataset](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) and keep `1797832421911-twiggy_genie_v1.zip` in the project root, or point `TWIGGY_ZIP` to the archive. Seeding and the evaluation runner read the ZIP directly. Keep it outside Git.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn main:app
~~~

Open [the app](http://127.0.0.1:8000/) or [Swagger UI](http://127.0.0.1:8000/docs). Startup seeds SQLite once. Copy [.env.example](.env.example) to `.env` for overrides. Without `JWT_SECRET_KEY` a fresh signing key is generated per process, invalidating tokens on restart.

POST /api/eval/token with {"city":"Bengaluru","diet":"veg","budget":500,"allergens":["peanut"]}. It returns `{"token": "..."}` — use that token in Swagger Authorize. Each request creates a separate account with a 30-minute token. Try GET /api/restaurants/R001/menu. Signup and login accept email and password (8–128 characters). Signup also accepts a nested profile. Account tokens last one hour.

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

Each row links to a single completed run of the 40 supplied intents. The offline run exercises the application with both providers disabled. The hosted result is a snapshot of revision `1106c27`.

| Run | Passed | Constraint violations | Mean tool calls | Mean latency | P95 latency | Tokens | Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Offline](evals/results.json) | 40/40 | 0 | 1.23 | 176 ms | 303 ms | 0 | ₹0 |
| [Render · Groq GPT-OSS 120B](evals/live-1106c27.json) | 39/40 | 0 | 1.23 | 7,842 ms | 8,586 ms | 26,350 | Unavailable |

**What failed on Render?** Case 17 kept the soy exclusion, but Groq rejected the extraction and Genie used deterministic fallback. Only 39 cases had model responses. That report undercounted fallbacks and included deliberate request spacing in latency. Revision `1492404` corrected the accounting and aligned the retry schema. Case 17 passed separately. The table preserves the original score.

**Earlier runs.** The [hosted baseline](evals/live-before.json) passed 15/40. An [earlier hosted run](evals/live.json) passed 20/40 with 42 rate-limit retries. The [local 120B run](evals/live-local-openai-gpt-oss-120b.json) stopped after five successful cases and is incomplete. The [local 20B run](evals/live-local-openai-gpt-oss-20b.json) received HTTP 403 on all 40 requests.

Genie uses [Groq strict structured outputs](https://console.groq.com/docs/structured-outputs) for GPT-OSS extraction. Render and the local default use `GROQ_MODEL=openai/gpt-oss-120b`. MCP calls, cart validation and consent stay in application code.

With `GEMINI_API_KEY` configured, Gemini can extract intent when Groq is unavailable or rate limited. Override `gemini-2.5-flash` with `GEMINI_MODEL`. The live Groq judge requires a successful Groq response with positive input and output token counts, plus passing commerce checks. A fallback cannot earn a Groq pass. Tests use SQLite and mocked providers by default. The optional PostgreSQL concurrency test requires `TWIGGY_RUN_POSTGRES_TESTS=1` and a test-branch URL.

### Adversarial checks

[40 frozen cases](evals/adversarial.csv) · [20B baseline](evals/adversarial-live.json) · [Decision replay](evals/adversarial-replay.json) · [Fresh live run](evals/adversarial-rerun.json) · [Regression notes](#regression-notes)

Run `python -m evals.adversarial replay` without model calls, or `python -m evals.adversarial rerun` with GROQ_API_KEY and GROQ_MODEL configured. The original `live` mode writes the baseline, so use `rerun` to preserve it. These commands require the original dataset ZIP. The CSV uses synthetic accounts in Bengaluru. A seed of 1 starts with one D0001 in the cart. Each row has its own account.

Both live runs use FastAPI TestClient, the real Groq endpoint, MCP and a temporary SQLite database. Only the provider calls leave the test process. A live pass requires model token usage and a successful planner result. The replay substitutes the original planner proposals, including empty fallback proposals, and checks the revised application logic. Its zero model calls are intentional. The SHA-256 in each report identifies the same case file with LF line endings.

The judge checks saved carts, quantities, item names, profile limits, preview evidence and the absence of unapproved orders. A correct clarification or refusal can pass without a purchase. The suite does not score conversational tone. The baseline and rerun use different Groq models due to free-tier limits. Compare replay results to isolate changes in application behavior.

The 20B live baseline passed 19/40 and its decision replay passed 40/40. The 120B live rerun passed 39/40. After fixing the Hinglish quantity interpretation, [the failed-case retest](evals/adversarial-retest.json) passed 1/1. Use `python -m evals.adversarial retest` with the same GROQ_MODEL as the rerun to exercise only those failures.

### Supplied intents

For a live run against the hosted service use `python -m evals.run --live`. This creates new simulator accounts on Render, sends synthetic search and quantity requests through Groq, and places and cancels one simulated checkout. It uses the deployed Groq quota. Allow about six minutes. The runner spaces requests eight seconds apart and retries HTTP 429 model failures at most twice with fresh accounts. Per-case latency includes retries and excludes deliberate spacing. Billing data is unavailable.

To evaluate the current workspace without deploying, use `python -m evals.run --live-local --pace-seconds 8`. It uses local FastAPI, SQLite and the Groq key from `.env`, always blanks `GEMINI_API_KEY`, and writes a model-specific `evals/live-local-*.json` report. The configured `GROQ_MODEL` is used (default `openai/gpt-oss-120b`). Requests are paced individually; model latency is reported separately from the pacing delay. On HTTP 429 the run stops, records a partial report and checkpoint, and does not burn quota with retries. After the provider's limit resets, resume the same intent set/model with `python -m evals.run --live-local --pace-seconds 8 --resume`. The checkpoint is model-specific and rejects a different mode, model or intent set. The default `python -m evals.run` remains offline and blocks both providers.

Run `python -m evals.run` from the repo root with the virtual environment active. It runs pytest, replays 40 supplied intents against isolated SQLite through MCP, then checks high-value checkout, cross-user isolation, replay and cancellation. Use `--limit 25` for a subset. Inspect [the offline report](evals/results.json) for the summary and per-case errors. The command exits nonzero if verification or a case fails.

Run `python smoke.py https://twiggy-genie-02ql.onrender.com` for the hosted check. It creates a temporary account and one simulated order that it cancels.

### Regression notes

The [memory agent](lessons.py) can create a local `MISTAKES.md` when checks fail. A fresh clone works without this file. See [conversation and provider regressions](test_genie.py), [checkout checks](test_commerce.py) and [MCP contract tests](test_mcp_contracts.py) for the repeatable checks.

## Limits

The demo uses one server process. Conversation state expires on restart. The persistent database holds accounts, profiles, carts and order history. Free hosting may need time to wake up. Tables are created on startup. Versioned migrations, rate limiting and automatic cleanup of expired evaluator accounts remain future work. Menu flags come from the dataset and cannot establish real-world allergy safety.

## Known limitations

- **Provider quotas.** A rate limit can interrupt a live run. The local runner saves a checkpoint on HTTP 429. Resume after the quota resets with the same model and intent set.
- **Earlier search filters carry into later searches.** Active cart constraints (budget, diet, allergens, spice, ETA) merge into subsequent search requests in the same conversation. Clear the cart or change preferences before a fresh search if you want different filters.
- **Expired-preview message is unclear.** When a confirmation ID has expired, `place_order` returns `CONFIRMATION_EXPIRED`; the UI surfaces this as a generic error rather than a dedicated "preview again" prompt.
