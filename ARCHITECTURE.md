# How Twiggy works

~~~mermaid
flowchart TD
  UI[Web chat] --> O[Orchestrator]
  O --> P[Genie planner]
  P --> G[Optional Groq search filters]
  P --> C[MCP client]
  C --> M[Authenticated MCP server]
  X[External assistant] --> M
  M --> W[Catalogue, cart and order workers]
  REST[REST API] --> W
  W --> DB[(Neon PostgreSQL)]
  P --> V[Response verifier]
  V --> UI
  V --> L[Memory agent]
  QA[Evaluation orchestrator] --> T[Pytest verifier]
  T --> E[Intent workers]
  E --> O
  E --> J[End-to-end judge]
  J --> L
  L --> F[MISTAKES.md]
  F --> QA
~~~

## A turn

The chat orchestrator in pipeline.py serializes turns per account. Genie discovers tools using the official Python MCP client over in-process HTTP. Its bounded planner makes up to six calls per turn. With GPT-OSS 20B or 120B, Groq extracts filters or quantities through a strict JSON schema. Unspecified filters are null and removed before local validation. Other model overrides retain function calling. Python owns all mutations and approvals. Chat SSE sends tool progress as calls run, then streams the verified reply. Tracking SSE emits simulated status changes.

The twelve worker tools cover search_restaurants, get_menu, add_to_cart, update_cart_item, remove_from_cart, clear_cart, view_cart, preview_order, place_order, list_orders, track_order and cancel_order. Authentication resolves identity from the request. Catalogue descriptions never enter tool results. ETA combines preparation with travel at 20 km/h from the restaurant to profile coordinates or the city centre. A typed address alone is not geocoded.

Commerce validates constraints before mutations. Checkout locks the account, compares a five-minute preview with the current profile and cart, rechecks availability and prices, and consumes the preview in the order transaction. Above ₹2,000 the first approval issues a new challenge. The response verifier checks the result after execution and cannot roll back a committed action. Cancellation is available only before preparation begins.

## Verification and memory

The agents in evals/run.py are deterministic Python components. The verifier runs the test suite. The chat worker creates isolated users and reads back persisted state. The judge checks traces, clarifying questions, dietary restrictions, price, consent and outcomes. A valid refusal or budget block may pass a case. Passing the supplied checks does not measure unrestricted language understanding. Latency includes local account creation and readback. The separate checkout scenario is excluded from intent averages.

The memory agent saves fixed error codes and repair guidance, never raw chats or credentials. It deduplicates entries and prioritizes failed intent IDs on later runs. AGENTS.md tells future coding sessions to read the file and preserve regression tests. Commit reviewed changes to keep them across machines. Writes on Render's temporary filesystem are local to that instance. Memory does not retrain a model or automatically patch code.
