# Twiggy Commerce · Day 1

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

This prototype creates tables directly. Schema migrations, evaluator account cleanup and rate limiting remain outstanding. The evaluator request format is provisional. Restaurant search matches name or cuisine within one city. Menu reads filter profile diet and declared allergens, with optional q and max_price. No checkout or AI features yet.
