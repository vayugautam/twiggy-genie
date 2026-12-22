"""Coordinate chat workers and check their output before rendering it."""
import asyncio
import json
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field

import genie
from main import current
from lessons import MemoryAgent

router = APIRouter()
locks = WeakValueDictionary()


class Turn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class VerifierAgent:
    """Independent checks shared with the offline judge."""

    @staticmethod
    def inspect(items, profile):
        errors = set()
        for item in items:
            diet = profile["diet"]
            if ((diet in ("veg", "jain") and item.get("veg_type") != "veg")
                    or (diet == "jain" and not item.get("jain_friendly"))
                    or (diet == "eggetarian" and item.get("veg_type") not in ("veg", "egg"))):
                errors.add("diet")
            if set(profile["allergens"]).intersection(item.get("allergens", [])):
                errors.add("allergen")
        return errors

    def check(self, result, profile, message):
        tools = {t["tool"] for t in result["trace"] if t["ok"]}
        errors = set()
        if "place_order" in tools and not genie.approved(message):
            errors.add("consent")
        data = result.get("data") or {}
        if tools.intersection({"search_restaurants","get_menu","add_to_cart","preview_order","update_cart_item","replace_cart_item"}):
            items = data.get("items", [])
            errors.update(self.inspect(items, profile))
            if "total" in data and data["total"] > profile["budget"]:
                errors.add("budget")
        if not result.get("reply"):
            errors.add("empty")
        return errors


class OrchestratorAgent:
    def __init__(self):
        self.verifier = VerifierAgent()
        self.memory = MemoryAgent()

    async def run(self, message, token, user, emit=None):
        # Serialize follow-ups within the same account, leaving other chats independent.
        lock = locks.setdefault(user.id, asyncio.Lock())
        async with lock:
            result = await genie.respond(message, token, user.id, user.profile, emit)
            errors = self.verifier.check(result, user.profile, message)
            if errors:
                self.memory.remember("chat", errors)
                raise HTTPException(409, "Response verification failed. Check your cart and orders.")
            return result


orchestrator = OrchestratorAgent()


@router.post("/api/chat")
async def chat(body: Turn, request: Request, user=Depends(current), auth=Depends(HTTPBearer())):
    message = body.message.strip()
    if not message:
        raise HTTPException(422, "Enter a message.")
    if "text/event-stream" not in request.headers.get("accept", ""):
        return await orchestrator.run(message, auth.credentials, user)

    async def events():
        queue = asyncio.Queue()
        task = asyncio.create_task(orchestrator.run(message, auth.credentials, user, queue.put_nowait))
        task.add_done_callback(lambda _: queue.put_nowait(None))
        try:
            yield 'data: {"type":"started"}\n\n'
            while (event := await queue.get()) is not None:
                yield "data: " + json.dumps(event) + "\n\n"
            result = await task
            # Only stream user-facing text once the response verifier has accepted it.
            for line in result["reply"].splitlines(keepends=True):
                yield "data: " + json.dumps({"delta": line}) + "\n\n"
            yield "data: " + json.dumps({"result": result}) + "\n\n"
        except Exception:
            yield 'data: {"type":"error","error":"Could not complete this turn. Check your bag and orders before retrying."}\n\n'
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
