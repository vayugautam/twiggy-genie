# Remote MCP verification

Tested application revision [96e5109](https://github.com/vayugautam/twiggy-genie/commit/96e5109fa98ffb887789ef08413b2ce99a5bb018) on Render at https://twiggy-genie-02ql.onrender.com/mcp with the official @modelcontextprotocol/inspector 2.20.0 CLI via its runCli entry point. The transport was Streamable HTTP. The test used fresh simulator accounts and no real purchases.

The client discovered 13 tools with output properties. All 13 were invoked successfully. Python jsonschema validated all 16 successful structuredContent responses against their advertised outputSchema, including repeated additions and both confirmation steps.

| Tool | Check |
|---|---|
| search_restaurants | Nonempty results at ₹300 or less, ETA at most 30 minutes and spice at least 3 |
| get_menu | R001 included D0001 |
| add_to_cart | One D0001 totaled ₹343 |
| update_cart_item | Two portions totaled ₹686 |
| view_cart | Read back ₹686 |
| replace_cart_item | Replaced D0001 with D0005 |
| remove_from_cart | Removed D0005 and observed empty cart |
| clear_cart | Added an item again and verified clearing removed it |
| preview_order | Seven D0001 totaled ₹2,401 |
| place_order | First approval returned a different confirmation ID and extra approval flag. Second approval returned PLACED |
| track_order | Returned an active order before preparation |
| cancel_order | Returned CANCELLED |
| list_orders | Confirmed cancelled status in history |

Two additional Inspector calls with a fresh profile returned isError=true and the expected domain codes. D0010 conflicted with the peanut exclusion (ALLERGEN_CONFLICT). A fabricated confirmation ID was rejected (INVALID_CONFIRMATION).

To repeat, use the README token instructions with Bengaluru, veg, peanut exclusion and a ₹5,000 budget. Use Inspector with the bearer header, call tools/list, then tools/call in the sequence above. Keep credentials and confirmation IDs out of captured output.

## Hosted web checks

A separate HTTP check on the same revision returned three eligible vegetarian recommendations under a ₹500 budget with peanut excluded. The chat stream emitted start and completion events for both add_to_cart and preview_order. The final response requested confirmation and order history stayed empty.
