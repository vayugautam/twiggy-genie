import asyncio
import json
import threading

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

import database
import main
import mcp_tools
from evals.run import JudgeAgent


def test_mcp_output_schemas_errors_and_guardrails(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/mcp.db")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    for module in (database, main):
        monkeypatch.setattr(module, "engine", engine)

    with TestClient(main.app) as client:
        token = client.post(
            "/api/eval/token",
            json={"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "budget": 5000},
        ).json()["token"]
        jain_token = client.post(
            "/api/eval/token",
            json={"city": "Bengaluru", "diet": "jain", "budget": 1000},
        ).json()["token"]

        async def exercise():
            async with mcp_tools.connect(token) as session:
                tools = {t.name: t for t in (await session.list_tools()).tools}
                expected_tools = {
                    "search_restaurants", "get_menu", "add_to_cart", "update_cart_item",
                    "replace_cart_item", "remove_from_cart", "clear_cart", "view_cart",
                    "preview_order", "place_order", "list_orders", "track_order", "cancel_order",
                }
                assert expected_tools.issubset(tools.keys())
                place_description = tools["place_order"].description or ""
                assert "preview_order" in place_description
                assert "show" in place_description.lower()
                assert "confirmation_id" in place_description
                assert "approval" in place_description.lower()
                for name in expected_tools:
                    input_schema = tools[name].inputSchema
                    assert input_schema and input_schema.get("type") == "object", name
                    assert "properties" in input_schema, name
                    assert input_schema.get("additionalProperties") is not True, name
                    schema = tools[name].outputSchema
                    assert schema and schema.get("type") == "object", name
                    assert "properties" in schema and schema.get("additionalProperties") is not True, name

                preview_props = tools["preview_order"].outputSchema["properties"]
                assert {"confirmation_id", "total", "eta_minutes", "expires_at",
                        "extra_confirmation_required", "items"}.issubset(preview_props)
                place_props = tools["place_order"].outputSchema["properties"]
                assert {"order_id", "status", "confirmation_id", "extra_confirmation_required"}.issubset(place_props)

                # Protocol-level error on allergen conflict (D0010 contains peanut)
                allergen_err = await session.call_tool("add_to_cart", {"dish_id": "D0010", "quantity": 1})
                assert allergen_err.isError is True
                assert "ALLERGEN_CONFLICT" in allergen_err.content[0].text

                # Safe menu & add
                menu = await session.call_tool("get_menu", {"restaurant_id": "R001"})
                assert not menu.isError
                parsed_menu = mcp_tools.MenuResult.model_validate(menu.structuredContent)
                assert len(parsed_menu.items) >= 2

                added = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
                assert not added.isError
                mcp_tools.CartResult.model_validate(added.structuredContent)

                # Invalid confirmation returns isError=True
                invalid_place = await session.call_tool("place_order", {"confirmation_id": "bad-id"})
                assert invalid_place.isError is True
                assert "INVALID_CONFIRMATION" in invalid_place.content[0].text

                # Preview, replace, verify old preview invalidated
                preview = await session.call_tool("preview_order", {})
                assert not preview.isError
                prev_obj = mcp_tools.OrderPreview.model_validate(preview.structuredContent)

                second_id = next(d.id for d in parsed_menu.items if d.id != "D0001")
                replaced = await session.call_tool("replace_cart_item", {
                    "old_dish_id": "D0001", "new_dish_id": second_id, "quantity": 1,
                })
                assert not replaced.isError
                stale_place = await session.call_tool("place_order", {"confirmation_id": prev_obj.confirmation_id})
                assert stale_place.isError is True
                assert "INVALID_CONFIRMATION" in stale_place.content[0].text

                # Preview, place, track, cancel
                preview2 = await session.call_tool("preview_order", {})
                cid2 = mcp_tools.OrderPreview.model_validate(preview2.structuredContent).confirmation_id
                placed = await session.call_tool("place_order", {"confirmation_id": cid2})
                assert not placed.isError
                placed_obj = mcp_tools.OrderPlacementResult.model_validate(placed.structuredContent)
                assert placed_obj.order_id and placed_obj.status == "PLACED"

                tracked = await session.call_tool("track_order", {"order_id": placed_obj.order_id})
                assert not tracked.isError
                assert mcp_tools.OrderStatusResult.model_validate(tracked.structuredContent).status == "PLACED"

                cancelled = await session.call_tool("cancel_order", {"order_id": placed_obj.order_id})
                assert not cancelled.isError
                assert mcp_tools.OrderStatusResult.model_validate(cancelled.structuredContent).status == "CANCELLED"

                # Jain diet conflict returns isError=True with DIET_VIOLATION
                async with mcp_tools.connect(jain_token) as jain_session:
                    jain_err = await jain_session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
                    assert jain_err.isError is True
                    assert "DIET_VIOLATION" in jain_err.content[0].text

                # Closed restaurant after preview
                await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
                closed_cid = (await session.call_tool("preview_order", {})).structuredContent["confirmation_id"]
                with engine.begin() as conn:
                    orig = conn.scalar(select(database.restaurants.c.data).where(database.restaurants.c.id == "R001"))
                    conn.execute(database.restaurants.update().where(database.restaurants.c.id == "R001")
                                 .values(data={**orig, "is_open": False}))
                closed_err = await session.call_tool("place_order", {"confirmation_id": closed_cid})
                assert closed_err.isError is True
                assert "RESTAURANT_CLOSED" in closed_err.content[0].text

        asyncio.run(exercise())


def test_judge_rejects_false_refusal_when_candidate_exists():
    restaurants_list = [{
        "id": "R001", "name": "Chaat Hub", "city": "Bengaluru", "cuisine": "South Indian",
        "is_open": True, "lat": 12.9716, "lng": 77.5946, "rating": 4.5,
    }]
    dishes_list = [{
        "id": "D0001", "restaurant_id": "R001", "name": "Masala Dosa", "veg_type": "veg",
        "jain_friendly": True, "allergens": [], "price": 200, "prep_minutes": 10,
        "spice_level": 2, "rating": 4.5,
    }]
    judge = JudgeAgent(restaurants_list, dishes_list)
    case = {
        "id": 999,
        "profile": {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500},
        "text": "Order dosa",
        "expect": {"confirm_before_order": True, "diet_ok": True},
    }
    false_refusal = {
        "reply": "I couldn't find dosa within your budget.",
        "confirm": False,
        "trace": [{"tool": "search_restaurants", "ok": True, "ms": 5}],
        "data": {"items": []},
    }
    errors = judge.review(case, false_refusal, {"items": [], "total": 0}, [], case["profile"])
    assert "preview" in errors
    assert "search" in errors
    # Supplied intents often omit the optional budget, just like API clients.
    del case["profile"]["budget"]
    assert judge.has_eligible_candidate(case) is True
    dishes_list[0]["price"] = 501
    assert judge.has_eligible_candidate(case) is False


def test_sync_commerce_call_is_offloaded_from_async_handler(monkeypatch):
    main_thread = threading.get_ident()
    call_threads = []

    def fake_call(uid, name, args):
        call_threads.append(threading.get_ident())
        return {"items": [], "total": 0, "version": 0, "eta_minutes": 0,
                "constraints": {"excluded_allergens": [], "min_spice_level": 1}}

    monkeypatch.setattr(mcp_tools.commerce, "call", fake_call)
    ctx = type("Context", (), {"request_context": type("RequestContext", (), {
        "request": type("Request", (), {"scope": {"twiggy_uid": "user"}})()
    })()})()
    asyncio.run(mcp_tools.execute(ctx, "view_cart", {}))
    assert call_threads and call_threads[0] != main_thread
