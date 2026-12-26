from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4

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


def test_postgres_concurrent_checkout(monkeypatch):
    if os.getenv("TWIGGY_RUN_POSTGRES_TESTS") != "1":
        pytest.skip("Set TWIGGY_RUN_POSTGRES_TESTS=1 for the isolated Postgres branch test.")
    url = os.getenv("TWIGGY_POSTGRES_TEST_URL")
    if not url:
        pytest.fail("TWIGGY_POSTGRES_TESTS=1 requires TWIGGY_POSTGRES_TEST_URL.")
    db = create_engine(url, pool_size=4)
    monkeypatch.setattr(database, "engine", db)
    database.initialize()
    uid = "concurrency-" + str(uuid4())
    with db.begin() as conn:
        conn.execute(database.users.insert().values(
            id=uid, profile=dict(city="Bengaluru", diet="nonveg", allergens=[], budget=10000)))

    try:
        commerce.call(uid, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        confirmation_id = commerce.call(uid, "preview_order", {})["confirmation_id"]

        def place():
            try:
                return commerce.call(uid, "place_order", {"confirmation_id": confirmation_id})
            except HTTPException as exc:
                return exc

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: place(), range(2)))
        assert sum(bool(isinstance(result, dict) and result.get("order_id"))
                   for result in results) == 1
        assert sum(isinstance(result, HTTPException) for result in results) == 1
        assert len(commerce.call(uid, "list_orders", {})["orders"]) == 1
    finally:
        with db.begin() as conn:
            conn.execute(commerce.orders.delete().where(commerce.orders.c.uid == uid))
            conn.execute(commerce.carts.delete().where(commerce.carts.c.uid == uid))
            conn.execute(database.users.delete().where(database.users.c.id == uid))
        db.dispose()


def test_confirmation_boundary_at_2000_and_2001(act):
    modify(database.dishes, "D0001", "data", price=2000)
    act("add_to_cart", dish_id="D0001")
    preview = act("preview_order")
    assert preview["total"] == 2000
    assert not preview["extra_confirmation_required"]
    placed = act("place_order", confirmation_id=preview["confirmation_id"])
    assert placed["status"] == "PLACED"
    assert not placed.get("extra_confirmation_required")

    modify(database.dishes, "D0001", "data", price=2001)
    act("add_to_cart", dish_id="D0001")
    preview = act("preview_order")
    assert preview["total"] == 2001
    assert not preview["extra_confirmation_required"]
    extra = act("place_order", confirmation_id=preview["confirmation_id"])
    assert extra["extra_confirmation_required"]
    assert extra["total"] == 2001
    placed = act("place_order", confirmation_id=extra["confirmation_id"])
    assert placed["status"] == "PLACED"
    assert not placed.get("extra_confirmation_required")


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


def test_rating_cuisine_spice_filters_and_replace(act):
    all_items = act("search_restaurants", limit=100)["items"]
    sample = all_items[0]
    assert "restaurant_rating" in sample
    threshold = sample["restaurant_rating"]
    at_threshold = act("search_restaurants", min_rating=threshold, cuisine=sample["cuisine"],
                       max_spice_level=sample["spice_level"], limit=100)["items"]
    assert any(d["id"] == sample["id"] for d in at_threshold)
    assert all(
        d["restaurant_rating"] >= threshold
        and sample["cuisine"].lower() in d["cuisine"].lower()
        and d["spice_level"] <= sample["spice_level"]
        for d in at_threshold
    )
    if threshold < 5.0:
        above = act("search_restaurants", min_rating=min(5.0, round(threshold + 0.01, 2)), limit=100)["items"]
        assert all(d["restaurant_rating"] > threshold for d in above)

    menu = act("get_menu", restaurant_id="R001", limit=25)["items"]
    first, second = menu[0], menu[1]
    act("add_to_cart", dish_id=first["id"], quantity=1)
    old_cid = act("preview_order")["confirmation_id"]
    replaced = act("replace_cart_item", old_dish_id=first["id"], new_dish_id=second["id"], quantity=2)
    assert [i["id"] for i in replaced["items"]] == [second["id"]]
    assert replaced["items"][0]["quantity"] == 2
    assert replaced["version"] > 1
    with pytest.raises(HTTPException, match="INVALID_CONFIRMATION"):
        act("place_order", confirmation_id=old_cid)

    modify(database.dishes, first["id"], "data", allergens=["peanut"])
    with pytest.raises(HTTPException, match="ALLERGEN_CONFLICT"):
        act("replace_cart_item", old_dish_id=second["id"], new_dish_id=first["id"],
            quantity=1, constraints={"excluded_allergens": ["peanut"]})
    cart_after_failure = act("view_cart")
    assert [i["id"] for i in cart_after_failure["items"]] == [second["id"]]
    assert cart_after_failure["items"][0]["quantity"] == 2
