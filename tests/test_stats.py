import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from spot.demo import fill
from spot.shop import Shop
from spot.stats import summary

MENU = Path(__file__).parent.parent / "spot" / "menu.json"
NOW = datetime(2026, 12, 25, 15, 0)  # a Friday


class StatsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.shop = Shop(Path(self.dir.name) / "spot.db", MENU)
        self.addCleanup(self.shop.close)

    def order(self, when, *lines, minutes=None, **points):
        """Each line is (item, price in cents, quantity)."""
        lines = [{"name": n, "unit_cents": c, "quantity": q, "options": {}} for n, c, q in lines]
        with patch("spot.shop.time.time", return_value=when.timestamp()):
            number = self.shop.save("Guest", lines, **points)
        if minutes is not None:
            with self.shop.db as db:
                done = when.timestamp() + minutes * 60
                db.execute("UPDATE orders SET done_at = ? WHERE number = ?", (done, number))

    def test_empty(self):
        for days in (1, 7, 30):
            s = summary(self.shop.db, days, NOW)
            self.assertEqual((s["orders"], s["sales"], s["before"], s["make_minutes"]), (0, 0, None, None))

    def test_adds_up_by_day_and_section(self):
        self.order(NOW - timedelta(days=6, hours=14), ("Latte", 400, 2), ("Fruit cup", 475, 1))  # 1 am
        self.order(NOW - timedelta(days=6, hours=16), ("Latte", 9900, 1))  # 11 pm the day before: too old
        self.order(NOW, ("Old special", 300, 1))
        s = summary(self.shop.db, 7, NOW)
        self.assertEqual((s["orders"], s["sales"]), (2, 1575))
        self.assertEqual([r["at"] for r in s["series"]][::6], ["2026-12-19", "2026-12-25"])
        self.assertEqual(s["series"][0], {"at": "2026-12-19", "drinks": 800, "food": 475, "other": 0})
        self.assertEqual(s["series"][6]["other"], 300)  # no longer on the menu, still counted
        self.assertEqual(next((i["name"], i["sold"]) for i in s["items"]), ("Latte", 2))

    def test_free_rewards_are_not_sales(self):
        member = self.shop.join("Sam", "2175550142")[0]["id"]
        with self.shop.db as db:
            db.execute("UPDATE member SET points = 60")
        self.order(
            NOW, ("Latte", 475, 1), ("Fruit cup", 475, 1), discount=475, member_id=member, used=50, earned=10
        )
        s = summary(self.shop.db, 1, NOW)
        self.assertEqual((s["sales"], s["rewards"], s["member_orders"]), (475, 1, 1))
        self.assertEqual((s["series"][0]["drinks"], s["series"][0]["food"]), (0, 475))

    def test_today_compares_with_the_same_time_last_week(self):
        week = NOW - timedelta(days=7)
        self.order(week - timedelta(hours=1), ("Latte", 400, 1))
        self.order(week + timedelta(hours=1), ("Latte", 400, 5))  # later than now, so not compared yet
        self.order(NOW - timedelta(hours=2), ("Latte", 400, 2))
        s = summary(self.shop.db, 1, NOW)
        self.assertEqual((s["sales"], s["before"]), (800, {"orders": 1, "sales": 400}))
        self.assertEqual([r["at"] for r in s["series"]], [13])
        self.assertIsNone(summary(self.shop.db, 7, NOW)["before"])  # Spot was not open for all of it

    def test_hours_average_over_the_days_open(self):
        self.order(NOW - timedelta(days=1), ("Latte", 400, 1))
        self.order(NOW - timedelta(days=1), ("Latte", 400, 1))
        self.order(NOW - timedelta(hours=2), ("Latte", 400, 1))
        hours = summary(self.shop.db, 30, NOW)["hours"]
        self.assertEqual(hours, [{"at": 13, "orders": 0.5}, {"at": 14, "orders": 0}, {"at": 15, "orders": 1}])

    def test_one_forgotten_order_does_not_spoil_time_to_make(self):
        for minutes in (3, 5, 900):
            self.order(NOW - timedelta(hours=16), ("Latte", 400, 1), minutes=minutes)
        self.order(NOW, ("Latte", 400, 1))
        self.assertEqual(summary(self.shop.db, 7, NOW)["make_minutes"], 5)

    def test_customers_with_the_same_name_stay_apart(self):
        a = self.shop.join("Sam", "2175550142")[0]["id"]
        b = self.shop.join("Sam", "2175550107")[0]["id"]
        self.order(NOW - timedelta(days=2), ("Latte", 400, 1), member_id=a)
        self.order(NOW - timedelta(days=1), ("Mocha", 450, 3), member_id=b)
        self.order(NOW, ("Latte", 400, 1), ("Fruit cup", 475, 1), member_id=a)
        self.order(NOW, ("Latte", 400, 1))
        s = summary(self.shop.db, 7, NOW)
        first = {
            "name": "Sam",
            "ends": "42",
            "orders": 2,
            "spent": 1275,
            "usual": "Latte",
            "last": "2026-12-25",
        }
        self.assertEqual(s["customers"][0], first)
        self.assertEqual([c["ends"] for c in s["customers"]], ["42", "07"])
        self.assertEqual((s["members"], s["returning"], s["member_orders"]), (2, 1, 3))
        self.assertNotIn("55501", str(s))

    def test_demo_orders_are_consistent(self):
        fill(self.shop, NOW)
        s = summary(self.shop.db, 30, NOW)
        self.assertGreater(s["orders"], 1000)
        self.assertIsNotNone(s["before"])
        self.assertEqual(s["sales"], sum(r["drinks"] + r["food"] + r["other"] for r in s["series"]))
        self.assertEqual(len(self.shop.orders()), 2)
        self.assertEqual({h["at"] for h in s["hours"]}, set(range(7, 18)))
        wrong = self.shop.db.execute(
            "SELECT count(*) FROM member WHERE points != "
            "(SELECT coalesce(sum(change), 0) FROM points_history WHERE member = member.id)"
        ).fetchone()[0]
        self.assertEqual(wrong, 0)
        late = self.shop.db.execute("SELECT max(placed_at) FROM orders").fetchone()[0]
        self.assertLessEqual(late, NOW.timestamp())

    def test_demo_started_at_night_has_no_night_orders(self):
        fill(self.shop, NOW.replace(hour=23))
        s = summary(self.shop.db, 7, NOW.replace(hour=23))
        self.assertEqual({h["at"] for h in s["hours"]}, set(range(7, 18)))
        self.assertEqual(self.shop.orders(), [])


if __name__ == "__main__":
    unittest.main()
