# Twiggy Genie

[Try the simulator](https://twiggy-genie-02ql.onrender.com/) · [API explorer](https://twiggy-genie-02ql.onrender.com/docs) · [Architecture](ARCHITECTURE.md) · [Evaluation report](evals/results.json)

Select **Try a 30-minute demo** and save or close preferences. Try “Spicy under ₹300”, choose a dish, then say “make it two”. Check the total before confirming. Orders, delivery and cancellation are simulated. Voice input and playback depend on browser support.

## Connect an MCP client

Use Streamable HTTP at `https://twiggy-genie-02ql.onrender.com/mcp` with an Authorization bearer header. Get a temporary token in PowerShell.

~~~powershell
$base = 'https://twiggy-genie-02ql.onrender.com'
$session = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType 'application/json' -Body '{"city":"Bengaluru","diet":"veg","allergens":["peanut"]}'
$headers = @{Authorization = "Bearer $($session.token)"}
Invoke-RestMethod -Headers $headers -Uri "$base/api/cart"
~~~

Supply the value of `$headers.Authorization` privately in your client. Discover tools, call get_menu for R001, add_to_cart with D0001 and preview_order. Obtain explicit approval before calling place_order with the returned confirmation_id. If extra_confirmation_required is true, obtain a second approval and use the new ID. External clients are responsible for collecting consent. Genie tracks its own confirmation state.

## Local development

Use Python 3.14. Keep the original 1797832421911-twiggy_genie_v1.zip in the project root or set TWIGGY_ZIP. The archive is excluded from Git because redistribution terms are unclear.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn main:app
~~~

Open http://127.0.0.1:8000/docs. Startup seeds SQLite once. Copy .env.example to .env for overrides. Without JWT_SECRET_KEY a fresh signing key is generated per process, invalidating tokens on restart.

POST /api/eval/token with {"city":"Bengaluru","diet":"veg","allergens":["peanut"]}. Use access_token in Swagger Authorize. Each request creates a separate account with a 30-minute token. Try GET /api/restaurants/R001/menu. Signup and login accept email and password (8–128 characters). Signup also accepts a nested profile. Account tokens last one hour.

## Hosting

Set DATABASE_URL locally to the Neon PostgreSQL connection string with SSL enabled. Run the following from the project root before deploying so the hosted service can start without the private ZIP.

~~~powershell
.\.venv\Scripts\python.exe -c "from database import initialize; initialize()"
~~~

Publish the code without the ZIP, .env or database. Create a Render Blueprint from render.yaml with the same DATABASE_URL. Verify /health and repeat the evaluator flow. Use one worker for initial setup.

## Verification

For a live run use `python -m evals.run --live`. This creates new simulator accounts on the hosted service, sends synthetic search and quantity requests through Groq, and places and cancels one simulated checkout. It uses the deployed Groq quota. Allow about six minutes. The runner spaces requests eight seconds apart and retries HTTP 429 model failures at most twice with fresh accounts. Per-case latency includes retries and excludes deliberate spacing. Billing data is unavailable.

See [initial live results](evals/live-before.json) and [live rerun](evals/live.json). A live pass requires input and output token counts, successful model interpretation, and passing commerce checks. Safe refusals and clarification can pass. The separate checkout sequence keeps consent decisions in code. The local command below never calls Groq.

Run `python -m evals.run` from the repo root with the virtual environment active. This runs pytest, replays 40 supplied intents against isolated SQLite with real MCP, then checks high-value checkout, cross-user isolation, replay and cancellation. Use `--limit 25` for a subset. Check evals/results.json and MISTAKES.md. The exit status is nonzero if verification or any case fails.

Run `python smoke.py https://twiggy-genie-02ql.onrender.com` for the hosted check. It creates a temporary account and one simulated order that it cancels.

The default planner uses rules. Set GROQ_API_KEY to enable optional model-assisted search interpretation. This sends chat search text to Groq. The offline evaluator always disables it. Store secrets in your local .env or Render environment.

## Limits

The demo uses one server process. Conversation state expires on restart. The persistent database holds accounts, profiles, carts and order history. Free hosting may need time to wake up. Tables are created on startup. Versioned migrations, rate limiting and automatic cleanup of expired evaluator accounts remain future work. Menu flags come from the dataset and cannot establish real-world allergy safety.
