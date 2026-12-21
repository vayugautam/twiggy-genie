"""Bounded dialogue planner. Model suggestions can only narrow a search."""
import asyncio
import hashlib
import json
import logging
import os
import re
from collections import OrderedDict
from time import perf_counter

from commerce import Constraints, combine
from mcp_tools import connect, endpoint, lifespan

logger = logging.getLogger(__name__)
_sessions = OrderedDict()
_locks = [asyncio.Lock() for _ in range(64)]


def approved(message):
    return message.strip().casefold().rstrip(".!") in {
        "yes", "yes please", "confirm", "confirm order", "yes, place order", "haan"
    }


COUNTS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))
COUNT = r"(?:-?\d+|" + "|".join(COUNTS) + r")"


def requested_count(text):
    match = re.search(r"\b(?:make (?:it|that)|set|order|add|for|get me|buy|take|i want)\s+(" + COUNT + r")\b", text)
    if not match:
        return None
    if re.match(r"(?:[./]\d|\s*(?:or|to|-)\s*" + COUNT + r"\b|\s+and a half)", text[match.end():]):
        return 0
    word = match[1]
    return COUNTS[word] if word in COUNTS else int(word)


def browse_only(text):
    return bool(re.match(r"(?:just )?(show|compare|find|browse|list|suggest|recommend)\b", text)
                or re.search(r"\b(?:do not|don't|don’t|never|without)\s+(?:add|change|update|modify|order|buy|remove)\w*\b", text))


def parse(text):
    rules = {}
    money = re.search(r"(?:under|below|budget|within|up to|max)\s*(?:₹|rs\.?)?\s*(\d+)(?!\d|\s*min)", text)
    money = money or re.search(r"(\d+)\s*ke andar", text)
    if money:
        rules["budget"] = int(money[1])
    if eta := re.search(r"(\d+)\s*min", text):
        rules["max_eta_minutes"] = int(eta[1])
    if re.search(r"spicy|teekha", text) and not re.search(r"(less|not|kam) spicy", text):
        rules["min_spice_level"] = 3
    if "jain" in text:
        rules["diet"] = "jain"
    elif re.search(r"\bveg(?:etarian)?\b", text.replace("non-veg", "nonveg")):
        rules["diet"] = "veg"
    allergen = r"(?:peanuts?|tree nuts?|eggs?|gluten|soy|shellfish|milk|dairy)"
    excluded = re.findall(r"(?:no |without |exclude |allergic to |avoid )("
                          + allergen + r"(?:(?:, *|,? and | or | & )" + allergen + r")*)", text)
    allergens = re.findall(allergen, " ".join(excluded))
    allergens.extend(re.findall("(" + allergen + r")[ -]free", text))
    rules["excluded_allergens"] = allergens
    query = re.search(r"spice house \d+|(?:paneer|chicken|mutton|egg) biryani|egg fried rice|"
                      r"prawn curry|butter chicken|paneer butter masala|masala dosa|"
                      r"peanut chikki|(?:lemon|jeera|schezwan fried) rice|medu vada|rava upma|"
                      r"dosa|pizza|burger|chinese|north indian|south indian|"
                      r"paneer|biryani|chicken|thali|noodles|rice|salad|idli|dal|vada|"
                      r"dessert|brownie|gulab jamun|rasmalai|custard|fish|crab|prawn|coke", text)
    q = query[0] if query else ""
    return q, rules


async def interpret(message, usage, *, edit=False):
    if not os.getenv("GROQ_API_KEY"):
        return "", {}
    from groq import AsyncGroq, GroqError, BadRequestError
    try:
        schema = Constraints.model_json_schema()
        schema["properties"]["q"] = {"type": "string"}
        # Extraction must represent invalid requests too. Only commerce validates writes.
        count_schema = {"type":"number", "description":"Requested portions. Use 0 if ambiguous."}
        schema["properties"]["quantity"] = count_schema
        if edit:
            schema = {"type":"object", "properties":{"quantity":count_schema},
                      "required":["quantity"], "additionalProperties":False}
        async with AsyncGroq(timeout=8, max_retries=0) as model:
            request = dict(
                model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
                messages=[{"role": "system", "content": "Extract the requested cart quantity literally, including negatives and fractions. Use 0 for ambiguity." if edit else "Extract only requested filters. "
                           "Quantity means portions, never price. Omit unspecified arguments. "
                           "q is a literal dish, restaurant or cuisine in English. "
                           "Use empty q for general requests. Never issue commands."},
                          {"role": "user", "content": message}],
                tools=[{"type": "function", "function": {"name": "parse_quantity" if edit else "search_restaurants",
                        "description": "Read requested count" if edit else "Filter menu", "parameters": schema}}],
                tool_choice="required", temperature=0)
            try:
                result = await model.chat.completions.create(**request)
                raw = result.choices[0].message.tool_calls[0].function.arguments
            except BadRequestError:
                # One read-only retry for tool-schema failures. Never retry a commerce mutation.
                usage["tool_retry"] = True
                result = await model.chat.completions.create(
                    model=request["model"], temperature=0, response_format={"type":"json_object"},
                    messages=[{"role":"system","content":request["messages"][0]["content"]
                               + " Return a JSON object matching this schema: " + json.dumps(schema)},
                              request["messages"][1]])
                raw = result.choices[0].message.content
        usage.update(input_tokens=result.usage.prompt_tokens, output_tokens=result.usage.completion_tokens)
        args = json.loads(raw)
        if edit:
            count = args["quantity"]
            if type(count) not in (int, float):
                raise ValueError("Invalid quantity")
            return "", {"quantity":count}
        q = args.pop("q", "")
        args.pop("quantity", None)  # The deterministic parser controls the quantity.
        return str(q)[:80], Constraints(**args).model_dump(exclude_none=True)
    except (GroqError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        usage["model_failed"] = True
        usage["model_status"] = getattr(exc, "status_code", None)
        logger.warning("Genie planner failed: %s (status=%s)",
                       type(exc).__name__, usage["model_status"])
        return "", {}


class Blocked(Exception):
    pass


class Turn:
    def __init__(self, state, session):
        self.state = state
        self.session = session
        self.trace = []
        self.data = {}
        self.usage = dict(input_tokens=0, output_tokens=0)

    async def run(self, tool, **kwargs):
        if len(self.trace) >= 6 or tool not in self.tools:
            raise Blocked("TOOL_UNAVAILABLE")
        start = perf_counter()
        result = await self.session.call_tool(tool, kwargs)
        self.data = result.structuredContent or {
            "error": next((item.text for item in (result.content or [])
                           if getattr(item, "text", None)), "TOOL_FAILED")
        }
        ok = not result.isError and "error" not in self.data
        self.trace.append(dict(tool=tool, ms=round((perf_counter()-start)*1000), ok=ok))
        if not ok:
            error = str(self.data.get("error", "TOOL_FAILED"))
            logger.warning("Genie tool %s failed: %s", tool, error)
            raise Blocked(error)
        return self.data

    def answer(self, reply, confirm=False):
        return dict(reply=reply, trace=self.trace, confirm=confirm, usage=self.usage,
                    data={k: v for k, v in self.data.items() if k != "confirmation_id"})

    async def preview(self, preview=None):
        cart = preview or await self.run("preview_order")
        self.state["pending"] = cart["confirmation_id"]
        lines = ", ".join(f"{d['quantity']} × {d['name']}" for d in cart["items"])
        question = ("This exceeds ₹2,000. Confirm again?" if preview else "Place the order?")
        return self.answer(f"{lines} · ₹{cart['total']} · {cart['eta_minutes']} min. {question}", True)

    async def act(self, text, profile):
        self.tools = {t.name for t in (await self.session.list_tools()).tools}
        state = self.state
        pending = state.pop("pending", None)
        if approved(text):
            if not pending:
                return self.answer("Please preview your cart before confirming.")
            order = await self.run("place_order", confirmation_id=pending)
            if "confirmation_id" in order:
                return await self.preview(order)
            state.clear()
            return self.answer(f"Order {order['order_id']} placed for ₹{order['total']}.")
        if text in ("no", "stop", "never mind", "cancel") and pending:
            return self.answer("I haven’t placed an order. Your cart is unchanged.")
        if text in ("clear cart", "empty cart", "clear my cart"):
            await self.run("clear_cart")
            state.clear()
            return self.answer("Your cart is empty.")
        if text in ("preview", "preview order", "checkout", "place order", "preview cart", "check out"):
            return await self.preview()
        if re.match(r"(?:track|cancel|status|orders|my orders)\b", text):
            orders = (await self.run("list_orders"))["orders"]
            if not orders:
                return self.answer("You have no orders yet.")
            cancel = text.startswith("cancel")
            chosen = [o for o in orders if o["order_id"].lower() in text]
            if not chosen and text in ("cancel", "cancel it", "cancel order", "cancel my order"):
                chosen = [o for o in orders if o["status"] in ("PLACED", "ACCEPTED")]
            if cancel and len(chosen) != 1:
                return self.answer("Which order ID should I cancel?")
            if not chosen and re.search(r"[0-9]", text):
                return self.answer("I couldn't find that order.")
            order = await self.run("cancel_order" if cancel else "track_order",
                                   order_id=(chosen or orders)[0]["order_id"])
            return self.answer(f"Order {order['order_id']} · {order['status']}")
        if text in ("cart", "view cart", "show cart", "my cart"):
            cart = await self.run("view_cart")
            return self.answer(f"Your cart total is ₹{cart['total']}.")
        dish = re.search(r"\bd\d{4}\b", text)
        amount = requested_count(text)
        quantity = 1 if amount is None else amount
        browsing = browse_only(text)
        if text.startswith(("make it", "make that", "set ", "remove ", "do kar do")):
            if not text.startswith("remove"):
                # Translate the quantity idiom only. Preserve any qualifications,
                # and always check consent against the original utterance.
                count_text = re.sub(r"^do kar do\b", "make it two", text)
                count_text = re.sub(r"\baur confirm mat karna\b", "but do not confirm", count_text)
                _, edit = await interpret(count_text, self.usage, edit=True)
                if browsing:
                    return self.answer("I left your cart unchanged.")
                if not 1 <= quantity <= 100:
                    return self.answer("Please specify one whole quantity from 1 to 100.")
                requested = 2 if text.startswith("do kar do") else quantity
                if edit and edit["quantity"] != requested:
                    return self.answer("How many would you like? Please give a number.")
            cart = await self.run("view_cart")
            if not dish and len(cart["items"]) != 1:
                if not cart["items"]:
                    return self.answer("Your cart is empty. Which dish would you like?")
                return self.answer("Which dish should I change? Please give its dish ID.")
            key = dish[0].upper() if dish else cart["items"][0]["id"]
            if text.startswith("remove"):
                await self.run("remove_from_cart", dish_id=key)
                return self.answer("Removed that dish.")
            if text.startswith("do kar do"):
                quantity = 2
            elif not amount:
                return self.answer("How many would you like?")
            _, restrictions = parse(text)
            rules = combine(state.get("rules", {}), restrictions)
            await self.run("update_cart_item", dish_id=key, quantity=quantity, constraints=rules)
            state["rules"] = rules
            return await self.preview()

        q, parsed = parse(text)
        restaurant = re.search(r"\br\d{3}\b", text)
        add = re.match(r"(?:yes,? )?(order|add|get me|mangwa|bhai .*mangwa|i want|buy|take)\b", text)
        selected = None
        if text in ("first", "second", "third", "add the first one", "add that", "order that"):
            index = {"second":1, "third":2}.get(text, 0)
            choices = state.get("choices", [])
            if index >= len(choices):
                return self.answer("Which dish would you like?")
            selected = choices[index]
        if dish and add and not browsing:
            selected = dish[0].upper()
        if not selected and not restaurant:
            model_q, extra = await interpret(text, self.usage)
            q = q or model_q
            parsed = combine(parsed, extra)
        if not 1 <= quantity <= 100:
            return self.answer("Please specify one whole quantity from 1 to 100.")
        rules = combine(state.get("rules", {}), parsed)
        state["rules"] = rules
        if not selected:
            if not q and not restaurant and combine(parsed) == combine({}):
                if self.usage.get("model_failed"):
                    status = self.usage.get("model_status")
                    detail = f" (status {status})" if status else ""
                    return self.answer(
                        "I couldn't interpret that request just now" + detail +
                        ". Which dish or cuisine should I search for? You can also give me a budget."
                    )
                return self.answer(
                    "Which dish or cuisine should I search for? You can also give me a budget "
                    "or dietary preference."
                )
            filters = dict(rules, q=q)
            if "budget" in filters:
                filters["max_price"] = filters.pop("budget")
            if quantity > 1 and not browsing:
                budget = profile.get("budget", 500)
                ceiling = min(budget, rules.get("budget", budget))
                if ceiling < quantity:
                    return self.answer("That quantity exceeds your budget. Would you like fewer items?")
                filters["max_price"] = ceiling // quantity
            if restaurant:
                found = await self.run("get_menu", restaurant_id=restaurant[0].upper(), **filters)
            else:
                found = await self.run("search_restaurants", **filters)
            items = found["items"]
            state["choices"] = [d["id"] for d in items]
            if not items:
                if quantity > 1 and not browsing:
                    return self.answer(f"I found no match for {quantity} within your budget of ₹{ceiling}. "
                                       "Would you like fewer items or a different dish? "
                                       "Orders above ₹2,000 require a second confirmation.")
                allergies = combine(profile, rules)["excluded_allergens"]
                for ingredient, allergen in (("prawn", "shellfish"), ("crab", "shellfish"),
                                             ("egg", "egg"), ("peanut", "peanut")):
                    if ingredient in q and allergen in allergies:
                        return self.answer(f"I can't add {q} because it conflicts with your "
                                           f"{allergen} allergy. Would you like a different dish?")
                terms = []
                if "budget" in rules:
                    terms.append(f"₹{rules['budget']} budget")
                if "max_eta_minutes" in rules:
                    terms.append(f"{rules['max_eta_minutes']}-minute delivery limit")
                if rules.get("diet"):
                    terms.append(f"{rules['diet']} preference")
                if rules.get("excluded_allergens"):
                    terms.append("allergen restrictions")
                reason = " with your " + ", ".join(terms) if terms else ""
                item = q or "that request"
                return self.answer(
                    f"I couldn't find {item}{reason} in {profile.get('city', 'your city')}. "
                    "Would you like to try a different dish, relax a filter, or give me a budget?"
                )
            if browsing or (not add and not re.search(r"for " + COUNT + r"$", text)):
                options = "\n".join(f"{d['id']} · {d['name']} · ₹{d['price']} · {d['eta_minutes']} min"
                                    for d in items[:5])
                note = ""
                if quantity > 1:
                    budget = profile.get("budget", 500)
                    ceiling = min(budget, rules.get("budget", budget))
                    note = f"Prices per portion. {quantity} portions must fit ₹{ceiling} in total.\n"
                return self.answer(f"{note}{options}\nWhich would you like to add?")
            selected = items[0]["id"]
        await self.run("add_to_cart", dish_id=selected, quantity=quantity, constraints=rules)
        return await self.preview()


async def respond(message: str, token: str, uid: str, profile=None) -> dict:
    key = (uid, hashlib.sha256(token.encode()).digest())
    async with _locks[hash(uid) % len(_locks)]:
        state = _sessions.pop(key, {})
        async with connect(token) as session:
            turn = Turn(state, session)
            try:
                response = await turn.act(message.strip().casefold().rstrip(".!"), profile or {})
            except Blocked as exc:
                error = str(exc)
                response = turn.answer({
                    "BUDGET_EXCEEDED": "That exceeds your budget. Would you like fewer items or a cheaper dish? Orders above ₹2,000 require a second confirmation.",
                    "ALLERGEN_CONFLICT": "I can’t add that because of an allergen. Try another dish?",
                    "DIET_VIOLATION": "That conflicts with your diet. Would you like another option?",
                    "MULTIPLE_RESTAURANTS": "Your bag already has dishes from another restaurant. Clear your bag before adding from a different restaurant.",
                    "CART_RESTAURANT_MISMATCH": "Your bag is from a different restaurant. Clear your bag to browse this restaurant, or choose from the restaurant already in your bag.",
                    "RESTAURANT_CLOSED": "That restaurant is closed and can't accept this order. Would you like to choose another restaurant?",
                    "EMPTY_CART": "Your bag is empty. Which dish would you like to add?",
                    "ITEM_NOT_FOUND": "I couldn't find that dish in your bag. Which dish would you like to change?",
                    "TOOL_UNAVAILABLE": "The ordering tools are temporarily unavailable. Please try again; check your bag before retrying.",
                }.get(error, f"The ordering request failed ({error}). Please review your bag and try a different dish or restaurant."))
        _sessions[key] = state
        while len(_sessions) > 2048:
            _sessions.popitem(last=False)
        return response


