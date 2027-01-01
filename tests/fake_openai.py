"""A stand-in for OpenAI's Realtime API. Tests script what the model does."""

import asyncio
import json

from aiohttp import web


class FakeOpenAI:
    def __init__(self):
        self.calls = []  # {"sdp", "session", "auth"} per voice call
        self.sockets = []  # query string per WebSocket
        self.received = []  # every event the server sent
        self.ws = None
        self.status = 201
        self.hangup_delay = 0
        self.script = None  # async fn(fake, event), run on each event received
        self.replies = []  # what the consultant's model says, in order
        self.asked = []  # body of each consultant request
        self.app = web.Application()
        self.app.router.add_post("/v1/responses", self.respond)
        self.app.router.add_post("/v1/realtime/calls", self.call)
        self.app.router.add_post("/v1/realtime/calls/{id}/hangup", self.hangup)
        self.app.router.add_get("/v1/realtime", self.socket)

    async def respond(self, request):
        self.asked.append(await request.json())
        if self.status >= 400:
            return web.Response(status=self.status)
        said = self.replies.pop(0)
        content = [{"type": "output_text", "text": said if isinstance(said, str) else json.dumps(said)}]
        return web.json_response({"output": [{"type": "reasoning"}, {"type": "message", "content": content}]})

    async def hangup(self, request):
        await asyncio.sleep(self.hangup_delay)
        return web.Response()

    async def call(self, request):
        form = await request.post()
        self.calls.append(
            {
                "sdp": bytes(form["sdp"]).decode(),
                "session": json.loads(form["session"]),
                "auth": request.headers["Authorization"],
            }
        )
        if self.status >= 400:
            return web.json_response({"error": {"message": "nope"}}, status=self.status)
        return web.Response(
            text="v=0 answer", status=self.status, headers={"Location": "/v1/realtime/calls/rtc_1"}
        )

    async def socket(self, request):
        if self.status >= 400:
            return web.Response(status=self.status)
        self.ws = web.WebSocketResponse()
        await self.ws.prepare(request)
        self.sockets.append(request.query_string)
        async for msg in self.ws:
            event = json.loads(msg.data)
            self.received.append(event)
            if self.script:
                await self.script(self, event)
        return self.ws

    async def send(self, type_, **fields):
        await self.ws.send_json({"type": type_, **fields})

    async def done(self, *calls, status="completed"):
        """End a response. Each call is (call_id, tool name, arguments)."""
        await self.send(
            "response.done",
            response={
                "status": status,
                "output": [
                    {
                        "type": "function_call",
                        "status": "completed",
                        "call_id": i,
                        "name": n,
                        "arguments": json.dumps(a),
                    }
                    for i, n, a in calls
                ],
            },
        )

    def outputs(self):
        return {
            e["item"]["call_id"]: json.loads(e["item"]["output"])
            for e in self.received
            if e["type"] == "conversation.item.create" and e["item"]["type"] == "function_call_output"
        }

    def notes(self):
        return [
            e["item"]["content"][0]["text"]
            for e in self.received
            if e["type"] == "conversation.item.create" and e["item"].get("role") == "system"
        ]

    def count(self, type_):
        return sum(e["type"] == type_ for e in self.received)
