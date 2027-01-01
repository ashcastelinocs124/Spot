import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from spot.consultant import ConsultantError, consult, fact_sheet, numbers
from spot.demo import NAMES, fill
from spot.server import make_app
from spot.shop import Shop
from tests import test_stats
from tests.fake_openai import FakeOpenAI

NOW = test_stats.NOW
MENU = Path(__file__).parent.parent / "spot" / "menu.json"
FACTS = {"f1": "Latte: 1,320 sold", "f2": "8 am to 9 am: 11.3 orders on an average day"}


def advice(text="Try a morning offer.", facts=("f1",), questions=("Why?", "What next?", "Who comes back?")):
    one = {"title": "Sell more", "advice": text, "facts": list(facts)}
    return {"suggestions": [one] * 3, "questions": list(questions)}


class FactSheetTest(unittest.TestCase):
    setUp, order = test_stats.StatsTest.setUp, test_stats.StatsTest.order

    def facts(self, days=30, now=NOW):
        return list(fact_sheet(self.shop.db, days, now)[1].values())

    def test_no_orders(self):
        self.assertEqual(fact_sheet(self.shop.db, 7, NOW), (0, {}))

    def test_known_orders(self):
        sunday = datetime(2026, 12, 20, 9, 0)
        self.order(sunday, ("Latte", 400, 1))
        self.order(sunday, ("Latte", 400, 2), ("Fruit cup", 500, 1))
        self.order(NOW, ("Old special", 300, 1))  # today, and no longer on the menu
        facts = self.facts(7)
        for fact in (
            "The last 7 days: $20.00 in sales from 3 orders, $6.67 average order",
            "Sunday (just one): 2 orders, $17.00 in sales",
            "Monday (just one): 0 orders, $0.00 in sales",
            "Drinks without food: 1 of 3 orders (33%), $4.00 average order",
            "Drinks and food together: 1 of 3 orders (33%), $13.00 average order",
            "Latte and Fruit cup together: 1 order",
            "After 2 pm: 1 of 3 orders (33%)",
            "Guests: 3 of 3 orders (100%), $6.67 average order",
        ):
            self.assertIn(fact, facts)
        self.assertTrue(any(f.startswith("Latte (drinks") and f.endswith("3 sold") for f in facts))
        self.assertFalse(
            any(f.startswith(("Friday", "Saturday")) for f in facts)
        )  # today, and before opening

    def test_says_nothing_about_who_the_customers_are(self):
        fill(self.shop, NOW)
        for days in (1, 7, 30):
            text = " ".join(self.facts(days))
            for name in NAMES:
                self.assertNotRegex(text, rf"\b{name}\b")
            self.assertNotIn("217555", text)

    def test_quiet_members(self):
        for phone, ago in (("2175550142", 20), ("2175550143", 2)):
            member = self.shop.join("Sam", phone)[0]["id"]
            self.order(NOW - timedelta(days=ago), ("Latte", 400, 1), member_id=member, used=0, earned=10)
        self.assertIn(
            "Members with no order in the last 14 days: 1 of 2 who have ever ordered", self.facts(7)
        )


class ConsultTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeOpenAI()
        self.openai = TestServer(self.fake.app)
        await self.openai.start_server()
        self.addAsyncCleanup(self.openai.close)
        self.url = str(self.openai.make_url("")).rstrip("/")
        self.http = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)

    def ask(self, *args, **more):
        return consult(self.http, "sk-test", self.url, FACTS, *args, **more)

    def test_numbers(self):
        self.assertEqual(numbers("$1,320.00, 46% and 11.3 at 8 am."), {1320, 46, 11.3, 8})

    async def test_facts_come_back_in_spots_words(self):
        self.fake.replies = [advice("You sold 1320 lattes.", ["f1", "f1"])]
        reply = await self.ask()
        self.assertEqual(reply["suggestions"][0]["facts"], ["Latte: 1,320 sold"])
        self.assertFalse(self.fake.asked[0]["store"])

    async def test_made_up_numbers_and_facts_are_turned_down(self):
        for bad in (
            advice("You could sell 40% more."),
            advice(facts=["f9"]),
            advice(facts=[]),
            advice(questions=["Why did 77 people leave?", "b", "c"]),
            {**advice(), "suggestions": []},
            "not json",
        ):
            with self.subTest(bad=bad):
                self.fake.replies, self.fake.asked = [bad, advice()], []
                await self.ask()
                self.assertEqual(len(self.fake.asked), 2)  # told what was wrong, then tried again
                self.fake.replies = [bad, bad]
                with self.assertRaises(ConsultantError):
                    await self.ask()

    async def test_question_can_bring_its_own_number_and_earlier_talk(self):
        self.fake.replies = [{"answer": "I can't tell what 5 dollars off would do.", "facts": []}]
        reply = await self.ask("What if I took 5 dollars off?", history=[("Hi?", "Hello.")])
        self.assertEqual(reply["facts"], [])
        said = [m["content"] for m in self.fake.asked[0]["input"]]
        self.assertEqual(said[1:], ["Hi?", "Hello.", "What if I took 5 dollars off?"])

    async def test_outage(self):
        self.fake.status = 500
        with self.assertRaises(ConsultantError):
            await self.ask()

    async def start(self, full, key="sk-test"):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        if full:
            shop = Shop(Path(folder.name) / "spot.db", MENU)
            fill(shop)
            shop.close()
        client = TestClient(TestServer(make_app(Path(folder.name), key, self.url)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_page_request(self):
        client = await self.start(full=True)
        self.fake.replies = [advice(), {"answer": "Yes.", "facts": ["f1"]}]
        reply = await (await client.post("/api/consultant", json={"days": 30})).json()
        self.assertIn("The last 30 days", reply["suggestions"][0]["facts"][0])
        reply = await (await client.post("/api/consultant", json={"days": 30, "question": " Busy? "})).json()
        self.assertEqual(reply["answer"], "Yes.")
        for bad in (
            {},
            [],
            {"days": 2},
            {"days": True},
            {"days": 7, "question": " "},
            {"days": 7, "question": "x" * 301},
            {"days": 7, "question": 5},
            {"days": 7, "question": "a", "history": [1]},
            {"days": 7, "question": "a", "history": [[1, 2]]},
        ):
            self.assertEqual((await client.post("/api/consultant", json=bad)).status, 400, bad)
        elsewhere = {"Origin": "http://evil.example"}
        r = await client.post("/api/consultant", json={"days": 30}, headers=elsewhere)
        self.assertEqual(r.status, 403)
        self.assertEqual(len(self.fake.asked), 2)
        self.fake.status = 500
        self.assertEqual((await client.post("/api/consultant", json={"days": 30})).status, 502)

    async def test_too_few_orders_or_no_key_never_asks_openai(self):
        client = await self.start(full=False)
        reply = await (await client.post("/api/consultant", json={"days": 7})).json()
        self.assertEqual(reply, {"orders": 0, "needed": 50})
        client = await self.start(full=True, key="")
        self.assertEqual((await client.post("/api/consultant", json={"days": 30})).status, 502)
        self.assertEqual(self.fake.asked, [])


if __name__ == "__main__":
    unittest.main()
