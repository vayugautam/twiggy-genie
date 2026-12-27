import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

import commerce
import database
import main
import pipeline


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("GROQ_API_KEY", "")
    for module in (database, main):
        monkeypatch.setattr(module, "engine", engine)
    with TestClient(main.app) as app:
        token = app.post("/api/eval/token", json={}).json()["token"]
        app.headers["authorization"] = "Bearer " + token
        yield app


def test_progress_arrives_before_turn_finishes(monkeypatch):
    async def check():
        release = asyncio.Event()

        async def blocked(message, token, user, emit):
            emit(dict(type="tool_start", step=0, tool="view_cart"))
            await release.wait()
            return {"reply": "Done"}

        monkeypatch.setattr(pipeline.orchestrator, "run", blocked)
        request = SimpleNamespace(headers={"accept": "text/event-stream"})
        response = await pipeline.chat(pipeline.Turn(message="cart"), request, None,
                                       SimpleNamespace(credentials="test"))
        stream = response.body_iterator
        assert "started" in await anext(stream)
        assert "tool_start" in await asyncio.wait_for(anext(stream), 2)
        release.set()
        assert "result" in [line async for line in stream][-1]

    asyncio.run(check())


def test_render_revision(client, monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", "abc123")
    response = client.get("/health")
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Twiggy-Revision"] == "abc123"


def test_live_trace_matches_real_tools(client):
    for message, success in [("add D0001", True), ("add D0001", False)]:
        response = client.post("/api/chat", json={"message": message},
                               headers={"accept": "text/event-stream"})
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        result = events[-1]["result"]
        assert "confirmation_id" not in response.text
        assert result["trace"][-1]["ok"] is success
        for i, step in enumerate(result["trace"]):
            assert events[2*i+1] == dict(type="tool_start", step=i, tool=step["tool"])
            assert events[2*i+2] == dict(type="tool_complete", step=i, **step)


def test_picks_and_tracking_are_private_and_follow_current_rules(client):
    def picks():
        return client.get("/api/recommendations").raise_for_status().json()["items"]

    assert len(picks()) == 3
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}).raise_for_status()
    cart = client.get("/api/cart").json()
    for d in picks():
        assert d["restaurant_id"] == cart["items"][0]["restaurant_id"]
        assert d["price"] <= 500 - cart["total"] and d["id"] != "D0001"
    preview = client.post("/api/orders/preview", json={}).json()
    order = client.post("/api/orders/place", json={"confirmation_id": preview["confirmation_id"]}).json()
    assert all(d["reason"] == "Top rated" for d in picks())
    with database.engine.begin() as db:
        db.execute(commerce.orders.update().values(created=1))
    path = "/api/orders/" + order["order_id"] + "/stream"
    assert json.loads(client.get(path).text[5:])["status"] == "DELIVERED"
    assert picks()[0]["id"] == "D0001" and picks()[0]["reason"] == "Order again"
    usual = client.post("/api/chat", json={"message":"my usual"}).json()
    assert usual["data"]["items"][0]["id"] == "D0001" and not usual["confirm"]
    with database.engine.begin() as db:
        db.execute(commerce.orders.update().values(cancelled=2))
    assert all(d["reason"] == "Top rated" for d in picks())
    with database.engine.begin() as db:
        db.execute(commerce.orders.update().values(cancelled=None))
    client.patch("/api/profile", json={"diet": "jain", "allergens": ["peanut"], "budget": 300}).raise_for_status()
    assert picks()
    for d in picks():
        assert d["price"] <= 300 and d["jain_friendly"] and "peanut" not in d["allergens"]
    token = client.post("/api/eval/token", json={}).json()["token"]
    client.headers["authorization"] = "Bearer " + token
    assert client.get(path).status_code == 404
    assert all(d["reason"] == "Top rated" for d in picks())


def test_group_invite_scope_and_stale_preview(client, monkeypatch):
    assert client.post("/api/group").status_code == 409
    client.patch("/api/profile", json={"budget":1000}).raise_for_status()
    client.post("/api/cart/items", json={"dish_id":"D0001"}).raise_for_status()
    key = client.post("/api/group").json()["key"]
    preview = client.post("/api/orders/preview", json={}).json()
    auth = client.headers.pop("authorization")

    def join(**args):
        return client.post("/api/group/join", json={"key":key, **args})

    assert join(key="a"*43).status_code == 404
    assert client.get("/api/cart").status_code in (401,403)
    bag = join().raise_for_status().json()
    assert set(bag) == {"restaurant","total","items","menu"}
    assert bag["menu"] and all(i["veg_type"] == "veg" and i["restaurant_id"] == "R001" for i in bag["menu"])
    assert join(dish_id="D0001").json()["total"] == 686
    assert join(dish_id="D0001").status_code == 409
    client.headers["authorization"] = auth
    assert client.get("/api/cart").json()["total"] == 686
    assert client.post("/api/orders/place",json={"confirmation_id":preview["confirmation_id"]}).status_code == 409
    with monkeypatch.context() as scoped:
        scoped.setattr(commerce.time,"time",lambda: 9999999999)
        assert join().status_code == 404
    client.delete("/api/group").raise_for_status()
    assert join(dish_id="D0001").status_code == 404


def test_meal_picks_and_hinglish(client):
    import genie
    assert genie.parse("kuch meetha dikhao")[0] == "dessert"
    assert genie.parse("kuch spicy dikhao 300 ke andar")[1]["budget"] == 300
    assert [commerce.meal_window(h)[0] for h in (7,12,17,21,0)] == [
        "Breakfast","Lunch","Evening snacks","Dinner","Late night"]
    client.patch("/api/profile",json={"budget":300,"allergens":["peanut"]}).raise_for_status()
    picks = client.get("/api/recommendations?mealtime=true").json()
    assert picks["meal"] and picks["items"]
    assert all(d["price"] <= 300 and "peanut" not in d["allergens"] for d in picks["items"])
