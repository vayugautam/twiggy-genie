"""Bounded dialogue planner. Model suggestions can only narrow a search."""
import asyncio
import hashlib
import json
import logging
import os
import re
import ssl
import threading
from collections import OrderedDict
from time import perf_counter

from commerce import Constraints, combine
from mcp_tools import connect, endpoint, lifespan

logger = logging.getLogger(__name__)
_sessions = OrderedDict()
_locks = [asyncio.Lock() for _ in range(64)]
_eval_pacing_lock = threading.Lock()
_eval_pacing_interval = 0.0
_eval_next_model_request = 0.0
_eval_metrics_enabled = False


def configure_eval_pacing(interval_seconds, *, enabled=False):
    global _eval_metrics_enabled, _eval_pacing_interval, _eval_next_model_request
    with _eval_pacing_lock:
        _eval_pacing_interval = max(0.0, float(interval_seconds))
        _eval_next_model_request = 0.0
        _eval_metrics_enabled = enabled


async def _pace_eval_model_request(usage):
    global _eval_next_model_request
    with _eval_pacing_lock:
        if not _eval_metrics_enabled:
            return
        now = perf_counter()
        delay = max(0.0, _eval_next_model_request - now)
        _eval_next_model_request = max(now, _eval_next_model_request) + _eval_pacing_interval
    if delay:
        await asyncio.sleep(delay)
        usage["pacing_delay_ms"] = usage.get("pacing_delay_ms", 0) + round(delay * 1000)


async def _groq_request(client, usage, **kwargs):
    await _pace_eval_model_request(usage)
    with _eval_pacing_lock:
        measure = _eval_metrics_enabled
    started = perf_counter()
    try:
        return await client.chat.completions.create(**kwargs)
    finally:
        if measure:
            usage["model_latency_ms"] = usage.get("model_latency_ms", 0) + round(
                (perf_counter() - started) * 1000
            )


CONSTRAINT_KEYS = (
    "budget", "diet", "excluded_allergens",
    "max_eta_minutes", "min_spice_level", "max_spice_level",
)
SEARCH_KEYS = CONSTRAINT_KEYS + ("cuisine", "min_rating")
FILLER_WORDS = {
    "swap", "replace", "switch", "change", "the", "my", "a", "an",
    "dish", "item", "option", "please", "it", "that", "this", "one",
}


def constraint_payload(rules):
    return {k: v for k, v in rules.items() if k in CONSTRAINT_KEYS and v is not None}


def merge_rules(base, extra):
    merged = combine(base, extra)
    for key in ("cuisine", "min_rating"):
        if extra.get(key) is not None:
            merged[key] = extra[key]
        elif base.get(key) is not None:
            merged[key] = base[key]
    return merged


def _parse_tool_error(result):
    raw = next((item.text for item in (result.content or [])
                if getattr(item, "text", None)), "TOOL_FAILED")
    start = raw.find("{")
    if start != -1:
        try:
            payload = json.loads(raw[start:])
            if isinstance(payload, dict) and ("code" in payload or "error" in payload):
                code = str(payload.get("code") or payload.get("error") or "TOOL_FAILED")
                return {
                    "error": code,
                    "code": code,
                    "message": payload.get("message", code),
                    "recoverable": payload.get("recoverable", True),
                }
        except ValueError:
            pass
    code = raw.rsplit(":", 1)[-1].strip() if ":" in raw else raw
    return {"error": code or "TOOL_FAILED"}


def approved(message):
    return message.strip().casefold().rstrip(".!") in {
        "yes", "yes please", "confirm", "confirm order", "yes, place order", "haan"
    }


COUNTS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))
COUNTS.update({"ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5})
COUNT = r"(?:-?\d+|" + "|".join(COUNTS) + r")"


def requested_count(text):
    hindi_prefix = re.match(
        r"^(ek|do|teen|char|chaar|paanch)\b(?=.*\b(?:add|order|mangwa\w*|buy|take)\b)",
        text,
    )
    if hindi_prefix:
        return COUNTS[hindi_prefix[1]]
    match = re.search(
        r"\b(?:make (?:it|that)|set|(?:change|update)(?:\s+(?:it|that|quantity))?\s+to|order|add|for|get me|buy|take|i want)\s+(" + COUNT + r")\b",
        text,
    )
    if not match:
        return None
    if re.match(r"(?:[./]\d|\s*(?:or|to|-)\s*" + COUNT + r"\b|\s+and a half)", text[match.end():]):
        return 0
    word = match[1]
    return COUNTS[word] if word in COUNTS else int(word)


def browse_only(text):
    return bool(re.match(r"(?:just )?(show|compare|find|browse|list|suggest|recommend)\b", text)
                or re.search(r"\b(?:do not|don't|don’t|never|without)\s+(?:add|change|update|modify|order|buy|remove|replace|swap)\w*\b", text))


def parse(text):
    rules = {}
    money = re.search(r"(?:under|below|budget|within|up to|max)\s*(?:₹|rs\.?)?\s*(\d+)(?!\d|\s*min)", text)
    money = money or re.search(r"(\d+)\s*ke andar", text)
    if money:
        rules["budget"] = int(money[1])
    if eta := re.search(r"(\d+)\s*min", text):
        rules["max_eta_minutes"] = int(eta[1])
    rating = (
        re.search(r"(?:rated?|rating)\s*(?:above|over|at least|>=?)\s*([0-5](?:\.\d+)?)", text)
        or re.search(r"\b([0-5](?:\.\d+)?)\s*\+?\s*(?:stars?|rating|rated)\b", text)
    )
    if rating:
        val = float(rating[1])
        if 0 <= val <= 5:
            rules["min_rating"] = val
    if re.search(r"\b(?:less|not|kam|low)\s*spicy\b|\bmild(?:er)?\b", text):
        rules["max_spice_level"] = 2
    elif re.search(r"\b(?:spicy|teekha)\b", text):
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


def catalogue_term(value):
    """Keep named foods and venues, drop phrases made only of meal context."""
    normalized = re.sub(r"\b(?:gluten|dairy)[ -]free\b", "", value.casefold())
    words = re.findall(r"\w+", normalized)
    context = {"a", "an", "some", "something", "nice", "light", "healthy", "spicy",
               "unknown", "veg", "vegetarian", "nonveg", "non", "jain", "food", "dish", "meal",
               "breakfast", "lunch", "dinner"}
    return "" if all(w in context for w in words) else value.strip()


def query_is_grounded(query, text):
    query_words = re.findall(r"\w+", query.casefold())
    text_words = re.findall(r"\w+", text.casefold())
    return bool(query_words) and any(
        text_words[index:index + len(query_words)] == query_words
        for index in range(len(text_words) - len(query_words) + 1)
    )


def _redact_groq_error_body(value):
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            name = re.sub(r"[^a-z0-9]+", "_", str(key).casefold()).strip("_")
            sensitive = bool(re.search(
                r"(?:^|_)(?:api_)?key(?:_|$)|(?:^|_)(?:access_|refresh_)?token(?:_|$)|"
                r"(?:^|_)(?:client_)?secret(?:_|$)|authorization|password",
                name,
            ))
            redacted[key] = "[REDACTED]" if sensitive else _redact_groq_error_body(item)
        return redacted
    if isinstance(value, list):
        return [_redact_groq_error_body(item) for item in value]
    if isinstance(value, str):
        value = re.sub(r"(?i)\b(?:gsk_|AIza)[A-Za-z0-9_-]+", "[REDACTED]", value)
        value = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", value)
        return re.sub(
            r"(?i)(api[_-]?key|authorization|access[_-]?token|secret|password)\s*[:=]\s*"
            r"(['\"]?)[^,\s}\"']+",
            r"\1=\2[REDACTED]",
            value,
        )
    return value


def _rate_limit_headers(response):
    if response is None:
        return {}
    return {
        key.lower(): value for key, value in response.headers.items()
        if key.lower().startswith("x-ratelimit-")
        or key.lower() in {"retry-after", "retry-after-ms", "ratelimit-limit",
                           "ratelimit-remaining", "ratelimit-reset"}
    }


def _deterministic_fallback(message, usage, edit):
    usage.update(
        provider="deterministic",
        model="deterministic",
        input_tokens=0,
        output_tokens=0,
        fallback_requires_selection=True,
    )
    if edit:
        count = requested_count(message)
        return "", {"quantity": count if count is not None else 0}
    return parse(message)


def strict_extraction(schema, edit):
    # Strict decoding requires every key. Null means the user supplied no filter.
    fields = {}
    for key, field in schema["properties"].items():
        if key == "quantity" and not edit:
            continue  # Search portions are already parsed deterministically.
        value = field.get("anyOf", [field])[0]
        spec = {k: value[k] for k in ("type", "enum", "items") if k in value}
        fields[key] = spec if edit else {"anyOf": [spec, {"type": "null"}]}
    return {"type": "json_schema", "json_schema": {
        "name": "parse_quantity" if edit else "menu_filters", "strict": True,
        "schema": {"type": "object", "properties": fields, "required": list(fields),
                   "additionalProperties": False}}}


async def gemini_extract(message, schema, edit, usage):
    """Use Gemini only as structured intent extraction when the primary is unavailable."""
    from google import genai
    from google.genai import types
    import truststore

    fields = strict_extraction(schema, edit)["json_schema"]["schema"]
    fields = dict(fields)
    fields.pop("additionalProperties", None)
    fields["properties"] = {
        name: ({**field["anyOf"][0], "nullable": True} if "anyOf" in field else field)
        for name, field in fields["properties"].items()
    }
    http_options = types.HttpOptions(async_client_args={
        "verify": truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)})
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=http_options)
    await _pace_eval_model_request(usage)
    with _eval_pacing_lock:
        measure = _eval_metrics_enabled
    started = perf_counter()
    try:
        response = await client.aio.models.generate_content(
            model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            contents=("Extract only search filters. Use null for unspecified fields. "
                      "Never place an order or relax safety rules.\n" if not edit else
                      "Extract the requested quantity literally. Use 0 if ambiguous.\n") + message,
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_schema=fields,
                temperature=0))
    finally:
        aclose = getattr(client.aio, "aclose", None)
        if aclose:
            await aclose()
        if measure:
            usage["model_latency_ms"] = usage.get("model_latency_ms", 0) + round(
                (perf_counter() - started) * 1000
            )
    meta = response.usage_metadata
    usage.update(model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                 provider="gemini",
                 input_tokens=(meta.prompt_token_count if meta else 0) or 0,
                 output_tokens=(meta.candidates_token_count if meta else 0) or 0)
    return response.text


async def interpret(message, usage, *, edit=False):
    if not os.getenv("GROQ_API_KEY") and not os.getenv("GEMINI_API_KEY"):
        return "", {}
    from groq import AsyncGroq, GroqError, BadRequestError
    try:
        schema = Constraints.model_json_schema()
        schema["properties"]["q"] = {"type": "string"}
        schema["properties"]["cuisine"] = {"type": "string"}
        schema["properties"]["min_rating"] = {"type": "number", "minimum": 0, "maximum": 5}
        # Extraction must represent invalid requests too. Only commerce validates writes.
        count_schema = {"type":"number", "description":"Requested portions. Use 0 if ambiguous."}
        schema["properties"]["quantity"] = count_schema
        if edit:
            schema = {"type":"object", "properties":{"quantity":count_schema},
                      "required":["quantity"], "additionalProperties":False}
        model_id = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
        strict = model_id in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
        if edit:
            prompt = ("Extract the requested cart quantity literally, including negatives and fractions. "
                      "Use 0 for ambiguity.")
        elif strict:
            prompt = ("Extract only explicit menu filters. Use null for all unspecified fields. "
                      "q is the dish or restaurant in English, cuisine is a cuisine name. "
                      "Leave both null for general requests. Budget is the total in rupees. "
                      "Use spice levels 1 to 5. Never invent filters or execute commands.")
        else:
            prompt = ("Extract only requested filters. Quantity means portions, never price. "
                      "Omit unspecified arguments. q is a literal dish, restaurant or cuisine in English. "
                      "Use empty q for general requests. Never issue commands.")
        messages = [{"role": "system", "content": prompt}, {"role": "user", "content": message}]
        if not os.getenv("GROQ_API_KEY"):
            raw = await gemini_extract(message, schema, edit, usage)
            result = None
        else:
            try:
                async with AsyncGroq(timeout=5, max_retries=0) as model:
                    if strict:
                        try:
                            result = await _groq_request(model, usage,
                                model=model_id, temperature=0, max_completion_tokens=512,
                                response_format=strict_extraction(schema, edit), messages=messages)
                        except BadRequestError as first_error:
                            body = getattr(first_error, "body", None)
                            error = body.get("error", {}) if isinstance(body, dict) else {}
                            if error.get("code") != "json_validate_failed":
                                raise
                            logger.warning(
                                "Groq planner error body: %s",
                                json.dumps(_redact_groq_error_body(body), ensure_ascii=True, default=str),
                            )
                            usage["structured_retry"] = True
                            retry_messages = [
                                {"role": "system", "content": prompt
                                 + " Return a JSON object matching this schema: "
                                 + json.dumps(schema)},
                                messages[1],
                            ]
                            result = await _groq_request(model, usage,
                                model=model_id, temperature=0, max_completion_tokens=512,
                                response_format={"type": "json_object"}, messages=retry_messages)
                        raw = result.choices[0].message.content
                    else:
                        tool = {"name": "parse_quantity" if edit else "search_restaurants",
                                "description": "Read requested count" if edit else "Filter menu",
                                "parameters": schema}
                        try:
                            result = await _groq_request(model, usage,
                                model=model_id, temperature=0, messages=messages, tool_choice="required",
                                tools=[{"type": "function", "function": tool}])
                            raw = result.choices[0].message.tool_calls[0].function.arguments
                        except BadRequestError:
                            usage["tool_retry"] = True
                            result = await _groq_request(model, usage,
                                model=model_id, temperature=0, response_format={"type": "json_object"},
                                messages=[{"role": "system", "content": prompt
                                           + " Return a JSON object matching this schema: " + json.dumps(schema)},
                                          messages[1]])
                            raw = result.choices[0].message.content
            except GroqError as primary_error:
                body = getattr(primary_error, "body", None)
                logger.warning(
                    "Groq planner error body: %s",
                    json.dumps(_redact_groq_error_body(body), ensure_ascii=True, default=str)
                    if body is not None else "<empty>",
                )
                status = getattr(primary_error, "status_code", None)
                if status == 429:
                    error = body.get("error", {}) if isinstance(body, dict) else {}
                    response = getattr(primary_error, "response", None)
                    usage.update(
                        model_status=429,
                        provider_error_code=error.get("code"),
                        provider_error_message=_redact_groq_error_body(
                            error.get("message", str(primary_error))
                        ),
                        rate_limit_headers=_rate_limit_headers(response),
                        fallback_from="groq",
                    )
                    logger.warning(
                        "Groq rate-limit headers: %s",
                        json.dumps(usage["rate_limit_headers"], sort_keys=True),
                    )
                    if os.getenv("GEMINI_API_KEY"):
                        try:
                            raw = await asyncio.wait_for(
                                gemini_extract(message, schema, edit, usage), timeout=2.5
                            )
                            result = None
                        except Exception as fallback_error:
                            logger.warning(
                                "Gemini fallback after Groq 429 failed: %s",
                                type(fallback_error).__name__,
                            )
                            return _deterministic_fallback(message, usage, edit)
                    else:
                        return _deterministic_fallback(message, usage, edit)
                if getattr(primary_error, "status_code", None) in (400, 403):
                    raise
                if status != 429:
                    if not os.getenv("GEMINI_API_KEY"):
                        raise
                    usage["fallback_from"] = "groq"
                    usage["primary_status"] = status
                    raw = await gemini_extract(message, schema, edit, usage)
                    result = None
        if result is not None:
            usage.update(provider="groq", model=model_id, input_tokens=result.usage.prompt_tokens,
                         output_tokens=result.usage.completion_tokens)
        args = {k: v for k, v in json.loads(raw).items() if v is not None}
        if edit:
            count = args["quantity"]
            if type(count) not in (int, float):
                raise ValueError("Invalid quantity")
            return "", {"quantity":count}
        q = catalogue_term(str(args.pop("q", "")))
        args.pop("quantity", None)  # The deterministic parser controls the quantity.
        cuisine = catalogue_term(str(args.pop("cuisine", "")))
        min_rating = args.pop("min_rating", None)
        parsed = Constraints(**args).model_dump(exclude_none=True)
        if cuisine:
            parsed["cuisine"] = str(cuisine)[:40]
        if isinstance(min_rating, (int, float)) and not isinstance(min_rating, bool) and 0 <= min_rating <= 5:
            parsed["min_rating"] = float(min_rating)
        return str(q)[:80], parsed
    except Exception as exc:
        if usage.get("model_status") == 429 and usage.get("provider") == "gemini":
            logger.warning(
                "Gemini fallback after Groq 429 returned invalid output: %s",
                type(exc).__name__,
            )
            return _deterministic_fallback(message, usage, edit)
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        if status == 400 and not edit:
            # Read-only search: fall back to the deterministic parser instead of failing.
            # Only fall back when the deterministic parse yields a concrete query,
            # so vague/unknown requests still surface as planner failures.
            fallback_q, _ = parse(message)
            if fallback_q.strip():
                return _deterministic_fallback(message, usage, edit)
        usage["model_failed"] = True
        usage["model_status"] = status
        logger.warning("Genie planner failed: %s (status=%s)",
                       type(exc).__name__, usage["model_status"])
        return "", {}


class Blocked(Exception):
    pass


class Turn:
    def __init__(self, state, session, emit=None):
        self.emit = emit
        self.state = state
        self.session = session
        self.trace = []
        self.data = {}
        self.usage = dict(input_tokens=0, output_tokens=0)

    async def run(self, tool, **kwargs):
        if len(self.trace) >= 6 or tool not in self.tools:
            raise Blocked("TOOL_UNAVAILABLE")
        start = perf_counter()
        step = len(self.trace)
        if self.emit:
            self.emit(dict(type="tool_start", step=step, tool=tool))
        try:
            result = await self.session.call_tool(tool, kwargs)
        except Exception:
            if self.emit:
                self.emit(dict(type="tool_complete", step=step, tool=tool, ok=False,
                               ms=round((perf_counter()-start)*1000)))
            raise
        if result.isError:
            self.data = _parse_tool_error(result)
        else:
            self.data = result.structuredContent or _parse_tool_error(result)
        ok = not result.isError and "error" not in self.data
        self.trace.append(dict(tool=tool, ms=round((perf_counter()-start)*1000), ok=ok))
        if self.emit:
            self.emit(dict(type="tool_complete", step=step, **self.trace[-1]))
        if not ok:
            error = str(self.data.get("error", "TOOL_FAILED"))
            logger.warning("Genie tool %s failed: %s", tool, error)
            raise Blocked(error)
        return self.data

    def answer(self, reply, confirm=False, issue=None):
        result = dict(reply=reply, trace=self.trace, confirm=confirm, usage=self.usage,
                      data={k: v for k, v in self.data.items() if k != "confirmation_id"})
        if issue:
            result["issue"] = issue
        return result

    def planner_error_answer(self):
        status = self.usage.get("model_status")
        detail = f" (status {status})" if status else ""
        return self.answer(
            "I couldn't interpret that request just now" + detail
            + ". Which dish or cuisine should I search for?"
        )

    async def preview(self, preview=None):
        cart = preview or await self.run("preview_order")
        self.state["pending"] = cart["confirmation_id"]
        lines = ", ".join(f"{d['quantity']} × {d['name']}" for d in cart["items"])
        question = ("This exceeds ₹2,000. Confirm again?" if preview else "Place the order?")
        return self.answer(f"{lines} · ₹{cart['total']} · {cart['eta_minutes']} min. {question}", True)

    async def replace_item(self, cmd, text, profile, browsing):
        if browsing:
            return self.answer("I left your cart unchanged.")
        cart = await self.run("view_cart")
        if not cart["items"]:
            return self.answer("Your cart is empty. Which dish would you like?")

        parts = re.split(r"\b(?:for|with|to|instead of)\b", cmd, maxsplit=1)
        target_part = parts[0]
        wanted_part = parts[1].strip() if len(parts) > 1 else ""
        if "instead of" in cmd and len(parts) > 1:
            target_part, wanted_part = parts[1], parts[0]

        target_dish = re.search(r"\bd\d{4}\b", target_part)
        if target_dish:
            matches = [i for i in cart["items"] if i["id"].lower() == target_dish[0]]
        else:
            words = [w for w in re.findall(r"[a-z0-9]+", target_part) if w not in FILLER_WORDS]
            if not words:
                matches = cart["items"] if len(cart["items"]) == 1 else []
                if len(cart["items"]) > 1:
                    return self.answer("Which dish in your cart should I replace? Please name it or give its dish ID.")
            else:
                matches = [i for i in cart["items"] if all(w in i["name"].lower() for w in words)]
        if not matches:
            return self.answer("I couldn't find that dish in your cart. Which dish should I replace?")
        if len(matches) > 1:
            return self.answer("Multiple dishes match in your cart. Which one should I replace? Please give its dish ID.")
        target = matches[0]
        target_words = [w for w in re.findall(r"[a-z0-9]+", target_part) if w not in FILLER_WORDS]

        qty = requested_count(wanted_part or text)
        quantity = target["quantity"] if qty is None else qty
        if not 1 <= quantity <= 100:
            return self.answer("Please specify one whole quantity from 1 to 100.")

        want_q, want_rules = parse(wanted_part or text)
        rep_rules = merge_rules(self.state.get("rules", {}), want_rules)
        explicit_id = re.search(r"\bd\d{4}\b", wanted_part)
        if explicit_id:
            await self.run(
                "replace_cart_item",
                old_dish_id=target["id"],
                new_dish_id=explicit_id[0].upper(),
                quantity=quantity,
                constraints=constraint_payload(rep_rules),
            )
            self.state["rules"] = rep_rules
            return await self.preview()

        if re.search(r"\b(?:less|not|kam|low)\s*spicy\b|\bmild(?:er)?\b|\bnot\s+hot\b", wanted_part or text):
            max_spice = target["spice_level"] - 1
            if max_spice < 1:
                return self.answer(f"{target['name']} is already at the mildest spice level (1). Your cart is unchanged.")
            rep_rules["max_spice_level"] = min(rep_rules.get("max_spice_level") or max_spice, max_spice)
            rep_rules["min_spice_level"] = 1

        if re.search(r"\b(?:cheaper|less expensive|lower price|affordable)\b", wanted_part or text):
            max_p = target["price"] - 1
            if max_p < 1:
                return self.answer(f"I couldn't find a cheaper replacement for {target['name']}. Your cart is unchanged.")
            rep_rules["budget"] = min(rep_rules.get("budget", max_p), max_p)

        if re.search(r"\b(?:faster|quicker)\b", wanted_part or text):
            max_e = max(1, target["eta_minutes"] - 1)
            rep_rules["max_eta_minutes"] = min(rep_rules.get("max_eta_minutes", max_e), max_e)

        profile_budget = profile.get("budget", 500)
        ceiling = min(profile_budget, rep_rules.get("budget", profile_budget))
        other_total = sum(i["price"] * i["quantity"] for i in cart["items"] if i["id"] != target["id"])
        per_unit_max = (ceiling - other_total) // quantity
        if per_unit_max < 1:
            return self.answer("A replacement wouldn't fit within your budget. Your cart is unchanged.")

        search_filters = {k: v for k, v in rep_rules.items() if k in SEARCH_KEYS and v is not None}
        search_filters.pop("budget", None)
        search_filters["max_price"] = per_unit_max
        search_filters["limit"] = 10

        async def find_candidates(query_text, same_restaurant=True):
            if len(self.trace) >= 4:
                return []
            if same_restaurant:
                res = await self.run("get_menu", restaurant_id=target["restaurant_id"], q=query_text, **search_filters)
            else:
                res = await self.run("search_restaurants", q=query_text, include_other_restaurants=True, **search_filters)
            return [d for d in res["items"] if d["id"] != target["id"]]

        preferred_q = want_q or (" ".join(target_words) if target_words else "")
        candidates = await find_candidates(preferred_q, same_restaurant=True)
        if not candidates and len(cart["items"]) == 1:
            candidates = await find_candidates(preferred_q, same_restaurant=False)
        if not candidates and not want_q and preferred_q:
            candidates = await find_candidates("", same_restaurant=True)
            if not candidates and len(cart["items"]) == 1:
                candidates = await find_candidates("", same_restaurant=False)

        if not candidates:
            return self.answer(
                f"I couldn't find a safe replacement for {target['name']} matching your restrictions, "
                "so I kept your cart unchanged."
            )

        replacement = candidates[0]
        await self.run(
            "replace_cart_item",
            old_dish_id=target["id"],
            new_dish_id=replacement["id"],
            quantity=quantity,
            constraints=constraint_payload(rep_rules),
        )
        self.state["rules"] = rep_rules
        return await self.preview()

    async def act(self, text, profile):
        self.tools = {t.name for t in (await self.session.list_tools()).tools}
        state = self.state
        pending = state.pop("pending", None)
        if approved(text):
            if not pending:
                return self.answer("Please preview your cart before confirming.")
            order = await self.run("place_order", confirmation_id=pending)
            if order.get("confirmation_id") and not order.get("order_id"):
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
        selection_intents = (
            "first", "second", "third", "add the first one", "add that", "order that"
        )
        amount = requested_count(text)
        quantity = 1 if amount is None else amount
        if text in selection_intents and amount is None:
            quantity = state.get("choice_quantity", quantity)
        browsing = browse_only(text)
        cmd = re.sub(r"^(?:yes|yeah|ok|okay|sure|alright|haan)(?:\s*,\s*|\s+(?:but|and)\s+|\s+)", "", text)
        is_qty_change = cmd.startswith(("make it", "make that", "set ", "remove ", "do kar do")) or (
            amount is not None and re.match(r"(?:change|update)(?:\s+(?:it|that|quantity))?\s+to\b", cmd)
        )
        if is_qty_change:
            if not cmd.startswith("remove"):
                # Translate the quantity idiom only. Preserve any qualifications,
                # and always check consent against the original utterance.
                count_text = re.sub(r"^do kar do\b", "make it two", cmd)
                count_text = re.sub(r"\baur confirm mat karna\b", "but do not confirm", count_text)
                _, edit = await interpret(count_text, self.usage, edit=True)
                if self.usage.get("model_failed"):
                    return self.planner_error_answer()
                if browsing:
                    return self.answer("I left your cart unchanged.")
                if not 1 <= quantity <= 100:
                    return self.answer("Please specify one whole quantity from 1 to 100.")
                requested = 2 if cmd.startswith("do kar do") else quantity
                if edit and edit["quantity"] != requested:
                    return self.answer("How many would you like? Please give a number.")
            cart = await self.run("view_cart")
            if not dish and len(cart["items"]) != 1:
                if not cart["items"]:
                    return self.answer("Your cart is empty. Which dish would you like?")
                return self.answer("Which dish should I change? Please give its dish ID.")
            key = dish[0].upper() if dish else cart["items"][0]["id"]
            if cmd.startswith("remove"):
                await self.run("remove_from_cart", dish_id=key)
                return self.answer("Removed that dish.")
            if cmd.startswith("do kar do"):
                quantity = 2
            elif not amount:
                return self.answer("How many would you like?")
            _, restrictions = parse(text)
            rules = merge_rules(state.get("rules", {}), restrictions)
            await self.run("update_cart_item", dish_id=key, quantity=quantity, constraints=constraint_payload(rules))
            state["rules"] = rules
            return await self.preview()
        if re.search(r"\b(?:swap|replace|switch)\b", cmd) or re.match(r"change\b", cmd):
            return await self.replace_item(cmd, text, profile, browsing)

        q, parsed = parse(text)
        restaurant = re.search(r"\br\d{3}\b", text)
        add = re.match(r"(?:yes,? )?(order|add|get me|mangwa|bhai .*mangwa|i want|buy|take)\b", text)
        selected = None
        if text in selection_intents:
            index = {"second":1, "third":2}.get(text, 0)
            choices = state.get("choices", [])
            if index >= len(choices):
                return self.answer("Which dish would you like?")
            selected = choices[index]
            if amount is None:
                state.pop("choice_quantity", None)
        if dish and add and not browsing:
            selected = dish[0].upper()
        if not selected and not restaurant:
            model_q, extra = await interpret(text, self.usage)
            if self.usage.get("model_failed"):
                return self.planner_error_answer()
            if query_is_grounded(model_q, text):
                q = model_q
            parsed = merge_rules(parsed, extra)
            if self.usage.get("fallback_requires_selection"):
                add = None
        if not 1 <= quantity <= 100:
            return self.answer("Please specify one whole quantity from 1 to 100.")
        rules = merge_rules(state.get("rules", {}), parsed)
        state["rules"] = rules
        if not selected:
            if not q and not restaurant and parsed == combine({}):
                return self.answer(
                    "Which dish or cuisine should I search for? You can also give me a budget "
                    "or dietary preference."
                )
            filters = {k: v for k, v in rules.items() if k in SEARCH_KEYS and v is not None}
            filters["q"] = q
            if "budget" in filters:
                filters["max_price"] = filters.pop("budget")
            if quantity > 1 and not browsing:
                budget = profile.get("budget", 500)
                ceiling = min(budget, rules.get("budget", budget))
                if ceiling < quantity:
                    return self.answer("That quantity exceeds your budget. Would you like fewer items?",
                                        issue="BUDGET_EXCEEDED")
                filters["max_price"] = ceiling // quantity
            if restaurant:
                found = await self.run("get_menu", restaurant_id=restaurant[0].upper(), **filters)
            else:
                found = await self.run("search_restaurants", **filters)
            items = found["items"]
            state["choices"] = [d["id"] for d in items]
            if quantity > 1:
                state["choice_quantity"] = quantity
            else:
                state.pop("choice_quantity", None)
            if not items:
                if quantity > 1 and not browsing:
                    return self.answer(f"I found no match for {quantity} within your budget of ₹{ceiling}. "
                                       "Would you like fewer items or a different dish? "
                                       "Orders above ₹2,000 require a second confirmation.",
                                       issue="BUDGET_EXCEEDED")
                allergies = combine(profile, rules)["excluded_allergens"]
                for ingredient, allergen in (("prawn", "shellfish"), ("crab", "shellfish"),
                                             ("egg", "egg"), ("peanut", "peanut")):
                    if ingredient in q and allergen in allergies:
                        return self.answer(f"I can't add {q} because it conflicts with your "
                                           f"{allergen} allergy. Would you like a different dish?",
                                           issue="ALLERGEN_CONFLICT")
                terms = []
                if "budget" in rules:
                    terms.append(f"₹{rules['budget']} budget")
                if "max_eta_minutes" in rules:
                    terms.append(f"{rules['max_eta_minutes']}-minute delivery limit")
                if rules.get("min_rating") is not None:
                    terms.append(f"{rules['min_rating']}+ rating")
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
        await self.run("add_to_cart", dish_id=selected, quantity=quantity, constraints=constraint_payload(rules))
        return await self.preview()


async def respond(message: str, token: str, uid: str, profile=None, emit=None) -> dict:
    key = (uid, hashlib.sha256(token.encode()).digest())
    async with _locks[hash(uid) % len(_locks)]:
        state = _sessions.pop(key, {})
        async with connect(token) as session:
            turn = Turn(state, session, emit)
            try:
                response = await turn.act(message.strip().casefold().rstrip(".!"), profile or {})
            except Blocked as exc:
                error = str(exc)
                reply = {
                    "BUDGET_EXCEEDED": "That exceeds your budget. Would you like fewer items or a cheaper dish? Orders above ₹2,000 require a second confirmation.",
                    "ALLERGEN_CONFLICT": "I can’t add that because of an allergen. Try another dish?",
                    "DIET_VIOLATION": "That conflicts with your diet. Would you like another option?",
                    "MULTIPLE_RESTAURANTS": "Your bag already has dishes from another restaurant. Clear your bag before adding from a different restaurant.",
                    "CART_RESTAURANT_MISMATCH": "Your bag is from a different restaurant. Clear your bag to browse this restaurant, or choose from the restaurant already in your bag.",
                    "RESTAURANT_CLOSED": "That restaurant is closed and can't accept this order. Would you like to choose another restaurant?",
                    "EMPTY_CART": "Your bag is empty. Which dish would you like to add?",
                    "ITEM_NOT_FOUND": "I couldn't find that dish in your bag. Which dish would you like to change?",
                    "SPICE_MISMATCH": "That dish doesn't match your spice preference. I can find a better fit.",
                    "ETA_EXCEEDED": "That dish would arrive later than your time limit. I can look for a quicker option.",
                    "TOOL_UNAVAILABLE": "The ordering tools are temporarily unavailable. Please try again; check your bag before retrying.",
                }.get(error, f"The ordering request failed ({error}). Please review your bag and try a different dish or restaurant.")
                response = turn.answer(reply, issue=error)
        _sessions[key] = state
        while len(_sessions) > 2048:
            _sessions.popitem(last=False)
        return response


