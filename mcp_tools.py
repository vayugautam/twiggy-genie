"""Official Streamable HTTP server with per-request bearer identity."""
from contextlib import asynccontextmanager
import os

import httpx
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

import commerce
from commerce import Constraints


async def execute(ctx, name, args):
    uid = ctx.request_context.request.scope["twiggy_uid"]
    args = {k: (v.model_dump(exclude_none=True) if isinstance(v, BaseModel) else v)
            for k, v in args.items() if k != "ctx" and v is not None}
    try:
        if name == "search_restaurants":
            cart = await run_in_threadpool(commerce.call, uid, "view_cart", {})
            if cart["items"]:
                args["restaurant_id"] = cart["items"][0]["restaurant_id"]
        return await run_in_threadpool(commerce.call, uid, name, args)
    except HTTPException as exc:
        return {"error": exc.detail}


async def search_restaurants(ctx: Context, q: str = "", max_price: int | None = None,
                             max_eta_minutes: int | None = None, min_spice_level: int = 1,
                             diet: str | None = None, excluded_allergens: list[str] = [],
                             limit: int = 5) -> dict[str, object]:
    """Find open restaurants and matching dishes in the account city. Prices in INR."""
    return await execute(ctx, "search_restaurants", locals())


async def get_menu(ctx: Context, restaurant_id: str, q: str = "", max_price: int | None = None,
                   max_eta_minutes: int | None = None, min_spice_level: int = 1,
                   diet: str | None = None, excluded_allergens: list[str] = [],
                   limit: int = 25) -> dict[str, object]:
    """Read matching dishes for a restaurant such as R001."""
    return await execute(ctx, "get_menu", locals())


async def add_to_cart(ctx: Context, dish_id: str, quantity: int = 1,
                      constraints: Constraints | None = None) -> dict[str, object]:
    """Add a dish such as D0001 with the user's temporary restrictions."""
    return await execute(ctx, "add_to_cart", locals())


async def update_cart_item(ctx: Context, dish_id: str, quantity: int,
                           constraints: Constraints | None = None) -> dict[str, object]:
    """Set the absolute quantity of a dish already in the cart."""
    return await execute(ctx, "update_cart_item", locals())


async def remove_from_cart(ctx: Context, dish_id: str) -> dict[str, object]:
    """Remove a dish from the active cart."""
    return await execute(ctx, "remove_from_cart", locals())


async def clear_cart(ctx: Context) -> dict[str, object]:
    """Discard the current cart and its temporary restrictions."""
    return await execute(ctx, "clear_cart", locals())


async def view_cart(ctx: Context) -> dict[str, object]:
    """Inspect the current cart and its total."""
    return await execute(ctx, "view_cart", locals())


async def preview_order(ctx: Context) -> dict[str, object]:
    """Validate the cart and request a time-limited confirmation ID."""
    return await execute(ctx, "preview_order", locals())


async def place_order(ctx: Context, confirmation_id: str) -> dict[str, object]:
    """Only after explicit human approval. Ask again for any extra confirmation."""
    return await execute(ctx, "place_order", locals())


async def list_orders(ctx: Context) -> dict[str, object]:
    """List the authenticated user's order history."""
    return await execute(ctx, "list_orders", locals())


async def track_order(ctx: Context, order_id: str) -> dict[str, object]:
    """Read the current delivery status of an order."""
    return await execute(ctx, "track_order", locals())


async def cancel_order(ctx: Context, order_id: str) -> dict[str, object]:
    """Cancel an eligible order when the customer asks to cancel."""
    return await execute(ctx, "cancel_order", locals())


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
                 remove_from_cart, clear_cart, view_cart, preview_order, place_order,
                 list_orders, track_order, cancel_order):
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


