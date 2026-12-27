import asyncio
import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from spot.server import make_app
from tests.fake_openai import FakeOpenAI

KEY = "sk-test-secret"
LATTE = {"item": "Latte", "options": {"size": "large", "milk": "oat milk"}}


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.fake = FakeOpenAI()
        self.openai = TestServer(self.fake.app)
        await self.openai.start_server()
        self.addAsyncCleanup(self.openai.close)
        self.seen = []
        self.state = {}
        await self.start()

    async def start(self, key=KEY, **timing):
        app = make_app(Path(self.dir.name), key, str(self.openai.make_url("")).rstrip("/"), **timing)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.page = await self.client.ws_connect("/ws")
        self.reader = asyncio.create_task(self.read(self.page))
        self.addCleanup(self.reader.cancel)
        await self.until(lambda: self.state)

    async def read(self, page):
        async for msg in page:
            self.assertNotIn(KEY, msg.data)
            event = json.loads(msg.data)
            self.seen.append(event)
            if event["type"] == "state":
                self.state = event

    async def until(self, check):
        for _ in range(300):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail(f"timed out; state {self.state}; model got {[e['type'] for e in self.fake.received]}")

    async def tell(self, type_, **fields):
        await self.page.send_json({"type": type_, **fields})

    async def start_voice(self):
        await self.tell("offer", sdp="v=0 offer\r\n")
        await self.until(lambda: self.state["mode"] == "voice")

    async def tool(self, call_id, name, args):
        await self.fake.send("response.created")
        await self.fake.done((call_id, name, args))
        await self.until(lambda: call_id in self.fake.outputs())
        return self.fake.outputs()[call_id]

    async def test_voice_call_setup(self):
        await self.start_voice()
        call = self.fake.calls[0]
        self.assertEqual(call["sdp"], "v=0 offer\r\n")
        self.assertEqual(call["auth"], f"Bearer {KEY}")
        self.assertEqual(call["session"]["model"], "gpt-realtime-2.1")
        self.assertEqual(call["session"]["output_modalities"], ["audio"])
        self.assertEqual(self.fake.sockets, ["call_id=rtc_1"])
        transcription = call["session"]["audio"]["input"]["transcription"]
        self.assertEqual(transcription, {"model": "gpt-transcribe", "languages": ["en"]})
        self.assertTrue(any(e["type"] == "answer" and e["sdp"] == "v=0 answer" for e in self.seen))
        self.assertEqual(self.fake.count("response.create"), 0)  # greet only once audio can be heard
        await self.tell("voice_ready")
        await self.until(lambda: self.fake.count("response.create") == 1)

    async def test_spoken_order_end_to_end(self):
        await self.start_voice()
        out = await self.tool("c1", "add_item", LATTE)
        self.assertEqual(out["order"]["total"], "$5.75")
        self.assertEqual(self.state["lines"][0]["name"], "Latte")
        out = await self.tool("f", "finish_order", {})
        self.assertIn("loyalty member", out["next"])
        self.assertEqual(self.state["view"], "member")
        self.assertIn("loyalty", (await self.tool("e", "review_order", {"name": "Sam"}))["error"])
        self.assertIn("review_order", (await self.tool("s", "skip_loyalty", {}))["next"])
        review = await self.tool("c2", "review_order", {"name": "Sam"})
        self.assertEqual(self.state["view"], "confirm")
        early = await self.tool("c3", "place_order", {"review_id": review["review_id"]})
        self.assertIn("wait", early["error"])
        await self.fake.send("input_audio_buffer.speech_started", item_id="u1")
        placed = await self.tool("c4", "place_order", {"review_id": review["review_id"]})
        self.assertEqual(placed["order_number"], 1)
        await self.until(lambda: self.state["view"] == "placed")
        orders = await (await self.client.get("/api/orders")).json()
        self.assertEqual([(o["number"], o["name"]) for o in orders], [(1, "Sam")])

    async def test_browsing_shows_the_menu_and_keeps_the_order(self):
        await self.start_voice()
        await self.tool("c1", "add_item", LATTE)
        out = await self.tool("c2", "show_menu", {"section": "food"})
        self.assertIn("Blueberry muffin", [i["name"] for i in out["items"]])
        self.assertEqual((self.state["view"], self.state["menu"]["section"]), ("menu", "food"))
        self.assertEqual(self.state["total"], "$5.75")
        out = await self.tool(
            "c3", "show_menu", {"section": "drinks", "tags": ["cold", "decaf", "not sweet"]}
        )
        self.assertIn("Nothing matches", out["note"])
        self.assertTrue(out["items"])
        log = (Path(self.dir.name) / "conversations.log").read_text()
        self.assertIn('"show_menu"', log)

    async def test_menu_puts_what_spot_names_first(self):
        await self.start_voice()
        await self.fake.send("response.output_audio_transcript.done", item_id="s0", transcript="A cold brew?")
        await self.tool("c1", "show_menu", {"section": "drinks"})
        self.assertEqual(self.state["menu"]["named"], [])
        for text in (
            "The iced caramel latte is sold out, but ",
            "the iced latte",
            " or cold brew, not a muffin",
        ):
            await self.fake.send("response.output_audio_transcript.delta", item_id="s1", delta=text)
        await self.until(lambda: self.state["menu"]["named"] == ["Iced latte", "Cold brew"])
        await self.fake.send("response.output_audio_transcript.done", item_id="s2", transcript="Which one?")
        await self.until(lambda: any(e.get("text") == "Which one?" for e in self.seen))
        self.assertEqual(self.state["menu"]["named"], ["Iced latte", "Cold brew"])
        path = self.state["menu"]["items"][0]["picture"]
        self.assertEqual((await self.client.get(path)).content_type, "image/jpeg")
        await self.tell("menu", section="food")
        await self.until(lambda: self.state["menu"]["section"] == "food")
        self.assertEqual(self.state["menu"]["named"], [])

    async def test_bad_tool_calls_are_answered_not_fatal(self):
        await self.start_voice()
        self.assertIn("error", await self.tool("c1", "no_such_tool", {}))
        self.assertIn("error", await self.tool("c2", "add_item", {"options": 3}))
        self.assertIn("error", await self.tool("c3", "add_item", {"item": "Latte", "options": [1]}))
        self.assertIn("error", await self.tool("c4", "show_menu", {"section": "food", "tags": 5}))
        self.assertEqual(self.state["lines"], [])

    async def test_interrupted_tool_call_is_not_run(self):
        await self.start_voice()
        await self.fake.done(("c1", "add_item", LATTE), status="cancelled")
        await self.until(lambda: "c1" in self.fake.outputs())
        self.assertIn("interrupted", self.fake.outputs()["c1"]["error"])
        self.assertEqual(self.state["lines"], [])

    async def test_one_response_at_a_time(self):
        await self.start_voice()
        await self.tell("voice_ready")
        await self.until(lambda: self.fake.count("response.create") == 1)
        await self.tell("text", text="hello")
        await self.until(lambda: self.fake.count("conversation.item.create") == 2)
        self.assertEqual(self.fake.count("response.create"), 1)
        await self.fake.done()
        await self.until(lambda: self.fake.count("response.create") == 2)

    async def test_buttons_tell_the_model(self):
        await self.start_voice()
        await self.tool("c1", "add_item", LATTE)
        await self.tell("quantity", line=1, quantity=3)
        await self.until(lambda: self.state["total"] == "$17.25")
        await self.until(lambda: any("$17.25" in n for n in self.fake.notes()))
        await self.tell("add", item="Cappuccino")
        await self.until(lambda: any("size" in n for n in self.fake.notes()))
        self.assertEqual(len(self.state["lines"]), 1)

    async def test_typing_without_a_microphone(self):
        await self.tell("text", text="a fruit cup please")
        await self.until(lambda: self.fake.count("response.create") == 1)
        self.assertEqual(self.fake.sockets, ["model=gpt-realtime-2.1"])
        self.assertEqual(self.fake.received[0]["session"]["output_modalities"], ["text"])
        await self.fake.send("response.output_text.done", item_id="a1", text="One fruit cup.")
        await self.until(lambda: any(e.get("text") == "One fruit cup." for e in self.seen))

    async def test_dropped_call_keeps_the_order_and_typing_resumes_it(self):
        await self.start_voice()
        await self.tool("c1", "add_item", LATTE)
        await self.fake.ws.close()
        await self.until(lambda: self.state["mode"] == "idle")
        self.assertIn("dropped", self.state["notice"])
        self.assertTrue(any(e["type"] == "hangup" for e in self.seen))
        self.fake.received.clear()
        await self.tell("text", text="and a muffin")
        await self.until(lambda: self.fake.received)
        self.assertIn("Latte", self.fake.received[0]["session"]["instructions"])

    async def test_outage_locks_the_order_until_retry(self):
        await self.tell("add", item="Fruit cup")
        await self.until(lambda: self.state["lines"])
        self.fake.status = 500
        await self.tell("offer", sdp="v=0")
        await self.until(lambda: self.state["offline"])
        self.assertIn("order at the counter", self.state["notice"])
        self.assertTrue(any(e["type"] == "hangup" for e in self.seen))  # lets go of the microphone
        await self.tell("remove", line=1)
        await self.tell("place", version=self.state["version"], name="Sam")
        await asyncio.sleep(0.1)
        self.assertEqual((len(self.state["lines"]), self.state["placed"]), (1, None))
        self.fake.status = 201
        await self.tell("retry")
        await self.until(lambda: not self.state["offline"])

    async def test_missing_key_is_an_outage(self):
        self.state = {}
        await self.start(key="")
        self.assertTrue(self.state["offline"])

    async def test_place_button(self):
        await self.tell("add", item="Fruit cup")
        await self.until(lambda: self.state["lines"])
        old = self.state["version"]
        await self.tell("quantity", line=1, quantity=2)
        await self.until(lambda: self.state["total"] == "$9.50")
        await self.tell("review")
        await self.until(lambda: self.state["view"] == "member")
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.tell("skip")
        await self.until(lambda: self.state["view"] == "confirm")
        self.assertIsNone(self.state["placed"])
        await self.tell("place", version=old, name="Sam")
        await self.until(lambda: "changed" in self.state["notice"])
        await self.tell("place", version=self.state["version"], name=" ")
        await self.until(lambda: "name" in self.state["notice"])
        for _ in range(2):  # a double click
            await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])
        await asyncio.sleep(0.05)
        self.assertEqual(len(await (await self.client.get("/api/orders")).json()), 1)
        self.assertEqual(self.state["placed"]["number"], 1)

    async def place_by_button(self):
        """Place an order while Spot is still speaking reply r1."""
        await self.start_voice()
        await self.tell("add", item="Fruit cup")
        await self.tell("review")
        await self.tell("skip")
        await self.until(lambda: self.state["view"] == "confirm")
        await self.fake.send("response.created", response={"id": "r1"})
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])

    async def test_spot_is_told_the_real_total_after_the_button(self):
        await self.place_by_button()
        await self.until(lambda: "placed the order" in self.fake.notes()[-1])
        self.assertIn("$4.75", self.fake.notes()[-1])
        self.assertNotIn("$0.00", self.fake.notes()[-1])

    async def test_spot_is_told_the_new_points_after_the_button(self):
        await self.give_points(60)
        await self.start_voice()
        await self.tell("add", item="Fruit cup")
        await self.tell("review")
        await self.tell("find", phone="2175550142")
        await self.until(lambda: self.state["view"] == "confirm")
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: "placed the order" in self.fake.notes()[-1])
        self.assertIn('"balance": 70', self.fake.notes()[-1])

    async def test_call_ends_once_the_goodbye_has_been_heard(self):
        await self.start(tick=0.02)
        await self.place_by_button()
        self.assertTrue(self.state["ending"])  # the page mutes the microphone
        await self.fake.send("output_audio_buffer.stopped", response_id="r1")  # not the goodbye yet
        await self.fake.done()
        await self.fake.send("response.created", response={"id": "r2"})
        await self.fake.done()  # written, but the customer is still hearing it
        await asyncio.sleep(0.8)
        self.assertEqual(self.state["mode"], "voice")
        await self.fake.send("output_audio_buffer.stopped", response_id="r2")
        await self.until(lambda: self.state["mode"] == "idle")
        self.assertTrue(any(e["type"] == "hangup" for e in self.seen))
        self.assertEqual((self.state["view"], self.state["notice"]), ("placed", ""))
        self.assertFalse(self.state["ending"])

    async def test_call_ends_even_without_a_goodbye(self):
        await self.start(tick=0.02)
        with patch("spot.session.GOODBYE", 0.2):
            await self.place_by_button()
        await self.until(lambda: self.state["mode"] == "idle")
        self.assertEqual(self.state["placed"]["number"], 1)

    async def test_starting_another_order_keeps_the_call(self):
        await self.start(tick=0.02)
        with patch("spot.session.GOODBYE", 0.4):
            await self.place_by_button()
        await self.tell("add", item="Fruit cup")
        await self.until(lambda: not self.state["placed"])
        self.assertFalse(self.state["ending"])
        await asyncio.sleep(0.6)
        self.assertEqual(self.state["mode"], "voice")

    async def test_analytics(self):
        self.assertEqual((await (await self.client.get("/api/analytics")).json())["orders"], 0)
        await self.place_by_button()
        data = await (await self.client.get("/api/analytics?days=1")).json()
        self.assertEqual((data["orders"], data["sales"], data["items"][0]["name"]), (1, 475, "Fruit cup"))
        for bad in ("2", "x", "-1", "99999999999"):
            self.assertEqual((await self.client.get(f"/api/analytics?days={bad}")).status, 400)
        elsewhere = {"Origin": "http://evil.example"}
        self.assertEqual((await self.client.get("/api/analytics", headers=elsewhere)).status, 403)

    async def test_demo_pages_say_so(self):
        for path in ("/", "/barista", "/analytics"):
            self.assertNotIn("Sample data", await (await self.client.get(path)).text())
        await self.start(demo=True)
        for path in ("/", "/barista", "/analytics"):
            self.assertIn("Sample data", await (await self.client.get(path)).text())

    async def test_silence_asks_then_ends_the_call(self):
        self.state = {}
        await self.start(ask_after=0.1, end_after=0.3, tick=0.02)
        await self.start_voice()
        await self.until(lambda: any("still there" in n for n in self.fake.notes()))
        await self.fake.done()
        await self.until(lambda: self.state["mode"] == "idle")
        self.assertIn("quiet", self.state["notice"])

    async def test_failed_replies_become_an_outage(self):
        await self.start_voice()
        await self.fake.done(status="failed")
        await self.until(lambda: "again" in self.state["notice"])
        await self.fake.done(status="failed")
        await self.until(lambda: self.state["offline"])

    async def ready_to_place(self):
        await self.start_voice()
        await self.tool("add", "add_item", LATTE)
        await self.tool("skip", "skip_loyalty", {})
        return (await self.tool("review", "review_order", {"name": "Sam"}))["review_id"]

    async def assert_not_placed(self, review_id):
        out = await self.tool("place", "place_order", {"review_id": review_id})
        self.assertIn("error", out)
        self.assertIsNone(self.state["placed"])

    async def test_reconnected_audio_is_not_a_yes(self):
        review = await self.ready_to_place()
        for _ in range(3):
            await self.tell("voice_ready")
        await self.assert_not_placed(review)
        self.assertEqual(sum("can hear you" in n for n in self.fake.notes()), 1)

    async def test_late_empty_transcript_is_not_a_yes(self):
        review = await self.ready_to_place()
        await self.fake.send(
            "conversation.item.input_audio_transcription.completed", item_id="u0", transcript=" "
        )
        await self.assert_not_placed(review)

    async def test_leaving_the_confirm_screen_withdraws_the_review(self):
        review = await self.ready_to_place()
        await self.fake.send("input_audio_buffer.speech_started", item_id="u1")
        await self.tell("order")
        await self.until(lambda: self.state["view"] == "order")
        await self.assert_not_placed(review)
        self.assertTrue(any("not ready to place" in n for n in self.fake.notes()))

    async def test_ended_call_cannot_place(self):
        review = await self.ready_to_place()
        await self.fake.send("input_audio_buffer.speech_started", item_id="u1")
        self.fake.hangup_delay = 0.3
        await self.tell("stop")
        await self.until(lambda: self.state["mode"] == "idle")
        await self.fake.done(("late", "place_order", {"review_id": review}))
        await asyncio.sleep(0.4)
        self.assertIsNone(self.state["placed"])

    async def test_saying_yes_and_pressing_place_agree(self):
        review = await self.ready_to_place()
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])
        self.assertEqual((await self.tool("p", "place_order", {"review_id": review}))["order_number"], 1)
        self.assertIn("already placed", (await self.tool("r", "review_order", {"name": "Sam"}))["error"])
        self.assertEqual(self.state["placed"]["number"], 1)

    async def test_model_can_quote_choices(self):
        await self.start_voice()
        out = await self.tool("c", "show_menu", {"section": "drinks"})
        oat = next(c for c in out["items"][0]["options"]["milk"] if c["name"] == "oat milk")
        self.assertEqual((oat["adds"], oat["contains"]), ("$0.75", ["oats"]))

    async def test_refused_reply_does_not_jam_typing(self):
        await self.tell("text", text="hi")
        await self.until(lambda: self.fake.count("response.create") == 1)
        sent = next(e for e in self.fake.received if e["type"] == "response.create")
        await self.fake.send(
            "error", error={"code": "rate_limit", "message": "x", "event_id": sent["event_id"]}
        )
        await self.until(lambda: "again" in self.state["notice"])
        await self.tell("text", text="hi again")
        await self.until(lambda: self.fake.count("response.create") == 2)

    async def test_refused_setup_is_an_outage(self):
        await self.tell("text", text="hi")
        await self.until(lambda: self.fake.received)
        await self.fake.send(
            "error", error={"code": "bad", "message": "x", "event_id": self.fake.received[0]["event_id"]}
        )
        await self.until(lambda: self.state["offline"])

    async def test_lost_connections_are_explained(self):
        await self.tell("text", text="hi")
        await self.until(lambda: self.fake.count("response.create") == 1)
        await self.fake.ws.close()
        await self.until(lambda: "send that again" in self.state["notice"])
        await self.start_voice()
        await self.tell("call_failed")
        await self.until(lambda: "dropped" in self.state["notice"])

    async def test_order_number_survives_a_look_at_the_menu(self):
        await self.test_place_button()
        await self.tell("menu", section="both")
        await self.until(lambda: self.state["view"] == "menu")
        await self.tell("order")
        await self.until(lambda: self.state["view"] == "placed")

    async def test_cut_off_reply_is_not_silent(self):
        await self.start_voice()
        await self.fake.done(("c1", "add_item", LATTE), status="incomplete")
        await self.until(lambda: "again" in self.state["notice"])
        self.assertEqual(self.state["lines"], [])

    async def test_long_tool_chain_ends_with_words(self):
        await self.start_voice()
        for n in range(9):
            await self.tool(f"c{n}", "add_item", {"item": "Fruit cup"})
        await self.until(lambda: self.fake.received[-1]["type"] == "response.create")
        self.assertEqual(self.fake.received[-1]["response"]["tool_choice"], "none")

    def log(self):
        """What was logged, without the times and ids, which are full of digits."""
        lines = (Path(self.dir.name) / "conversations.log").read_text().splitlines()
        return "\n".join(
            str({k: v for k, v in json.loads(e).items() if k not in ("at", "session")}) for e in lines
        )

    async def give_points(self, points):
        with sqlite3.connect(Path(self.dir.name) / "spot.db") as db:
            db.execute(
                "INSERT INTO member (phone, name, points, joined_at) VALUES ('2175550142','Sam',?,0)",
                (points,),
            )
        db.close()

    async def test_member_uses_points_by_voice(self):
        await self.give_points(60)
        await self.start_voice()
        await self.tool("a", "add_item", LATTE)
        await self.tool("f", "finish_order", {})
        await self.fake.send("input_audio_buffer.speech_started", item_id="u1")
        out = await self.tool("m", "find_member", {"phone": "217-555-0142"})
        self.assertEqual(out["member"], {"name": "Sam", "points": 60})
        self.assertIn("50 points", out["next"])
        self.assertEqual((self.state["view"], self.state["offers"][0]["item"]), ("points", "Latte"))
        # The words arrive after the lookup, and must still be private.
        await self.fake.send(
            "conversation.item.input_audio_transcription.completed",
            item_id="u1",
            transcript="Yes, two one seven, five five five, oh one four two",
        )
        self.assertIn("error", await self.tool("p", "use_points", {"reward": "drink"}))
        await self.fake.send("input_audio_buffer.speech_started", item_id="u2")
        out = await self.tool("p2", "use_points", {"reward": "drink"})
        self.assertEqual(out["order"]["total"], "$0.00")
        review = await self.tool("r", "review_order", {"name": "Sam"})
        self.assertEqual(self.state["reward"], {"label": "Free drink", "cost": 50, "price": "$5.75"})
        await self.fake.send("input_audio_buffer.speech_started", item_id="u3")
        out = await self.tool("o", "place_order", {"review_id": review["review_id"]})
        self.assertEqual(out["points"], {"used": 50, "earned": 0, "balance": 10})
        await self.until(lambda: self.state["placed"])
        self.assertEqual(self.state["placed"]["points"]["balance"], 10)
        self.assertIn("[loyalty step]", self.log())
        for leak in ("555-0142", "5550142", "five five five", "555"):
            self.assertNotIn(leak, self.log())

    async def test_joining_by_voice_reads_the_number_back(self):
        await self.start_voice()
        await self.tool("a", "add_item", LATTE)
        await self.tool("f", "finish_order", {})
        who = {"name": "Ana", "phone": "3125550199"}
        self.assertIn("read", (await self.tool("j1", "join_loyalty", who))["next"].lower())
        self.assertIn("read", (await self.tool("j2", "join_loyalty", who))["next"].lower())
        self.assertIsNone(self.state["member"])
        await self.fake.send("input_audio_buffer.speech_started", item_id="u1")
        wrong = {**who, "phone": "3125550188"}
        self.assertIn("read", (await self.tool("j3", "join_loyalty", wrong))["next"].lower())
        await self.fake.send("input_audio_buffer.speech_started", item_id="u2")
        self.assertEqual(
            (await self.tool("j4", "join_loyalty", wrong))["member"], {"name": "Ana", "points": 0}
        )
        self.assertEqual(self.state["name"], "Ana")
        self.assertNotIn("31255501", self.log())

    async def test_loyalty_buttons(self):
        await self.give_points(60)
        await self.tell("add", item="Fruit cup")
        await self.tell("review")
        await self.until(lambda: self.state["view"] == "member")
        await self.tell("find", phone="123")
        await self.until(
            lambda: any("10-digit" in e.get("text", "") for e in self.seen if e["type"] == "find_error")
        )
        await self.tell("find", phone="3125550199")
        await self.until(
            lambda: any("join" in e.get("text", "") for e in self.seen if e["type"] == "find_error")
        )
        await self.tell("find", phone="(217) 555-0142")
        await self.until(lambda: self.state["view"] == "confirm")  # 60 points can't buy food
        self.assertEqual((self.state["member"], self.state["name"]), ({"name": "Sam", "points": 60}, "Sam"))
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])
        self.assertEqual(self.state["placed"]["points"], {"used": 0, "earned": 10, "balance": 70})
        await self.tell("new_order")
        await self.until(lambda: self.state["view"] == "start")
        self.assertIsNone(self.state["member"])  # the next customer is someone else
        self.assertFalse((Path(self.dir.name) / "conversations.log").exists() and "5550" in self.log())

    async def test_reward_buttons(self):
        await self.give_points(150)
        await self.tell("add", item="Fruit cup")
        await self.tell("review")
        await self.tell("find", phone="2175550142")
        await self.until(lambda: self.state["view"] == "points")
        await self.tell("reward", choice="food")
        await self.until(lambda: self.state["view"] == "confirm")
        self.assertEqual(self.state["total"], "$0.00")
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])
        self.assertEqual(self.state["placed"]["points"]["balance"], 50)

    async def test_typed_number_is_not_sent_to_the_model(self):
        await self.give_points(60)
        await self.start_voice()
        await self.tool("a", "add_item", LATTE)
        await self.tell("review")
        await self.tell("find", phone="2175550142")
        await self.until(lambda: any("60 points" in n for n in self.fake.notes()))
        self.assertNotIn("0142", json.dumps(self.fake.received))

    async def at_points(self):
        await self.give_points(60)
        await self.start_voice()
        await self.tool("a", "add_item", LATTE)
        await self.tool("f", "finish_order", {})
        return await self.tool("m", "find_member", {"phone": "2175550142"})

    async def test_wrong_member_can_be_dropped(self):
        self.assertIn("Sam", (await self.at_points())["next"])
        await self.tool("s", "skip_loyalty", {})
        self.assertEqual((self.state["member"], self.state["name"]), (None, ""))
        await self.tell("not_me")
        await self.until(lambda: self.state["view"] == "member")

    async def test_next_customer_does_not_inherit_the_last(self):
        await self.give_points(60)
        await self.tell("add", item="Fruit cup")
        await self.tell("review")
        await self.tell("find", phone="2175550142")
        await self.until(lambda: self.state["view"] == "confirm")
        await self.tell("place", version=self.state["version"], name="Sam")
        await self.until(lambda: self.state["placed"])
        self.seen.clear()
        await self.tell("menu", section="food")
        await self.tell("add", item="Fruit cup")
        await self.until(lambda: self.state["lines"])
        self.assertEqual((self.state["member"], self.state["name"]), (None, ""))
        self.assertTrue(any(e["type"] == "cleared" for e in self.seen))
        await self.tell("review")
        await self.until(lambda: self.state["view"] == "member")

    async def test_no_way_of_saying_a_number_reaches_the_log(self):
        await self.start_voice()
        for n, text in enumerate(
            ("my number is 217 555", "0142", "two one seven, triple five, oh one four two")
        ):
            await self.fake.send(
                "conversation.item.input_audio_transcription.completed", item_id=f"u{n}", transcript=text
            )
        await self.tool("a", "add_item", LATTE)
        for n, text in enumerate(("217\u2011555\u20110142?", "Area code 217, then 555, then 0142.")):
            await self.fake.send("response.output_audio_transcript.done", item_id=f"s{n}", transcript=text)
        await self.fake.send(
            "response.output_audio_transcript.done", item_id="ok", transcript="2 lattes, $11.50."
        )
        await self.tool("f", "find_member", {"phone": "2175550142"})
        for leak in ("217", "555", "0142", "seven", "four"):
            self.assertNotIn(leak, self.log())
        self.assertIn("2 lattes, $11.50.", self.log())

    async def test_typing_a_name_late_approves_nothing(self):
        await self.ready_to_place()
        await self.tool("b", "add_item", {"item": "Fruit cup"})
        await self.tell("name", name="Ana")
        await self.until(lambda: self.state["name"] == "Ana")
        self.assertFalse(any("review_id is now" in n for n in self.fake.notes()))

    async def test_cannot_place_with_a_question_open(self):
        await self.start_voice()
        await self.tool("a", "add_item", LATTE)
        self.assertIn("Not yet", (await self.tool("p", "place_order", {"review_id": "x"}))["error"])

    async def test_talking_mid_step_carries_on_from_it(self):
        await self.tell("add", item="Fruit cup")
        await self.tell("review")
        await self.start_voice()
        self.assertIn(
            "loyalty member", self.fake.calls[0]["session"]["instructions"].split("Current step")[1]
        )
        await self.tell("voice_ready")
        await self.until(
            lambda: any("can hear you" in n and "loyalty member" in n for n in self.fake.notes())
        )

    async def test_losing_a_reward_is_explained(self):
        await self.at_points()
        await self.tell("reward", choice="drink")
        await self.until(lambda: self.state["reward"])
        await self.tool("b", "add_item", {"item": "Fruit cup"})
        self.assertIn("points", (await self.tool("x", "remove_item", {"line_id": 1}))["note"])
        self.assertIn("points", self.state["notice"])

    async def regular(self):
        """Sam has had an oat latte twice."""
        await self.give_points(60)
        with contextlib.closing(sqlite3.connect(Path(self.dir.name) / "spot.db")) as db, db:
            for number in (1, 2):
                db.execute("INSERT INTO orders VALUES (?,'Sam',575,0,1,1,0)", (number,))
                line = (number, "Latte", json.dumps(LATTE["options"]), 1, 575)
                db.execute("INSERT INTO order_line VALUES (?,?,?,?,?)", line)

    async def test_signing_in_first_shows_the_usuals(self):
        await self.regular()
        await self.tell("find", phone="2175550142")
        await self.until(lambda: self.state["view"] == "welcome")
        usual = self.state["suggested"]["usuals"][0]
        self.assertEqual((usual["name"], usual["price"], usual["times"]), ("Latte", "$5.75", 2))
        self.assertEqual(self.state["lines"], [])  # suggesting is not ordering
        await self.start_voice()
        await self.tell("voice_ready")
        await self.until(
            lambda: any("Hi Sam" in n and "Latte, large, oat milk" in n for n in self.fake.notes())
        )
        self.assertIn("past_orders", self.fake.calls[0]["session"]["instructions"])
        self.assertNotIn("0142", json.dumps([self.fake.calls, self.fake.received]))
        await self.tell("usual", item="Mocha")  # not one of theirs
        await self.tell("usual", item="Latte")
        await self.until(lambda: self.state["lines"])
        line = self.state["lines"][0]
        self.assertEqual((line["options"], self.state["total"]), (LATTE["options"], "$5.75"))
        await self.tell("review")  # already a member, so straight to the points question
        await self.until(lambda: self.state["view"] == "points")

    async def test_saying_a_number_first_offers_the_usual(self):
        await self.regular()
        await self.start_voice()
        self.assertEqual(self.state["view"], "start")  # the number box stays up during the call
        out = await self.tool("m", "find_member", {"phone": "2175550142"})
        self.assertIn("their usual: Latte, large, oat milk", out["next"])
        self.assertEqual(out["past_orders"]["usuals"][0]["options"], LATTE["options"])
        self.assertEqual((self.state["view"], self.state["lines"]), ("welcome", []))

    async def test_closing_the_wrong_profile_hides_its_orders(self):
        await self.regular()
        await self.tell("find", phone="2175550142")
        await self.until(lambda: self.state["view"] == "welcome")
        await self.tell("not_me")
        await self.until(lambda: self.state["view"] == "start")
        self.assertEqual((self.state["member"], self.state["suggested"]), (None, None))
        await self.tell("usual", item="Latte")
        await self.tell("add", item="Fruit cup")
        await self.until(lambda: self.state["lines"])
        self.assertEqual([l["name"] for l in self.state["lines"]], ["Fruit cup"])
        await self.tell("review")
        await self.until(lambda: self.state["view"] == "member")

    async def test_new_order_forgets_the_suggestions(self):
        await self.regular()
        await self.tell("find", phone="2175550142")
        await self.until(lambda: self.state["view"] == "welcome")
        await self.tell("new_order")
        await self.until(lambda: self.state["view"] == "start")
        await self.tell("order")
        await self.until(lambda: self.state["view"] == "order")

    async def test_unknown_number_at_the_start(self):
        await self.tell("find", phone="3125550199")
        await self.until(lambda: any(e["type"] == "find_error" for e in self.seen))
        self.assertIn("when you finish", next(e for e in self.seen if e["type"] == "find_error")["text"])

    async def test_greeting(self):
        await self.start_voice()
        await self.tell("voice_ready")
        await self.until(lambda: any("welcome to Spot Cafe" in n for n in self.fake.notes()))

    async def test_junk_from_the_page_is_ignored(self):
        for junk in (
            "nope",
            "[]",
            "{}",
            '{"type":"quantity","line":"x"}',
            '{"type":"text","text":7}',
            '{"type":"offer"}',
            '{"type":"add","item":{}}',
            '{"type":"place"}',
        ):
            await self.page.send_str(junk)
        await self.tell("add", item="Fruit cup")
        await self.until(lambda: self.state["lines"])

    async def test_foreign_sites_are_refused(self):
        evil = {"Origin": "http://evil.example"}
        self.assertEqual((await self.client.get("/ws", headers=evil)).status, 403)
        self.assertEqual(
            (await self.client.post("/api/orders/1", json={"done": True}, headers=evil)).status, 403
        )
        self.assertEqual((await self.client.get("/api/orders", headers={"Host": "evil.example"})).status, 403)

    async def test_barista_done_and_undo(self):
        await self.test_place_button()
        for done, left in ((True, 0), (False, 1)):
            self.assertEqual((await self.client.post("/api/orders/1", json={"done": done})).status, 200)
            self.assertEqual(len(await (await self.client.get("/api/orders")).json()), left)
        self.assertEqual((await self.client.post("/api/orders/9", json={"done": True})).status, 404)
        self.assertEqual((await self.client.post("/api/orders/1", data="x")).status, 400)


if __name__ == "__main__":
    unittest.main()
