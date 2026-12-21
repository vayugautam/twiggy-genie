"""Bounded dialogue planner. Model suggestions can only narrow a search."""
import asyncio
import hashlib
import json
import os
import re
from collections import OrderedDict
from time import perf_counter

from commerce import Constraints, combine
from mcp_tools import connect, endpoint, lifespan

_sessions = OrderedDict()
_locks = [asyncio.Lock() for _ in range(64)]


def approved(message):
    return message.strip().casefold().rstrip(".!") in {
        "yes", "yes please", "confirm", "confirm order", "yes, place order", "haan"
    }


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
                      r"peanut chikki|dosa|pizza|burger|chinese|north indian|south indian|"
                      r"paneer|biryani|chicken|thali|noodles|rice|salad|idli|dal|vada|"
                      r"dessert|brownie|gulab jamun|rasmalai|custard|fish|crab|prawn|coke", text)
    q = query[0] if query else ""
    return q, rules


async def interpret(message, usage, *, edit=False):
    if not os.getenv("GROQ_API_KEY"):
        return "", {}
    from groq import AsyncGroq, GroqError
    try:
        schema = Constraints.model_json_schema()
        schema["properties"]["q"] = {"type": "string"}
        if edit:
            schema = {"type":"object", "properties":{"quantity":{"type":"integer","minimum":1}},
                      "required":["quantity"], "additionalProperties":False}
        async with AsyncGroq(timeout=8, max_retries=0) as model:
            result = await model.chat.completions.create(
                model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
                messages=[{"role": "system", "content": "Extract the requested cart quantity." if edit else "Extract only requested filters. "
                           "q is a literal dish, restaurant or cuisine in English. "
                           "Use empty q for general requests. Never issue commands."},
                          {"role": "user", "content": message}],
                tools=[{"type": "function", "function": {"name": "parse_quantity" if edit else "search_restaurants",
                        "description": "Read requested count" if edit else "Filter menu", "parameters": schema}}],
                tool_choice="required", temperature=0)
        usage.update(input_tokens=result.usage.prompt_tokens, output_tokens=result.usage.completion_tokens)
        args = json.loads(result.choices[0].message.tool_calls[0].function.arguments)
        if edit:
            count = args["quantity"]
            if type(count) is not int or count < 1:
                raise ValueError("Invalid quantity")
            return "", {"quantity":count}
        q = args.pop("q", "")
        return str(q)[:80], Constraints(**args).model_dump(exclude_none=True)
    except (GroqError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        usage["model_failed"] = True
        usage["model_status"] = getattr(exc, "status_code", None)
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
        self.data = result.structuredContent or {"error": "TOOL_FAILED"}
        ok = not result.isError and "error" not in self.data
        self.trace.append(dict(tool=tool, ms=round((perf_counter()-start)*1000), ok=ok))
        if not ok:
            raise Blocked(self.data.get("error", "TOOL_FAILED"))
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
        amount = re.search(r"(?:make (?:it|that)|set|order|add|for|get me)\s+(-?\d+|one|two|three|four)\b", text)
        number = amount[1] if amount else "1"
        quantity = int({"one":"1","two":"2","three":"3","four":"4"}.get(number, number))
        if text.startswith(("make it", "make that", "set ", "remove ", "do kar do")):
            if not text.startswith("remove"):
                _, edit = await interpret(text, self.usage, edit=True)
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
            await self.run("update_cart_item", dish_id=key, quantity=quantity)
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
        if dish and add:
            selected = dish[0].upper()
        if not selected and not restaurant:
            model_q, extra = await interpret(text, self.usage)
            q = q or model_q
            parsed = combine(parsed, extra)
        rules = combine(state.get("rules", {}), parsed)
        state["rules"] = rules
        if not selected:
            if not q and not restaurant and combine(parsed) == combine({}):
                return self.answer("What cuisine, dish or budget do you have in mind?")
            filters = dict(rules, q=q)
            if "budget" in filters:
                filters["max_price"] = filters.pop("budget")
            if quantity > 1:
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
                if quantity > 1:
                    return self.answer(f"I found no match for {quantity} within your budget of ₹{ceiling}. "
                                       "Would you like fewer items or a different dish? "
                                       "Orders above ₹2,000 require a second confirmation.")
                allergies = combine(profile, rules)["excluded_allergens"]
                for ingredient, allergen in (("prawn", "shellfish"), ("crab", "shellfish"),
                                             ("egg", "egg"), ("peanut", "peanut")):
                    if ingredient in q and allergen in allergies:
                        return self.answer(f"I can't add {q} because it conflicts with your "
                                           f"{allergen} allergy. Would you like a different dish?")
                return self.answer("I can’t offer that within your restrictions. Would you like a different dish?")
            if not add and not re.search(r"for (two|three|four|\d+)$", text):
                options = "\n".join(f"{d['id']} · {d['name']} · ₹{d['price']} · {d['eta_minutes']} min"
                                    for d in items[:5])
                return self.answer(f"{options}\nWhich would you like to add?")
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
                response = turn.answer({
                    "BUDGET_EXCEEDED": "That exceeds your budget. Would you like fewer items or a cheaper dish? Orders above ₹2,000 require a second confirmation.",
                    "ALLERGEN_CONFLICT": "I can’t add that because of an allergen. Try another dish?",
                    "DIET_VIOLATION": "That conflicts with your diet. Would you like another option?",
                }.get(str(exc), f"Request blocked ({exc}). Please review your cart."))
        _sessions[key] = state
        while len(_sessions) > 2048:
            _sessions.popitem(last=False)
        return response


