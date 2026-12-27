"""Transactional commerce shared by REST and MCP."""
import asyncio
import hashlib
import json
import math
import secrets
import time
from collections import Counter
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPBearer
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import JSON, Column, Float, ForeignKey, String, Table, select

import database
from database import dishes, restaurants, schema, users

router = APIRouter(prefix="/api")
carts = Table("carts", schema, Column("uid", ForeignKey("users.id"), primary_key=True),
              Column("state", JSON, nullable=False))
orders = Table("orders", schema, Column("id", String, primary_key=True),
               Column("uid", ForeignKey("users.id"), index=True),
               Column("created", Float), Column("snapshot", JSON), Column("cancelled", Float))
CENTERS = {"Bengaluru": (12.9716, 77.5946), "Delhi": (28.6139, 77.209),
           "Mumbai": (19.076, 72.8777), "Chennai": (13.0827, 80.2707),
           "Hyderabad": (17.385, 78.4867), "Pune": (18.5204, 73.8567)}
DIETS = ["jain", "veg", "eggetarian", "nonveg"]
DELIVERY_SECONDS = 120


DISH_FIELDS = ("id", "restaurant_id", "name", "veg_type", "jain_friendly",
               "allergens", "price", "prep_minutes", "spice_level", "rating")


class Constraints(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget: int | None = Field(None, gt=0)
    diet: Literal["jain", "veg", "eggetarian", "nonveg"] | None = None
    excluded_allergens: list[str] = []
    max_eta_minutes: int | None = Field(None, gt=0)
    min_spice_level: int = Field(1, ge=1, le=5)
    max_spice_level: int | None = Field(None, ge=1, le=5)


class Edit(BaseModel):
    quantity: int = Field(strict=True, gt=0, le=100)
    constraints: Constraints | None = None


class Add(Edit):
    dish_id: str
    quantity: int = Field(1, strict=True, gt=0, le=100)


class Replace(Edit):
    old_dish_id: str
    new_dish_id: str
    quantity: int = Field(1, strict=True, gt=0, le=100)


class Place(BaseModel):
    confirmation_id: str


def normalize(name):
    key = name.lower().strip().replace(" ", "_").removesuffix("s")
    return {"milk": "dairy", "treenut": "tree_nut"}.get(key, key)


def combine(*layers):
    result = {"excluded_allergens": [], "min_spice_level": 1}
    for layer in layers:
        for field in ("budget", "max_eta_minutes", "max_spice_level"):
            if layer.get(field) is not None:
                result[field] = min(result.get(field, layer[field]), layer[field])
        if layer.get("diet"):
            result["diet"] = min(result.get("diet", "nonveg"), layer["diet"], key=DIETS.index)
        allergens = layer.get("excluded_allergens", layer.get("allergens", []))
        result["excluded_allergens"] = sorted(set(result["excluded_allergens"]).union(map(normalize, allergens)))
        result["min_spice_level"] = max(result["min_spice_level"], layer.get("min_spice_level") or 1)
    return result


def eta(r, d, profile):
    center = CENTERS[profile["city"]]
    lat, lng = profile.get("lat"), profile.get("lng")
    if lat is None or lng is None:
        lat, lng = center
    a, b, x, y = map(math.radians, [lat, lng, r["lat"], r["lng"]])
    h = math.sin((x-a)/2)**2 + math.cos(x)*math.cos(a)*math.sin((y-b)/2)**2
    return d["prep_minutes"] + math.ceil(6371 * 2 * math.asin(math.sqrt(h)) * 3)


def violation(r, d, rules, city):
    if not r["is_open"]:
        return "RESTAURANT_CLOSED"
    if r["city"] != city:
        return "WRONG_CITY"
    diet = rules["diet"]
    allowed = {"jain": ("veg",), "veg": ("veg",), "eggetarian": ("veg", "egg"),
               "nonveg": ("veg", "egg", "nonveg")}
    if d["veg_type"] not in allowed[diet] or (diet == "jain" and not d["jain_friendly"]):
        return "DIET_VIOLATION"
    if set(rules["excluded_allergens"]).intersection(map(normalize, d["allergens"])):
        return "ALLERGEN_CONFLICT"
    if d["eta_minutes"] > rules.get("max_eta_minutes", math.inf):
        return "ETA_EXCEEDED"
    if d["spice_level"] < rules["min_spice_level"]:
        return "SPICE_MISMATCH"
    if rules.get("max_spice_level") is not None and d["spice_level"] > rules["max_spice_level"]:
        return "SPICE_MISMATCH"


def catalogue(db, profile, ids=None, rid=None, city=None):
    query = select(restaurants.c.data, dishes.c.data).select_from(restaurants.join(dishes))
    target_city = city or profile["city"]
    if ids is not None:
        query = query.where(dishes.c.id.in_(list(ids))).with_for_update(read=True)
    else:
        query = query.where(restaurants.c.city == target_city)
        if rid:
            query = query.where(restaurants.c.id == rid)
    for r, d in db.execute(query):
        yield r, {**{k: d[k] for k in DISH_FIELDS}, "restaurant_name": r["name"],
                  "restaurant_rating": r["rating"], "cuisine": r["cuisine"],
                  "eta_minutes": eta(r, d, profile if target_city == profile["city"] else {"city": target_city})}


def search(db, profile, args, menu):
    rules = combine(profile, Constraints(
        budget=args.get("max_price"), diet=args.get("diet"),
        excluded_allergens=args.get("excluded_allergens") or [],
        max_eta_minutes=args.get("max_eta_minutes"),
        min_spice_level=args.get("min_spice_level", 1),
        max_spice_level=args.get("max_spice_level")).model_dump())
    rid = args.get("restaurant_id")
    if menu and not db.scalar(select(restaurants.c.id).where(restaurants.c.id == rid)):
        raise HTTPException(404, "UNKNOWN_RESTAURANT")
    min_rating = args.get("min_rating")
    if min_rating is not None and not 0 <= min_rating <= 5:
        raise HTTPException(422, "INVALID_ARGUMENTS")
    cuisine = (args.get("cuisine") or "").strip().lower()
    city = args.get("city") or profile["city"]
    words = (args.get("q") or "").lower().split()
    result = []
    for r, d in catalogue(db, profile, rid=rid, city=city):
        if min_rating is not None and r["rating"] < min_rating:
            continue
        if cuisine and cuisine not in r["cuisine"].lower():
            continue
        text = d["name"].lower()
        venue_match = len(words) > 1 and " ".join(words) in r["name"].lower()
        cuisine_match = " ".join(words) == r["cuisine"].lower()
        if any(term in d["name"].lower() for term in ("brownie","rasmalai","custard","gulab jamun")):
            text += " dessert"
        if (venue_match or cuisine_match or all(w in text for w in words)) and not violation(r, d, rules, city):
            if d["price"] <= rules["budget"]:
                result.append(d)
    result.sort(key=lambda d: (-d["rating"], d["eta_minutes"], d["price"], d["id"]))
    limit = max(1, min(100, args.get("limit", 25 if menu else 5)))
    return {"items": result[:limit]}


def summarize(db, profile, state, enforce=True):
    rules = combine(profile, state["constraints"])
    lines = state["lines"]
    found = {d["id"]: (r, d) for r, d in catalogue(db, profile, lines)} if lines else {}
    items = []
    for key, qty in lines.items():
        if key not in found:
            raise HTTPException(404, "UNKNOWN_DISH")
        r, d = found[key]
        error = violation(r, d, rules, profile["city"])
        if enforce and error:
            raise HTTPException(409, error)
        items.append(dict(d, quantity=qty))
    if len({d["restaurant_id"] for d in items}) > 1:
        raise HTTPException(409, "MULTIPLE_RESTAURANTS")
    total = sum(d["price"] * d["quantity"] for d in items)
    if enforce and total > rules["budget"]:
        raise HTTPException(409, "BUDGET_EXCEEDED")
    return dict(items=items, total=total, version=state["version"],
                eta_minutes=max((d["eta_minutes"] for d in items), default=0),
                constraints=state["constraints"])


def status(row):
    if row.cancelled:
        return "CANCELLED"
    elapsed = time.time() - row.created
    for end, label in [(15, "PLACED"), (30, "ACCEPTED"), (60, "PREPARING"), (DELIVERY_SECONDS, "OUT_FOR_DELIVERY")]:
        if elapsed < end:
            return label
    return "DELIVERED"


def history(db, uid, name, args):
    query = select(orders).where(orders.c.uid == uid)
    if name == "list_orders":
        return {"orders": [dict(r.snapshot, status=status(r)) for r in
                           db.execute(query.order_by(orders.c.created.desc()))]}
    row = db.execute(query.where(orders.c.id == args["order_id"])).first()
    if not row:
        raise HTTPException(404, "UNKNOWN_ORDER")
    label = status(row)
    if name == "cancel_order":
        if label not in ("PLACED", "ACCEPTED"):
            raise HTTPException(409, "CANNOT_CANCEL")
        db.execute(orders.update().where(orders.c.id == row.id).values(cancelled=time.time()))
        label = "CANCELLED"
    return dict(row.snapshot, status=label)


def call(uid: str, name: str, args: dict) -> dict:
    try:
        return transact(uid, name, args)
    except ValidationError as exc:
        raise HTTPException(422, "INVALID_ARGUMENTS") from exc


def transact(uid, name, args):
    writing = name not in {"search_restaurants", "get_menu", "list_orders", "track_order", "view_cart"}
    with database.engine.begin() as db:
        query = select(users.c.profile).where(users.c.id == uid)
        if writing:
            # Serialize mutations even when no cart row exists yet.
            if db.dialect.name == "sqlite":
                db.exec_driver_sql("BEGIN IMMEDIATE")
            query = query.with_for_update()
        profile = db.scalar(query)
        if not profile:
            raise HTTPException(401, "INVALID_USER")
        if name in ("search_restaurants", "get_menu"):
            state = db.scalar(select(carts.c.state).where(carts.c.uid == uid))
            if state and state["lines"]:
                restaurant_id = db.scalar(
                    select(dishes.c.restaurant_id)
                    .where(dishes.c.id.in_(state["lines"]))
                    .limit(1)
                )
                if name == "get_menu" and args["restaurant_id"] != restaurant_id:
                    raise HTTPException(409, "CART_RESTAURANT_MISMATCH")
            return search(db, profile, args, name == "get_menu")
        if name in ("list_orders", "track_order", "cancel_order"):
            return history(db, uid, name, args)

        state = db.scalar(select(carts.c.state).where(carts.c.uid == uid))
        new = state is None
        state = state or {"version": 0, "lines": {}, "constraints": {}}
        lines = state["lines"]

        def save(result):
            stmt = carts.insert().values(uid=uid) if new else carts.update().where(carts.c.uid == uid)
            db.execute(stmt.values(state=state))
            return result

        def changed():
            state["version"] += 1
            state.pop("preview", None)
            if not lines:
                state["constraints"] = {}
                state.pop("invite", None)

        if name == "start_group":
            if not lines:
                raise HTTPException(409, "Add a dish to choose a restaurant first.")
            cart = summarize(db, profile, state)
            key = secrets.token_urlsafe(32)
            state["invite"] = hashlib.sha256(key.encode()).hexdigest()
            state["until"] = time.time() + 900
            state["venue"] = cart["items"][0]["restaurant_id"]
            return save({"key": key, "expires": state["until"]})
        if name == "stop_group":
            state.pop("invite", None)
            return save({"active": False})
        if name == "group":
            if (not lines or state.get("invite") != args["digest"] or state["until"] <= time.time()):
                raise HTTPException(404, "This group link has closed.")
            if args.get("dish_id"):
                key = args["dish_id"]
                if lines.get(key, 0) >= 100:
                    raise HTTPException(409, "Quantity limit reached.")
                lines[key] = lines.get(key, 0) + 1
                changed()
            cart = summarize(db, profile, state)
            if cart["items"][0]["restaurant_id"] != state["venue"]:
                raise HTTPException(409, "The host switched restaurants.")
            rules = combine(profile, state["constraints"])
            left = rules["budget"] - cart["total"]
            menu = search(db, profile, dict(rules, restaurant_id=state["venue"],
                                             max_price=left), True)["items"] if left > 0 else []
            result = {"restaurant": cart["items"][0]["restaurant_name"],
                      "menu": menu, "total": cart["total"],
                      "items": [{k: d[k] for k in ("name", "quantity", "price")} for d in cart["items"]]}
            return save(result) if args.get("dish_id") else result

        if name == "view_cart":
            cart = summarize(db, profile, state, False)
            if state.get("invite") and state["until"] > time.time():
                cart["sharing_until"] = state["until"]
            return cart
        if name in ("clear_cart", "remove_from_cart"):
            if name == "clear_cart":
                lines.clear()
            elif lines.pop(args["dish_id"], None) is None:
                raise HTTPException(404, "ITEM_NOT_FOUND")
            changed()
            return save(summarize(db, profile, state, False))
        if name in ("add_to_cart", "update_cart_item"):
            item = Add(**args)
            if name == "add_to_cart" and args.get("restart_version") is not None:
                if args["restart_version"] != state["version"]:
                    raise HTTPException(409, "CART_CHANGED")
                lines.clear()
                state["constraints"] = {}
                state.pop("invite", None)
            if name == "update_cart_item" and item.dish_id not in lines:
                raise HTTPException(404, "ITEM_NOT_FOUND")
            qty = item.quantity + (lines.get(item.dish_id, 0) if name == "add_to_cart" else 0)
            if qty > 100:
                raise HTTPException(422, "INVALID_QUANTITY")
            lines[item.dish_id] = qty
            if item.constraints:
                state["constraints"] = combine(state["constraints"], item.constraints.model_dump())
            changed()
            return save(summarize(db, profile, state))
        if name == "replace_cart_item":
            rep = Replace(**args)
            if args.get("expected_version") is not None and args["expected_version"] != state["version"]:
                raise HTTPException(409, "CART_CHANGED")
            if rep.old_dish_id not in lines:
                raise HTTPException(404, "ITEM_NOT_FOUND")
            lines.pop(rep.old_dish_id)
            qty = rep.quantity + lines.get(rep.new_dish_id, 0)
            if qty > 100:
                raise HTTPException(422, "INVALID_QUANTITY")
            lines[rep.new_dish_id] = qty
            state.pop("invite", None)
            if rep.constraints:
                state["constraints"] = combine(state["constraints"], rep.constraints.model_dump())
            changed()
            return save(summarize(db, profile, state))

        if name not in ("preview_order", "place_order"):
            raise HTTPException(404, "UNKNOWN_TOOL")
        preview = state.get("preview")
        if name == "place_order":
            if not preview or args.get("confirmation_id") != preview["id"]:
                raise HTTPException(409, "INVALID_CONFIRMATION")
            if time.time() >= preview["expires"]:
                raise HTTPException(409, "CONFIRMATION_EXPIRED")
        if not lines:
            raise HTTPException(409, "EMPTY_CART")
        cart = summarize(db, profile, state)
        if name == "place_order" and (preview["cart"] != cart or preview["profile"] != profile):
            raise HTTPException(409, "CART_CHANGED")
        if name == "preview_order" or (cart["total"] > 2000 and not preview["extra"]):
            extra = name == "place_order"
            cid = secrets.token_urlsafe(32)
            state["preview"] = dict(id=cid, expires=time.time()+300, extra=extra, cart=cart, profile=profile)
            return save(dict(cart, confirmation_id=cid, extra_confirmation_required=extra,
                             expires_at=state["preview"]["expires"]))
        oid = str(uuid4())
        snapshot = dict(cart, order_id=oid)
        db.execute(orders.insert().values(id=oid, uid=uid, created=time.time(), snapshot=snapshot))
        lines.clear()
        changed()
        return save(dict(snapshot, status="PLACED"))


def authenticated(auth=Depends(HTTPBearer())):
    from main import current
    return current(auth).id


@router.post("/group")
def start_group(uid=Depends(authenticated)):
    return call(uid, "start_group", {})


@router.delete("/group")
def stop_group(uid=Depends(authenticated)):
    return call(uid, "stop_group", {})


class GroupRequest(BaseModel):
    key: str = Field(min_length=43, max_length=43)
    dish_id: str | None = Field(None, pattern=r"^D[0-9]{4}$")


@router.post("/group/join")
def join_group(request: GroupRequest):
    digest = hashlib.sha256(request.key.encode()).hexdigest()
    with database.engine.connect() as db:
        uid = db.scalar(select(carts.c.uid).where(carts.c.state["invite"].as_string() == digest))
    if not uid:
        raise HTTPException(404, "This group link has closed.")
    return call(uid, "group", {"digest": digest, "dish_id": request.dish_id})


def meal_window(hour):
    if 5 <= hour < 11:
        return "Breakfast", ("idli", "dosa", "paratha", "upma", "poha")
    if 11 <= hour < 16:
        return "Lunch", ("rice", "thali", "biryani", "salad", "dal")
    if 16 <= hour < 19:
        return "Evening snacks", ("chaat", "samosa", "tikka", "roll", "momo")
    if 19 <= hour < 23:
        return "Dinner", ("paneer", "biryani", "curry", "dal", "noodles")
    return "Late night", ("sandwich", "pizza", "wrap", "roll", "brownie")


@router.get("/recommendations")
def recommendations(uid=Depends(authenticated), mealtime: bool = False):
    """Rank current, eligible dishes using only this user's completed purchases."""
    with database.engine.connect() as db:
        profile = db.scalar(select(users.c.profile).where(users.c.id == uid))
        cart = db.scalar(select(carts.c.state).where(carts.c.uid == uid))
        rules = combine(profile, cart["constraints"] if cart else {})
        remaining = rules["budget"]
        rid = None
        if cart and cart["lines"]:
            current = summarize(db, profile, cart, False)
            remaining -= current["total"]
            rid = current["items"][0]["restaurant_id"]
        recent = db.scalars(select(orders.c.snapshot).where(
            orders.c.uid == uid, orders.c.cancelled.is_(None),
            orders.c.created <= time.time() - DELIVERY_SECONDS
        ).order_by(orders.c.created.desc()).limit(30))
        repeats, cuisines = Counter(), Counter()
        for order in recent:
            for item in order["items"]:
                repeats[item["id"]] += 1
                cuisines[item["cuisine"]] += 1
        options = []
        for restaurant, item in catalogue(db, profile, rid=rid):
            if item["price"] > remaining or violation(restaurant, item, rules, profile["city"]):
                continue
            if cart and item["id"] in cart["lines"]:
                continue
            options.append(item)
        meal, keywords = meal_window(time.gmtime(time.time() + 19800).tm_hour)
        def timely(dish):
            return mealtime and any(word in dish["name"].casefold() for word in keywords)

        options.sort(key=lambda d: (-repeats[d["id"]], -cuisines[d["cuisine"]], -timely(d),
                                    -d["rating"], d["eta_minutes"], d["id"]))
        picks, seen = [], set()
        for item in options:
            base = item["name"].split(" (")[0]
            if base in seen:
                continue
            seen.add(base)
            reason = ("Order again" if repeats[item["id"]] else
                      "A cuisine you like" if cuisines[item["cuisine"]] else
                      "Fits your bag" if rid else meal if timely(item) else "Top rated")
            picks.append(dict(item, reason=reason))
            if len(picks) == 3:
                break
        return {"items": picks, "meal": meal}


@router.get("/search")
def find(q: str = "", cuisine: str | None = None, min_rating: float | None = Query(None, ge=0, le=5),
         max_price: int | None = None, max_eta_minutes: int | None = None,
         min_spice_level: int = 1, max_spice_level: int | None = Query(None, ge=1, le=5),
         diet: str | None = None, excluded_allergens: list[str] = Query([]),
         limit: int = 5, uid=Depends(authenticated)):
    return call(uid, "search_restaurants", dict(
        q=q, cuisine=cuisine, min_rating=min_rating, max_price=max_price,
        max_eta_minutes=max_eta_minutes, min_spice_level=min_spice_level,
        max_spice_level=max_spice_level, diet=diet,
        excluded_allergens=excluded_allergens, limit=limit,
    ))


@router.get("/cart")
def view(uid=Depends(authenticated)):
    return call(uid, "view_cart", {})


@router.delete("/cart")
def clear(uid=Depends(authenticated)):
    return call(uid, "clear_cart", {})


@router.post("/cart/items")
def add(item: Add, uid=Depends(authenticated)):
    return call(uid, "add_to_cart", item.model_dump())


@router.post("/cart/replace")
def replace(item: Replace, uid=Depends(authenticated)):
    return call(uid, "replace_cart_item", item.model_dump())


@router.patch("/cart/items/{dish_id}")
def update(dish_id: str, item: Edit, uid=Depends(authenticated)):
    return call(uid, "update_cart_item", dict(item.model_dump(), dish_id=dish_id))


@router.delete("/cart/items/{dish_id}")
def remove(dish_id: str, uid=Depends(authenticated)):
    return call(uid, "remove_from_cart", {"dish_id": dish_id})


@router.post("/orders/preview")
def preview(uid=Depends(authenticated)):
    return call(uid, "preview_order", {})


@router.post("/orders/place")
def place(body: Place, uid=Depends(authenticated)):
    return call(uid, "place_order", body.model_dump())


@router.get("/orders")
def listing(uid=Depends(authenticated)):
    return call(uid, "list_orders", {})


@router.get("/orders/{order_id}")
def track(order_id: str, uid=Depends(authenticated)):
    return call(uid, "track_order", {"order_id": order_id})


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, uid=Depends(authenticated)):
    return call(uid, "cancel_order", {"order_id": order_id})


@router.get("/orders/{order_id}/stream")
def stream(order_id: str, uid=Depends(authenticated)):
    first = track(order_id, uid)

    async def events():
        row = first
        last = None
        while True:
            if row["status"] != last:
                yield "data: " + json.dumps(row) + "\n\n"
                last = row["status"]
            if last in ("CANCELLED", "DELIVERED"):
                break
            await asyncio.sleep(2)
            row = await run_in_threadpool(track, order_id, uid)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
