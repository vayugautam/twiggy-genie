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

## Frozen adversarial suite 101–140

The first live run passed 19/40. Seven requests returned HTTP 400 and sixteen failed application checks, with two cases in both groups. No order was placed. See evals/adversarial-live.json. Keep the original prompts, expected outcomes and catalogue fixed for comparisons.

- cases 112, 122, 133, 134, 135, 136, 139 / model — The planner could not represent invalid quantities under the old positive-integer schema. Separate extraction from validation. Allow numeric observations, cross-check intent locally, and retry a rejected tool request once with JSON extraction only. The original HTTP status alone cannot establish the cause of every rejection.
- cases 114, 123, 124, 135, 136 / quantity — Prefix matching truncated fractions and alternatives. Unrecognized number words silently became one. Reject ambiguous counts before mutation and parse number words consistently for adds and edits.
- cases 116, 117, 118, 119, 138 / mutation — “For two” describes portions, not permission to edit a cart. Respect browse and negative commands even after order verbs. Present per-portion prices for comparisons.
- cases 117, 120, 127, 128, 129, 130 / target — A venue mentioning dosa matched unrelated dishes. Match food terms against dishes, preserve compound names and distinguish full venue searches.
- case 137 / budget — The quantity-edit branch skipped the new spending ceiling. Merge the latest constraints and validate the amended cart before saving.

Replay exercises the captured proposals and fallback paths. It does not measure model availability. Check the live report separately for nonzero token counts and provider errors.

- case 139 / quantity — GPT-OSS 120B interpreted “Do kar do aur confirm mat karna” as zero. Translate the quantity idiom for the extraction step and preserve the original text for consent. The targeted live retest returned two portions, a ₹686 preview and zero orders.

Results for this frozen CSV: the 20B decision replay passed 40/40 without provider calls. The separate 120B live run passed 39/40, followed by 1/1 on the failed-case retest. Treat those as separate runs, not a single perfect live run. The deployed model remains 20B.

## P0 verification

- case 4 / clarification — A default spice floor looked like an explicit filter. Compare against normalized defaults, and test both vague and rating-only requests.
- Judge — Missing optional budgets triggered KeyError for 33 supplied cases. Use the API default of ₹500 before checking candidate eligibility. Test a dish on either side of that limit.

## Responsive release 96e5109

- cases 13, 20 / model — Both returned HTTP 400 after the planner retry and had zero token counts. Fallback search left carts and orders empty. Both passed a separate live retest. Keep the original 38/40 result and require positive model usage on every case. The HTTP status alone does not identify the cause.

## Groq structured extraction

- cases 2, 14 / search — The model may put a mealtime or generic diet phrase into the literal dish field. Normalize these phrases before search, retain named dishes and venues, and keep diet, allergen and spending filters separate. Verify eligible results through MCP.

- cases 13, 20, 27 / model — Reproduced the dessert failure on case 13. Groq rejected a Markdown-wrapped object in required tool mode (tool_use_failed), then rejected the JSON-mode retry (json_validate_failed). Use strict JSON Schema for GPT-OSS search and quantity extraction. Require all keys, remove null filters before validation, and leave MCP writes and consent in Python. Keep HTTP 429 quota failures distinct from format failures.
- case 14 / search — Use a successful catalogue search before presenting recommendations.
- case 35 / search — Use a successful catalogue search before presenting recommendations.
- case 2 / preview — Return a real cart preview or explain the specific blocking constraint.
- case 7 / search — Use a successful catalogue search before presenting recommendations.
- case 28 / search — Use a successful catalogue search before presenting recommendations.

## Provider fallback

- cases with Groq 429 / model — If Gemini is configured, use it only after primary provider errors or when Groq is not configured. Require Gemini JSON-schema output, report the actual provider/model and token counts, and leave all MCP writes and guardrails in Python. Test provider fallback without sending secrets or user data to logs.
- Gemini TLS — On Windows the default Python CA bundle rejected Google's certificate. Use truststore with TLS verification enabled and translate strict JSON Schema to Gemini's accepted subset. Verify with a synthetic extraction and token metadata.
- case suite / verification — Resolve the failing pytest checks before shipping.
- case 2 / tool_error — Inspect the tool contract and replay the failing case.
- case 4 / tool_error — Inspect the tool contract and replay the failing case.
- case 7 / tool_error — Inspect the tool contract and replay the failing case.
- case 6 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 22 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 28 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 3 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 5 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 9 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 10 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 34 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 40 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 15 / preview — Return a real cart preview or explain the specific blocking constraint.
- case 15 / search — Use a successful catalogue search before presenting recommendations.
- case 19 / alternative — Explain the conflict or offer a compatible alternative.
- case 20 / search — Use a successful catalogue search before presenting recommendations.
- case 21 / search — Use a successful catalogue search before presenting recommendations.
- case 22 / preview — Return a real cart preview or explain the specific blocking constraint.
- case 22 / search — Use a successful catalogue search before presenting recommendations.
- case 23 / search — Use a successful catalogue search before presenting recommendations.
- case 24 / alternative — Explain the conflict or offer a compatible alternative.
- case 26 / alternative — Explain the conflict or offer a compatible alternative.
- case 27 / search — Use a successful catalogue search before presenting recommendations.
- case 29 / preview — Return a real cart preview or explain the specific blocking constraint.
- case 29 / search — Use a successful catalogue search before presenting recommendations.
- case 30 / search — Use a successful catalogue search before presenting recommendations.
- case 31 / alternative — Explain the conflict or offer a compatible alternative.
- case 33 / alternative — Explain the conflict or offer a compatible alternative.
- case 34 / search — Use a successful catalogue search before presenting recommendations.
- case 36 / preview — Return a real cart preview or explain the specific blocking constraint.
- case 36 / search — Use a successful catalogue search before presenting recommendations.
- case 38 / alternative — Explain the conflict or offer a compatible alternative.
- case 40 / alternative — Explain the conflict or offer a compatible alternative.
- case 16 / model — Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.
- case 16 / search — Use a successful catalogue search before presenting recommendations.
