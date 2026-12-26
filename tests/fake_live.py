"""A stand-in for OpenAI's Live API. Tests script what the voice and the helper model do."""

import asyncio
import json

from aiohttp import web


class FakeLive:
    def __init__(self):
        self.calls = []  # the body of each request to start a call
        self.received = []  # every event the server sent
        self.ws = None
        self.status = 201
        self.app = web.Application()
        self.app.router.add_post("/v1/live/sessions", self.call)
        self.app.router.add_get("/v1/live/sessions/{id}/attach", self.socket)

    async def call(self, request):
        self.calls.append(await request.json())
        if self.status >= 400:
            return web.json_response({"error": {"message": "nope"}}, status=self.status)
        answer = {"session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "v=0 answer"}}
        return web.json_response(answer, status=201)

    async def socket(self, request):
        self.ws = web.WebSocketResponse()
        await self.ws.prepare(request)
        async for msg in self.ws:
            event = json.loads(msg.data)
            self.received.append(event)
            if event["type"] == "session.close":
                await self.ws.send_json({"type": "session.closed"})
        return self.ws

    async def says(self, who, text, start):
        kind = {"Spot": "output", "Customer": "input"}[who]
        await self.ws.send_json(
            {
                "type": f"session.{kind}_transcript.delta",
                "delta": text,
                "start_ms": start,
                "end_ms": start + 200,
            }
        )

    async def helper(self, type_, **fields):
        await self.ws.send_json({"type": "response.event", "event": {"type": type_, **fields}})

    async def tool(self, name, /, **arguments):
        """The helper model calls one tool. Returns the server's result."""
        call_id = f"call_{len(self.received)}_{name}"
        item = {
            "type": "function_call",
            "call_id": call_id,
            "name": name,
            "arguments": json.dumps(arguments),
        }
        await self.helper("response.created", response={"id": "resp_1"})
        await self.helper("response.output_item.done", item=item)
        await self.helper("response.completed", response={"status": "completed", "output": []})
        for _ in range(200):
            for e in self.received:
                if e["type"] == "response.item.create" and e["item"].get("call_id") == call_id:
                    return json.loads(e["item"]["output"])
            await asyncio.sleep(0.01)
        raise AssertionError(f"no result for {name}")

    def count(self, type_):
        return sum(e["type"] == type_ for e in self.received)
