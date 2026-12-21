"""Run against the deployed simulator. Creates one isolated evaluator account."""
import asyncio
import sys
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(base):
    async with httpx.AsyncClient(base_url=base, timeout=100) as client:
        assert (await client.get("/health")).json()["status"] == "ok"
        assert "Twiggy" in (await client.get("/")).text
        assert (await client.post("/mcp")).status_code == 401
        token = (await client.post("/api/eval/token", json={"budget": 1000})).raise_for_status().json()["token"]
        client.headers["authorization"] = "Bearer " + token
        async with streamable_http_client(base+"/mcp", http_client=client) as streams:
            async with ClientSession(*streams[:2]) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                assert len(names) >= 12
                result = await session.call_tool("get_menu", {"restaurant_id":"R001"})
                assert any(d["id"] == "D0001" for d in result.structuredContent["items"])
                print("Authenticated menu and",len(names),"MCP tools verified")
        async def chat(text):
            r = await client.post("/api/chat", json={"message":text})
            return r.raise_for_status().json()
        assert (await chat("order D0001"))["confirm"]
        assert (await chat("make it two"))["data"]["total"] == 686
        assert (await chat("yes"))["data"]["status"] == "PLACED"
        assert (await chat("cancel it"))["data"]["status"] == "CANCELLED"
        assert len((await client.get("/api/orders")).json()["orders"]) == 1
        print("Simulated checkout, quantity edit, cancellation and history verified")


if __name__ == "__main__":
    asyncio.run(check(sys.argv[1].rstrip("/")))
