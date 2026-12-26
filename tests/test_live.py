import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from spot.server import make_app
from tests.fake_live import FakeLive


class LiveTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        pause = patch("spot.live.PAUSE", 0.05)
        pause.start()
        self.addCleanup(pause.stop)
        self.fake = FakeLive()
        openai = TestServer(self.fake.app)
        await openai.start_server()
        self.addAsyncCleanup(openai.close)
        app = make_app(
            Path(self.dir.name), "sk-test", str(openai.make_url("")).rstrip("/"), live=True, tick=0.02
        )
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        self.state, self.lines = {}, {}
        self.page = await client.ws_connect("/ws")
        reader = asyncio.create_task(self.read())
        self.addCleanup(reader.cancel)

    async def read(self):
        async for msg in self.page:
            event = json.loads(msg.data)
            if event["type"] == "state":
                self.state = event
            elif event["type"] == "line":
                self.lines[event["id"]] = (event["role"], event["text"])

    async def until(self, check):
        for _ in range(300):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail(f"timed out; state {self.state}; sent {[e['type'] for e in self.fake.received]}")

    async def tell(self, type_, **fields):
        await self.page.send_json({"type": type_, **fields})

    async def call(self):
        await self.tell("offer", sdp="v=0 offer\r\n")
        await self.until(lambda: self.state.get("mode") == "voice" and self.fake.ws)

    async def to_read_back(self):
        await self.call()
        await self.fake.says("Customer", "A fruit cup, that's all. No loyalty. I'm Sam.", 1000)
        await self.fake.tool("add_item", item="Fruit cup", options={"warmed": "none"})
        await self.fake.tool("skip_loyalty")
        return (await self.fake.tool("review_order", name="Sam"))["review_id"]

    async def test_starts_a_call(self):
        await self.call()
        session = self.fake.calls[0]["session"]
        self.assertEqual(session["model"], "gpt-live-1.2")
        self.assertEqual(session["delegation"]["responses"]["model"], "gpt-6-luna")
        self.assertIn("Latte", session["instructions"])
        await self.tell("voice_ready")
        await self.until(lambda: self.fake.count("session.instructions.append"))
        self.assertIn("welcome to Spot Cafe", self.fake.received[-1]["content"])

    async def test_refused_call(self):
        self.fake.status = 500
        await self.tell("offer", sdp="v=0 offer\r\n")
        await self.until(lambda: self.state.get("offline"))

    async def test_places_only_after_an_answer_to_the_read_back(self):
        review = await self.to_read_back()
        self.assertIn("error", await self.fake.tool("place_order", review_id=review))
        await self.fake.says("Customer", " thanks", 1300)  # the end of what they said before the read-back
        self.assertIn("error", await self.fake.tool("place_order", review_id=review))
        await self.fake.says("Spot", "One fruit cup, $4.75. Shall I place it?", 5000)
        await self.fake.says("Customer", "Sam", 4000)  # heard late, but said before the read-back
        self.assertIn("error", await self.fake.tool("place_order", review_id=review))
        await self.fake.says("Spot", "Shall I place it?", 8000)
        await self.fake.says("Customer", "Yes", 9000)
        self.assertEqual((await self.fake.tool("place_order", review_id=review))["order_number"], 1)

    async def test_hangs_up_after_the_goodbye_but_not_after_a_filler(self):
        review = await self.to_read_back()
        await self.fake.says("Spot", "Shall I place it?", 5000)
        await self.fake.says("Customer", "Yes", 6000)
        await self.fake.says("Spot", "Placing it now.", 7000)
        await self.fake.tool("place_order", review_id=review)
        await asyncio.sleep(0.3)
        self.assertEqual(self.state["mode"], "voice")
        await self.fake.helper("response.created", response={"id": "resp_2"})
        await self.fake.helper("response.completed", response={"status": "completed"})
        await self.fake.says("Spot", "You're order 1. Goodbye!", 7300)
        await self.until(lambda: self.state["mode"] == "idle")
        self.assertTrue(self.fake.count("session.close"))

    async def test_suggestions_bring_the_menu_back(self):
        await self.call()
        await self.fake.tool("add_item", item="Butter croissant")
        await self.fake.says("Spot", "One butter croissant is in. Would you like a fruit cup?", 1000)
        await asyncio.sleep(0.1)
        self.assertEqual(self.state["view"], "order")  # one suggestion isn't browsing
        await self.fake.says("Spot", "There's also the almond croissant and the chocolate chip cookie.", 5000)
        await self.until(lambda: self.state["view"] == "menu")
        self.assertEqual(self.state["menu"]["named"], ["Almond croissant", "Chocolate chip cookie"])
        self.assertEqual(self.state["menu"]["section"], "food")

    async def test_lines_are_put_together_from_pieces(self):
        await self.call()
        await self.fake.says("Customer", "A lat", 1000)
        await self.fake.says("Customer", "te please", 1200)
        await self.fake.says("Spot", "What size?", 2000)
        await self.until(lambda: ("Spot", "What size?") in self.lines.values())
        self.assertEqual(list(self.lines.values()), [("Customer", "A latte please"), ("Spot", "What size?")])

    async def test_button_goes_to_the_helper_with_the_real_total(self):
        await self.to_read_back()
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])
        await self.until(lambda: "placed the order" in str(self.fake.received[-2:]))
        self.assertIn("$4.75", str(self.fake.received[-2:]))
        self.assertEqual(self.fake.received[-1]["type"], "response.create")

    async def test_a_confused_helper_is_stopped(self):
        await self.call()
        for _ in range(12):
            result = await self.fake.tool("show_menu", section="food")
        self.assertIn("Too many steps", result["error"])
        self.assertLess(self.fake.count("response.create"), 12)


if __name__ == "__main__":
    unittest.main()
