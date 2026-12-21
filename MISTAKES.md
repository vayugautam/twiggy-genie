# Twiggy regression memory

Read before changes. Entries are retained after repair so the evaluator can replay affected cases first.

- Packaging — Windows pip freeze included pywin32 unconditionally. Keep its platform marker when refreshing the lock for Linux.
- Judge — The order endpoint wraps its list in an object. Check the orders array itself. Treating the wrapper as a list incorrectly flagged every case for unauthorized checkout.
- case 1 / tool_error — Bare dict annotations returned text from FastMCP. Declare structured return types and verify structuredContent through a real client.
- Groq — The old default model returned 404. Check account model availability and verify nonzero usage on a live search before reporting that Groq is active. Offline evaluations deliberately disable Groq.

## Live Groq evaluation

The initial hosted run verified 15/40 model responses. The rerun on 3fe35f9 verified 40/40 with no retries. Keep both reports in evals/.

- cases 11, 18, 25, 32, 39 / model — Quantity edits skipped the planner. Extract the count through Groq, cross-check it in Python and ask which dish when the cart has no unique target. Keep consent deterministic.
- cases 12, 13, 14, 15, 17, 19, 20, 21, 23, 24, 26, 27, 29, 30, 31, 33, 35, 36, 37, 38 / model — Fallback hid provider failures. A quota probe confirmed HTTP 429 during the first run. Individual status codes were unavailable then. Space live cases eight seconds apart, retry only explicit 429 responses with fresh accounts, and require positive input and output usage plus no model error.
- cases 8, 22 / budget — A single portion could fit the budget while two exceeded it. Apply the per-portion ceiling before ranking and still enforce the aggregate cart limit. Both cases reached a preview on the rerun.
