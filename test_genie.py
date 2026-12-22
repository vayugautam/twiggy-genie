from fastapi.testclient import TestClient
from sqlalchemy import create_engine

import main
import database


def test_groq_planner_defaults_and_override(monkeypatch):
    import asyncio
    import groq
    from types import SimpleNamespace as Box
    from genie import interpret

    calls = []

    class FakeClient:
        async def __aenter__(self):
            return Box(chat=Box(completions=self))

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls.append(kwargs["model"])
            if "response_format" in kwargs:
                return Box(usage=Box(prompt_tokens=10, completion_tokens=5),
                           choices=[Box(message=Box(content='{"q":"dosa","budget":300}'))])
            tool = Box(function=Box(arguments='{"q":"dosa","budget":300}'))
            if kwargs["tools"][0]["function"]["name"] == "parse_quantity":
                tool = Box(function=Box(arguments='{"quantity":2}'))
            return Box(usage=Box(prompt_tokens=10, completion_tokens=5),
                       choices=[Box(message=Box(tool_calls=[tool]))])

    monkeypatch.setattr(groq, "AsyncGroq", lambda **kwargs: FakeClient())
    monkeypatch.setenv("GROQ_API_KEY", "test-only")
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    usage = {}
    query, rules = asyncio.run(interpret("dosa under 300", usage))
    assert query == "dosa" and rules["budget"] == 300 and usage["input_tokens"] == 10
    monkeypatch.setenv("GROQ_MODEL", "custom")
    asyncio.run(interpret("dosa", usage))
    assert calls == ["openai/gpt-oss-20b", "custom"]
    assert asyncio.run(interpret("make it two", usage, edit=True))[1] == {"quantity": 2}


def test_real_mcp_consent(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    for module in (database, main):
        monkeypatch.setattr(module, "engine", engine)
    with TestClient(main.app) as client:
        assert client.post("/mcp").status_code == 401
        token = client.post("/api/eval/token", json={"budget":2000}).json()["token"]
        client.headers["authorization"] = "Bearer " + token

        def say(text):
            return client.post("/api/chat", json={"message":text}).json()

        clarification = say("something")
        assert not clarification["trace"]
        assert "dish or cuisine" in clarification["reply"]
        assert "budget" in clarification["reply"]
        assert not say("something nice")["trace"]
        rated = say("rated at least 4.0")
        assert rated["trace"][0]["tool"] == "search_restaurants"
        assert rated["data"]["items"]
        assert all(item["restaurant_rating"] >= 4.0 for item in rated["data"]["items"])
        say("clear cart")
        assert not say("yes")["trace"]
        assert "empty" in say("make it two")["reply"]
        assert "budget" in say("order 100 paneer")["reply"]
        assert not say("view cart")["data"]["items"]
        preview = say("order paneer")
        assert preview["confirm"], preview
        assert "confirmation_id" not in preview["data"]
        assert say("make it two")["data"]["total"] == 2 * preview["data"]["total"]
        assert say("yes")["data"]["status"] == "PLACED"
        assert not say("yes")["trace"]
        assert say("track")["data"]["status"] == "PLACED"
        assert say("cancel it")["data"]["status"] == "CANCELLED"
        for message in ("order 1.5 dosa", "order 2 or 3 dosa", "order dosa but do not add it",
                        "compare idli for 2", "show paneer for two"):
            assert not say(message)["confirm"]
            assert not say("cart")["data"]["items"]
        assert say("order five dosa")["data"]["items"][0]["quantity"] == 5
        say("clear cart")
        say("add D0001")
        for message in ("make it two under 400", "make it two but don't change my cart",
                        "make it 2.5", "make it two or three"):
            assert not say(message)["confirm"]
            assert say("cart")["data"]["total"] == 343
        import genie
        async def translated(message, usage, *, edit=False):
            assert edit and message == "make it two but do not confirm"
            return "", {"quantity": 2}
        with monkeypatch.context() as scoped:
            scoped.setattr(genie, "interpret", translated)
            result = say("Do kar do aur confirm mat karna")
            assert result["confirm"] and result["data"]["total"] == 686
            assert "place_order" not in [step["tool"] for step in result["trace"]]
        say("clear cart")
        say("find spicy food without dairy, peanuts and soy")
        assert not say("add something unknown")["trace"]
        assert say("add D0001")["data"]["constraints"]["excluded_allergens"] == [
            "dairy", "peanut", "soy"]
        say("clear cart")
        client.patch("/api/profile", json={"budget":5000})
        assert say("order 7 D0001")["data"]["total"] == 7 * 343
        assert say("yes")["confirm"]
        assert say("yes")["data"]["status"] == "PLACED"


def test_quantity_schema_retry_is_read_only(monkeypatch):
    import asyncio
    import groq
    import httpx
    from types import SimpleNamespace as Box
    from genie import interpret

    calls = []

    class Client:
        async def __aenter__(self):
            return Box(chat=Box(completions=self))

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                response = httpx.Response(400, request=httpx.Request("POST", "https://example.org"))
                raise groq.BadRequestError("tool error", response=response, body=None)
            return Box(usage=Box(prompt_tokens=42, completion_tokens=5),
                       choices=[Box(message=Box(content='{"quantity":-2}'))])

    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setenv("GROQ_MODEL", "custom")
    monkeypatch.setattr(groq, "AsyncGroq", lambda **kwargs: Client())
    usage = {}
    _, edit = asyncio.run(interpret("make it -2", usage, edit=True))
    assert edit == {"quantity": -2}
    assert len(calls) == 2 and "tools" not in calls[1]
    assert usage == {"tool_retry": True, "input_tokens": 42, "output_tokens": 5}


def test_strict_planner_dessert_and_edit(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace as Box
    import groq
    import jsonschema
    from genie import interpret

    calls = []

    class Client:
        async def __aenter__(self):
            return Box(chat=Box(completions=self))

        async def __aexit__(self, *args):
            pass

        async def create(self, **request):
            calls.append(request["model"])
            assert "tools" not in request and "tool_choice" not in request
            fmt = request["response_format"]
            assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"]
            schema = fmt["json_schema"]["schema"]
            assert set(schema["required"]) == set(schema["properties"])
            assert schema["additionalProperties"] is False
            if "quantity" in schema["properties"]:
                data = {"quantity": -2}
            else:
                data = dict.fromkeys(schema["required"])
                data.update(q="dessert", budget=150)
            jsonschema.validate(data, schema)
            return Box(usage=Box(prompt_tokens=32, completion_tokens=12),
                       choices=[Box(message=Box(content=json.dumps(data)))])

    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(groq, "AsyncGroq", lambda **kwargs: Client())
    for model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
        monkeypatch.setenv("GROQ_MODEL", model)
        usage = {}
        q, rules = asyncio.run(interpret("a dessert under 150", usage))
        assert q == "dessert" and rules == {"budget": 150, "min_spice_level": 1, "excluded_allergens": []}
        assert usage == {"model": model, "input_tokens": 32, "output_tokens": 12}
        assert asyncio.run(interpret("make it -2", {}, edit=True)) == ("", {"quantity": -2})
        assert calls.count(model) == 2


def test_planner_failure_is_logged(monkeypatch, caplog):
    import asyncio
    import groq
    import httpx
    from genie import interpret

    class FailedClient:
        async def __aenter__(self):
            from types import SimpleNamespace
            return SimpleNamespace(chat=SimpleNamespace(completions=self))

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            response = httpx.Response(400, request=httpx.Request("POST", "https://example.org"))
            raise groq.BadRequestError("planner unavailable", response=response, body=None)

    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(groq, "AsyncGroq", lambda **kwargs: FailedClient())
    usage = {}
    _, parsed = asyncio.run(interpret("something", usage))

    assert parsed == {}
    assert usage["model_failed"] and usage["model_status"] == 400
    assert "Genie planner failed" in caplog.text


def test_dish_replacement_and_combined_confirmation(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/swap.db")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    for module in (database, main):
        monkeypatch.setattr(module, "engine", engine)
    with TestClient(main.app) as client:
        token = client.post("/api/eval/token", json={"city": "Bengaluru", "diet": "veg", "budget": 900}).json()["token"]
        client.headers["authorization"] = "Bearer " + token

        def say(text):
            return client.post("/api/chat", json={"message": text}).json()

        first = say("order paneer")
        assert first["confirm"]
        original_item = first["data"]["items"][0]
        assert "paneer" in original_item["name"].lower()

        swapped = say("swap the paneer for something less spicy")
        assert swapped["confirm"]
        assert "replace_cart_item" in [s["tool"] for s in swapped["trace"] if s["ok"]]
        new_item = swapped["data"]["items"][0]
        assert new_item["id"] != original_item["id"]
        assert new_item["spice_level"] < original_item["spice_level"]

        say("clear cart")
        dosa_preview = say("add D0001")
        assert dosa_preview["confirm"] and dosa_preview["data"]["total"] == 343

        combined = say("yes but make it two")
        assert combined["confirm"]
        assert combined["data"]["total"] == 686
        assert combined["data"]["items"][0]["quantity"] == 2
        assert "place_order" not in [s["tool"] for s in combined["trace"]]
        assert not client.get("/api/orders").json()["orders"]

        placed = say("yes")
        assert placed["data"]["status"] == "PLACED"
        assert placed["data"]["total"] == 686

