from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select

import commerce
import database


@pytest.fixture
def act(tmp_path, monkeypatch):
    db = create_engine(f"sqlite:///{tmp_path}/shop.db")
    monkeypatch.setattr(database, "engine", db)
    database.initialize()
    with db.begin() as conn:
        for uid, diet in [("a", "nonveg"), ("b", "jain")]:
            conn.execute(database.users.insert().values(
                id=uid, profile=dict(city="Bengaluru", diet=diet, allergens=[], budget=10000)))

    def run(name, uid="a", **args):
        return commerce.call(uid, name, args)

    yield run
    db.dispose()


def test_constraints(act):
    with pytest.raises(HTTPException, match="DIET"):
        act("add_to_cart", "b", dish_id="D0001")
    with pytest.raises(HTTPException, match="INVALID"):
        act("add_to_cart", dish_id="D0001", quantity=-1)
    act("add_to_cart", dish_id="D0001", constraints={"budget": 400})
    with pytest.raises(HTTPException, match="BUDGET"):
        act("update_cart_item", dish_id="D0001", quantity=2)
    assert act("view_cart")["total"] == 343
    assert act("view_cart", "b")["items"] == []
    matches = act("search_restaurants", diet="veg", excluded_allergens=["peanuts"],
                  max_price=300, max_eta_minutes=30, min_spice_level=3)["items"]
    assert matches
    assert all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] and
               d["price"] <= 300 and d["spice_level"] >= 3 and d["eta_minutes"] <= 30 for d in matches)


def test_dish_name_does_not_match_restaurant_name(act):
    for query in ("dosa", "lemon rice", "medu vada"):
        found = act("search_restaurants", q=query, limit=100)["items"]
        assert found and all(query in d["name"].lower() for d in found)
    assert act("search_restaurants", q="Dosa Junction 7")["items"]


def test_search_stays_with_cart_restaurant(act):
    import asyncio
    from types import SimpleNamespace

    import mcp_tools

    act("add_to_cart", dish_id="D0001")
    with database.engine.connect() as conn:
        current = conn.scalar(select(database.dishes.c.restaurant_id)
                              .where(database.dishes.c.id == "D0001"))
        other = conn.scalar(select(database.restaurants.c.id)
                            .where(database.restaurants.c.id != current).limit(1))

    ctx = SimpleNamespace(request_context=SimpleNamespace(
        request=SimpleNamespace(scope={"twiggy_uid": "a"})))
    matches = asyncio.run(mcp_tools.execute(ctx, "search_restaurants", {"limit": 100}))["items"]
    assert matches and all(item["restaurant_id"] == current for item in matches)
    with pytest.raises(HTTPException, match="CART_RESTAURANT_MISMATCH"):
        act("get_menu", restaurant_id=other)


def test_confirmations(act):
    act("add_to_cart", dish_id="D0001")
    old = act("preview_order")["confirmation_id"]
    act("update_cart_item", dish_id="D0001", quantity=10)
    with pytest.raises(HTTPException):
        act("place_order", confirmation_id=old)
    cid = act("preview_order")["confirmation_id"]
    with pytest.raises(HTTPException):
        act("place_order", "b", confirmation_id=cid)
    extra = act("place_order", confirmation_id=cid)
    assert extra["extra_confirmation_required"]
    assert act("list_orders")["orders"] == []
    with pytest.raises(HTTPException):
        act("place_order", confirmation_id=cid)
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(act, "place_order", confirmation_id=extra["confirmation_id"]) for _ in range(2)]
    assert sum(isinstance(job.exception(), HTTPException) for job in jobs) == 1
    order, = act("list_orders")["orders"]
    oid = order["order_id"]
    with pytest.raises(HTTPException):
        act("track_order", "b", order_id=oid)
    act("cancel_order", order_id=oid)
    assert act("track_order", order_id=oid)["status"] == "CANCELLED"


def test_expiry_and_delivery(act, monkeypatch):
    now = commerce.time.time()
    act("add_to_cart", dish_id="D0001")
    cid = act("preview_order")["confirmation_id"]
    monkeypatch.setattr(commerce.time, "time", lambda: now + 301)
    with pytest.raises(HTTPException, match="EXPIRED"):
        act("place_order", confirmation_id=cid)
    cid = act("preview_order")["confirmation_id"]
    oid = act("place_order", confirmation_id=cid)["order_id"]
    monkeypatch.setattr(commerce.time, "time", lambda: now + 500)
    assert act("track_order", order_id=oid)["status"] == "DELIVERED"
    with pytest.raises(HTTPException, match="CANNOT_CANCEL"):
        act("cancel_order", order_id=oid)


def modify(table, key, field, **updates):
    with database.engine.begin() as conn:
        original = conn.scalar(select(table.c[field]).where(table.c.id == key))
        conn.execute(table.update().where(table.c.id == key).values({field: original | updates}))


def test_closed_after_preview(act):
    act("add_to_cart", dish_id="D0001")
    cid = act("preview_order")["confirmation_id"]
    modify(database.restaurants, "R001", "data", is_open=False)
    with pytest.raises(HTTPException, match="RESTAURANT_CLOSED"):
        act("place_order", confirmation_id=cid)
    with pytest.raises(HTTPException, match="RESTAURANT_CLOSED"):
        act("add_to_cart", dish_id="D0001")
    assert act("list_orders")["orders"] == []
    assert not act("clear_cart")["items"]


def test_allergens_and_repricing(act):
    modify(database.dishes, "D0001", "data", allergens=["peanut"])
    with pytest.raises(HTTPException, match="ALLERGEN_CONFLICT"):
        act("add_to_cart", dish_id="D0001", constraints={"excluded_allergens": ["peanuts"]})
    act("add_to_cart", dish_id="D0001")
    cid = act("preview_order")["confirmation_id"]
    modify(database.users, "a", "profile", allergens=["peanut"])
    with pytest.raises(HTTPException, match="ALLERGEN_CONFLICT"):
        act("place_order", confirmation_id=cid)
    modify(database.users, "a", "profile", allergens=[], address="New address")
    with pytest.raises(HTTPException, match="CART_CHANGED"):
        act("place_order", confirmation_id=cid)
    cid = act("preview_order")["confirmation_id"]
    modify(database.dishes, "D0001", "data", price=344)
    with pytest.raises(HTTPException, match="CART_CHANGED"):
        act("place_order", confirmation_id=cid)
    assert not act("list_orders")["orders"]


def test_lifecycle_and_isolation(act, monkeypatch):
    now = commerce.time.time()
    monkeypatch.setattr(commerce.time, "time", lambda: now)
    act("add_to_cart", dish_id="D0001")
    cid = act("preview_order")["confirmation_id"]
    oid = act("place_order", confirmation_id=cid)["order_id"]
    with pytest.raises(HTTPException, match="UNKNOWN_ORDER"):
        act("cancel_order", "b", order_id=oid)
    assert not act("list_orders", "b")["orders"]
    for seconds, expected in [(0, "PLACED"), (15, "ACCEPTED"), (30, "PREPARING"),
                              (60, "OUT_FOR_DELIVERY"), (120, "DELIVERED")]:
        monkeypatch.setattr(commerce.time, "time", lambda: now + seconds)
        assert act("track_order", order_id=oid)["status"] == expected
