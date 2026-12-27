# How Twiggy works

~~~mermaid
flowchart TD
  UI[Web chat] --> O[Orchestrator]
  O --> P[Genie planner]
  P --> G[Optional Groq or Gemini extraction]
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
  L --> F[Local MISTAKES.md]
  F --> QA
~~~

## A turn

The chat orchestrator in pipeline.py serializes turns per account. Genie discovers tools using the official Python MCP client over in-process HTTP. Its bounded planner makes up to six calls per turn. With GPT-OSS 20B or 120B, Groq extracts filters or quantities through a strict JSON schema. Unspecified filters are null and removed before local validation. Other model overrides retain function calling. Python owns all mutations and approvals. Chat SSE sends tool progress as calls run, then streams the verified reply. Tracking SSE emits simulated status changes.

## MCP contract

Both clients use Streamable HTTP at `/mcp`. The bearer token identifies the user. All 13 tools expose typed input and output schemas in [mcp_tools.py](mcp_tools.py).

| Purpose | Required tools | Extensions |
| --- | --- | --- |
| Browse | `search_restaurants`, `get_menu` | — |
| Manage a cart | `add_to_cart`, `view_cart` | `update_cart_item`, `replace_cart_item`, `remove_from_cart`, `clear_cart` |
| Check out | `preview_order`, `place_order` | — |
| Follow an order | `track_order`, `cancel_order` | `list_orders` |

Catalogue descriptions never enter tool results. ETA combines preparation with travel at 20 km/h from the restaurant to profile coordinates or the city centre. A typed address alone is not geocoded.

Commerce validates constraints before mutations. Checkout locks the account, compares a five-minute preview with the current profile and cart, rechecks availability and prices, and consumes the preview in the order transaction. Above ₹2,000 the first approval issues a new challenge. The response verifier checks the result after execution and cannot roll back a committed action. Cancellation is available only before preparation begins.

## Data model

[database.py](database.py) defines accounts and the catalogue. [commerce.py](commerce.py) defines carts and orders. The diagram shows the foreign keys that the database enforces.

~~~mermaid
erDiagram
  users ||--o| carts : owns
  users ||--o{ orders : places
  restaurants ||--o{ dishes : offers
  users {
    string id PK
    string email UK
    string password_hash
    json profile
  }
  restaurants {
    string id PK
    string city
    json data
  }
  dishes {
    string id PK
    string restaurant_id FK
    json data
  }
  carts {
    string uid PK, FK
    json state
  }
  orders {
    string id PK
    string uid FK
    float created
    json snapshot
    float cancelled
  }
~~~

Each account has at most one cart row. Its state keeps city bags, dish IDs and quantities, constraints, a version and any pending preview. The order snapshot preserves purchased items and prices. The simulator derives status from elapsed time since creation and the cancellation timestamp.

## Trade-offs

- **One web process.** Per-user turn locks keep concurrent chat messages in order. Restarting loses conversational context. Multiple workers would need shared session storage and coordination.
- **JSON carts and snapshots.** A transaction can replace an entire bag and invalidate its preview together. Dish references inside JSON need application checks, and item-level reporting takes more work than querying an order-lines table.
- **Checkout validation.** Rechecking prices, availability, diet, allergens and budget adds database work. It also protects users when a client skips Genie or a menu changes after preview. An external client must still ask its user for consent.
- **Server-sent events.** A one-way stream carries tool progress and delivery updates. Each edit or approval needs its own authenticated request.

## Verification and memory

The agents in evals/run.py are deterministic Python components. The verifier runs the test suite. The chat worker creates isolated users and reads back persisted state. The judge checks traces, clarifying questions, dietary restrictions, price, consent and outcomes. A valid refusal or budget block may pass a case. Passing the supplied checks does not measure unrestricted language understanding. Latency includes local account creation and readback. The separate checkout scenario is excluded from intent averages.

The [memory agent](lessons.py) records fixed error codes and repair guidance in a local `MISTAKES.md`. It deduplicates entries and prioritizes failed intent IDs on later runs. A clean checkout starts with no entries. Render's temporary filesystem can lose these notes on restart. Durable regression checks live in the test suite. No raw chats or credentials belong in the notes.
