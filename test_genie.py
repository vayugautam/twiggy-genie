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
        say("find spicy food without dairy, peanuts and soy")
        assert not say("add something unknown")["trace"]
        assert say("add D0001")["data"]["constraints"]["excluded_allergens"] == [
            "dairy", "peanut", "soy"]
        say("clear cart")
        client.patch("/api/profile", json={"budget":5000})
        assert say("order 7 D0001")["data"]["total"] == 7 * 343
        assert say("yes")["confirm"]
        assert say("yes")["data"]["status"] == "PLACED"

