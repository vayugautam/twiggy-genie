from fastapi.testclient import TestClient
from sqlalchemy import create_engine

import main
import database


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

