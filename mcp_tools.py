"""Official Streamable HTTP server with per-request bearer identity."""
from contextlib import asynccontextmanager
import json
import os
from typing import Literal

import httpx
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import Context, FastMCP
try:
    from mcp.server.fastmcp.exceptions import ToolError
except ImportError:  # pragma: no cover
    ToolError = ValueError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

import commerce
from commerce import Constraints


ERROR_MESSAGES = {
    "ALLERGEN_CONFLICT": ("This dish conflicts with excluded allergens.", True),
    "DIET_VIOLATION": ("This dish violates dietary restrictions.", True),
    "BUDGET_EXCEEDED": ("This cart exceeds the active budget.", True),
    "RESTAURANT_CLOSED": ("This restaurant is currently closed.", True),
    "WRONG_CITY": ("This restaurant is outside the delivery city.", True),
    "ETA_EXCEEDED": ("Estimated delivery time exceeds the requested limit.", True),
    "SPICE_MISMATCH": ("This dish does not match the requested spice level.", True),
    "MULTIPLE_RESTAURANTS": ("Cart items must belong to a single restaurant.", True),
    "CART_RESTAURANT_MISMATCH": ("Clear your cart before browsing or ordering from another restaurant.", True),
    "INVALID_QUANTITY": ("Quantity must be an integer between 1 and 100.", True),
    "INVALID_ARGUMENTS": ("One or more tool arguments are invalid.", True),
    "ITEM_NOT_FOUND": ("That dish is not currently in the cart.", True),
    "EMPTY_CART": ("Your cart is empty.", True),
    "INVALID_CONFIRMATION": ("The confirmation ID is invalid or has already been used.", True),
    "CONFIRMATION_EXPIRED": ("The confirmation ID has expired. Preview the order again.", True),
    "CART_CHANGED": ("The cart or profile changed after preview. Preview the order again.", True),
    "UNKNOWN_RESTAURANT": ("Restaurant not found.", True),
    "UNKNOWN_DISH": ("Dish not found.", True),
    "UNKNOWN_ORDER": ("Order not found.", True),
    "CANNOT_CANCEL": ("This order can no longer be cancelled.", False),
    "INVALID_USER": ("Authenticated user account was not found.", False),
}


class DishItem(BaseModel):
    id: str
    restaurant_id: str
    restaurant_name: str
    restaurant_rating: float
    cuisine: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    allergens: list[str]
    price: int
    prep_minutes: int
    eta_minutes: int
    spice_level: int
    rating: float


class CartItem(DishItem):
    quantity: int


class CartConstraints(BaseModel):
    budget: int | None = None
    diet: Literal["jain", "veg", "eggetarian", "nonveg"] | None = None
    excluded_allergens: list[str] = Field(default_factory=list)
    max_eta_minutes: int | None = None
    min_spice_level: int | None = None
    max_spice_level: int | None = None


class RestaurantSearchResult(BaseModel):
    items: list[DishItem]


class MenuResult(BaseModel):
    items: list[DishItem]


class CartResult(BaseModel):
    items: list[CartItem]
    total: int
    version: int
    eta_minutes: int
    constraints: CartConstraints


class OrderPreview(CartResult):
    confirmation_id: str
    extra_confirmation_required: bool
    expires_at: float


class OrderPlacementResult(CartResult):
    order_id: str | None = None
    status: Literal["PLACED"] | None = None
    confirmation_id: str | None = None
    extra_confirmation_required: bool | None = None
    expires_at: float | None = None


class OrderStatusResult(CartResult):
    order_id: str
    status: Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]


class OrderListResult(BaseModel):
    orders: list[OrderStatusResult]


async def execute(ctx, name, args):
    uid = ctx.request_context.request.scope["twiggy_uid"]
    args = {k: (v.model_dump(exclude_none=True) if isinstance(v, BaseModel) else v)
            for k, v in args.items() if k != "ctx" and v is not None}
    include_other = bool(args.pop("include_other_restaurants", False))
    try:
        if name == "search_restaurants" and not include_other:
            cart = await run_in_threadpool(commerce.call, uid, "view_cart", {})
            if cart["items"]:
                args["restaurant_id"] = cart["items"][0]["restaurant_id"]
        return await run_in_threadpool(commerce.call, uid, name, args)
    except HTTPException as exc:
        code = str(exc.detail)
        message, recoverable = ERROR_MESSAGES.get(code, (code, True))
        raise ToolError(json.dumps({
            "error": code,
            "code": code,
            "message": message,
            "recoverable": recoverable,
        })) from exc


async def search_restaurants(ctx: Context, q: str = "", cuisine: str | None = None,
                              min_rating: float | None = None, max_price: int | None = None,
                              max_eta_minutes: int | None = None, min_spice_level: int = 1,
                              max_spice_level: int | None = None, diet: str | None = None,
                              excluded_allergens: list[str] = [], limit: int = 5,
                              include_other_restaurants: bool = False,
                              city: str | None = None) -> RestaurantSearchResult:
    """Browse open restaurants in the selected city. Ordering uses the profile city."""
    data = await execute(ctx, "search_restaurants", locals())
    return RestaurantSearchResult.model_validate(data).model_dump(exclude_none=True)


async def get_menu(ctx: Context, restaurant_id: str, q: str = "", cuisine: str | None = None,
                   min_rating: float | None = None, max_price: int | None = None,
                   max_eta_minutes: int | None = None, min_spice_level: int = 1,
                   max_spice_level: int | None = None, diet: str | None = None,
                   excluded_allergens: list[str] = [], limit: int = 25) -> MenuResult:
    """Read matching dishes for a restaurant such as R001."""
    data = await execute(ctx, "get_menu", locals())
    return MenuResult.model_validate(data).model_dump(exclude_none=True)


async def add_to_cart(ctx: Context, dish_id: str, quantity: int = 1,
                      constraints: Constraints | None = None, restart_version: int | None = None) -> CartResult:
    """Add a dish. Only for explicit clear-and-add requests, pass the current cart version as restart_version."""
    data = await execute(ctx, "add_to_cart", locals())
    return CartResult.model_validate(data).model_dump(exclude_none=True)


async def update_cart_item(ctx: Context, dish_id: str, quantity: int,
                           constraints: Constraints | None = None) -> CartResult:
    """Set the absolute quantity of a dish already in the cart."""
    data = await execute(ctx, "update_cart_item", locals())
    return CartResult.model_validate(data).model_dump(exclude_none=True)


async def replace_cart_item(ctx: Context, old_dish_id: str, new_dish_id: str,
                            quantity: int = 1, constraints: Constraints | None = None,
                            expected_version: int | None = None) -> CartResult:
    """Atomically replace an existing dish in the cart with a new dish."""
    data = await execute(ctx, "replace_cart_item", locals())
    return CartResult.model_validate(data).model_dump(exclude_none=True)


async def remove_from_cart(ctx: Context, dish_id: str) -> CartResult:
    """Remove a dish from the active cart."""
    data = await execute(ctx, "remove_from_cart", locals())
    return CartResult.model_validate(data).model_dump(exclude_none=True)


async def clear_cart(ctx: Context) -> CartResult:
    """Discard the current cart and its temporary restrictions."""
    data = await execute(ctx, "clear_cart", locals())
    return CartResult.model_validate(data).model_dump(exclude_none=True)


async def view_cart(ctx: Context) -> CartResult:
    """Inspect the current cart and its total."""
    data = await execute(ctx, "view_cart", locals())
    return CartResult.model_validate(data).model_dump(exclude_none=True)


async def preview_order(ctx: Context) -> OrderPreview:
    """Validate the cart and request a time-limited confirmation ID."""
    data = await execute(ctx, "preview_order", locals())
    return OrderPreview.model_validate(data).model_dump(exclude_none=True)


async def place_order(ctx: Context, confirmation_id: str) -> OrderPlacementResult:
    """Call preview_order first, show its complete cart preview and total, then get the user's explicit approval.

    Only after approval, pass the confirmation_id returned by that preview.
    Never infer approval from the original ordering request. If another
    confirmation is required, show the new preview and ask the user again.
    """
    data = await execute(ctx, "place_order", locals())
    return OrderPlacementResult.model_validate(data).model_dump(exclude_none=True)


async def list_orders(ctx: Context) -> OrderListResult:
    """List the authenticated user's order history."""
    data = await execute(ctx, "list_orders", locals())
    return OrderListResult.model_validate(data).model_dump(exclude_none=True)


async def track_order(ctx: Context, order_id: str) -> OrderStatusResult:
    """Read the current delivery status of an order."""
    data = await execute(ctx, "track_order", locals())
    return OrderStatusResult.model_validate(data).model_dump(exclude_none=True)


async def cancel_order(ctx: Context, order_id: str) -> OrderStatusResult:
    """Cancel an eligible order when the customer asks to cancel."""
    data = await execute(ctx, "cancel_order", locals())
    return OrderStatusResult.model_validate(data).model_dump(exclude_none=True)


class Endpoint:
    async def __call__(self, scope, receive, send):
        from main import current
        scheme, _, token = Headers(scope=scope).get("authorization", "").partition(" ")
        try:
            if scheme.lower() != "bearer" or not token:
                raise HTTPException(401)
            user = await run_in_threadpool(current, HTTPAuthorizationCredentials(
                scheme="Bearer", credentials=token))
        except HTTPException:
            response = JSONResponse({"error": "Bearer authentication required"}, 401,
                                    headers={"WWW-Authenticate": "Bearer"})
            return await response(scope, receive, send)
        scope["twiggy_uid"] = user.id
        await scope["app"].state.mcp(scope, receive, send)


endpoint = Endpoint()


@asynccontextmanager
async def lifespan(app):
    hosts = ["localhost", "127.0.0.1", "testserver", "[::1]"]
    hosts.extend(filter(None, os.getenv("RENDER_EXTERNAL_HOSTNAME", "").split(",")))
    security = TransportSecuritySettings(
        allowed_hosts=hosts + [h + ":*" for h in hosts],
        allowed_origins=[prefix + h + port for h in hosts for port in ("", ":*")
                         for prefix in ("http://", "https://")])
    server = FastMCP("Twiggy", stateless_http=True, json_response=True,
                     transport_security=security)
    for tool in (search_restaurants, get_menu, add_to_cart, update_cart_item,
                 replace_cart_item, remove_from_cart, clear_cart, view_cart,
                 preview_order, place_order, list_orders, track_order, cancel_order):
        server.add_tool(tool)
    app.state.mcp = server.streamable_http_app()
    async with server.session_manager.run():
        yield


@asynccontextmanager
async def connect(token):
    from main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 headers={"Authorization": f"Bearer {token}"}) as client:
        async with streamable_http_client("http://localhost/mcp", http_client=client) as streams:
            async with ClientSession(*streams[:2]) as session:
                await session.initialize()
                yield session


