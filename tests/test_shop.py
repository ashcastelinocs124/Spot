import sqlite3
import tempfile
import unittest
from pathlib import Path

from spot.shop import Cart, OrderError, Shop, named_in, picture

MENU = Path(__file__).parent.parent / "spot" / "menu.json"
LATTE = {"size": "large", "milk": "oat milk"}


class ShopTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.shop = Shop(Path(self.dir.name) / "spot.db", MENU)
        self.addCleanup(self.shop.close)
        self.cart = Cart(self.shop)

    def refuse(self, pattern, fn, *args):
        with self.assertRaisesRegex(OrderError, pattern):
            fn(*args)

    def ready(self):
        self.cart.add("latte", LATTE)
        review = self.cart.review("Sam")
        self.cart.heard_customer()
        return review

    def test_price_includes_choices_and_quantity(self):
        self.cart.add("LATTE ", {"Size": "Large", "milk": "Oat Milk"}, 2)
        self.cart.add("blueberry muffin", {"warmed": "warmed"})
        self.assertEqual(self.cart.total, 2 * 575 + 395)

    def test_missing_required_choice_lists_what_to_ask(self):
        self.refuse("size.*small, medium, large", self.cart.add, "latte", {"milk": "oat milk"})
        self.assertEqual(self.cart.lines, [])

    def test_bad_items_are_refused(self):
        self.refuse("sold out", self.cart.add, "banana bread")
        self.refuse("not on the menu", self.cart.add, "unicorn frappe")
        self.refuse("milk.*choices", self.cart.add, "latte", {"size": "large", "milk": "goat"})
        self.refuse("warmed", self.cart.add, "latte", {**LATTE, "warmed": "warmed"})

    def test_absurd_input_is_refused(self):
        for quantity in (0, -1, 21, 5000, True, 1.5, "2"):
            self.refuse("1 to 20", self.cart.add, "fruit cup", {}, quantity)
        self.cart.add("fruit cup", {}, 20)
        self.refuse("1 to 20", self.cart.add, "fruit cup")
        self.refuse("40 characters", self.cart.review, "x" * 41)
        self.refuse("name", self.cart.review, "  ")

    def test_allergens_follow_the_milk(self):
        self.cart.add("latte", LATTE)
        self.assertEqual(self.cart.lines[0]["allergens"], ["oats"])
        self.cart.change(self.cart.lines[0]["id"], {"milk": "almond milk"})
        self.assertEqual(self.cart.lines[0]["allergens"], ["tree nuts"])

    def test_finds_the_items_a_sentence_names(self):
        names = [i["name"] for i in self.shop.menu("both")]
        for text, wanted in {
            "The iced latte is milkier than our cold brew.": ["Iced latte", "Cold brew"],
            "Lattes, or an iced caramel latte?": ["Latte", "Iced caramel latte"],
            "Try the turkey & pesto sandwich, or chocolate-chip cookies!": [
                "Turkey and pesto sandwich",
                "Chocolate chip cookie",
            ],
            "Would you like a cup of anything else?": [],
        }.items():
            self.assertEqual(named_in(text, names), wanted)

    def test_every_menu_item_has_a_picture(self):
        for i in self.shop.menu("both"):
            self.assertNotIn(Path(picture(i)).stem, ("drinks", "food"), i["name"])
        self.assertEqual(picture({"name": "../../x y", "section": "food"}), "food.svg")

    def test_menu_filters_and_warns_about_choices(self):
        cold = {i["name"] for i in self.shop.menu("drinks", ["cold", "not sweet"])}
        self.assertEqual(cold, {"Cold brew", "Iced latte"})
        self.assertEqual({i["section"] for i in self.shop.menu("both")}, {"drinks", "food"})
        self.assertEqual(self.shop.find("latte")["allergens_depend_on"], ["milk"])

    def test_same_item_again_raises_quantity(self):
        self.cart.add("latte", LATTE)
        self.cart.add("latte", LATTE)
        self.assertEqual([l["quantity"] for l in self.cart.lines], [2])

    def test_change_and_remove(self):
        self.cart.add("latte", LATTE)
        line = self.cart.lines[0]["id"]
        self.cart.change(line, {"size": "small"}, 3)
        self.assertEqual(self.cart.total, 3 * 475)
        self.cart.remove(line)
        self.assertEqual(self.cart.total, 0)
        self.refuse("no line", self.cart.remove, line)
        self.refuse("empty", self.cart.review, "Sam")

    def test_change_can_drop_an_extra(self):
        self.cart.add("latte", {**LATTE, "syrup": "vanilla"})
        self.cart.change(self.cart.lines[0]["id"], {"syrup": "none"})
        self.assertEqual(self.cart.total, 575)

    def test_edit_after_review_needs_a_new_review(self):
        review = self.ready()
        self.cart.add("fruit cup")
        self.cart.heard_customer()
        self.refuse("review", self.cart.place, review)
        self.assertEqual(self.shop.orders(), [])

    def test_cannot_place_until_customer_answers_the_review(self):
        self.cart.add("latte", LATTE)
        self.cart.heard_customer()
        review = self.cart.review("Sam")
        self.refuse("wait", self.cart.place, review)

    def test_placing_twice_saves_once(self):
        review = self.ready()
        first = self.cart.place(review)
        self.assertEqual(self.cart.place(review), first)
        orders = self.shop.orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual((orders[0]["name"], orders[0]["total_cents"]), ("Sam", 575))
        self.assertEqual(orders[0]["lines"][0]["name"], "Latte")

    def test_next_order_starts_clean(self):
        old = self.ready()
        self.cart.place(old)
        self.cart.add("fruit cup")
        self.assertIsNone(self.cart.placed)
        self.assertEqual((len(self.cart.lines), self.cart.name), (1, ""))
        self.refuse("review", self.cart.place, old)

    def test_done_undo_and_numbers_never_repeat(self):
        first = self.cart.place(self.ready())
        self.assertTrue(self.shop.set_done(first, True))
        self.assertEqual(self.shop.orders(), [])
        self.assertTrue(self.shop.set_done(first, False))
        self.assertEqual(len(self.shop.orders()), 1)
        self.assertFalse(self.shop.set_done(999, True))
        self.assertGreater(self.cart.place(self.ready()), first)

    def test_reopening_keeps_orders_and_old_prices(self):
        self.cart.place(self.ready())
        again = Shop(Path(self.dir.name) / "spot.db", MENU)
        self.addCleanup(again.close)
        self.assertEqual(again.orders()[0]["lines"][0]["unit_cents"], 575)

    def member(self, points=60, phone="(217) 555-0142"):
        member = self.shop.join("Sam", phone)[0]
        self.shop.db.execute("UPDATE member SET points = ? WHERE phone = ?", (points, "2175550142"))
        self.cart.set_member(self.shop.find_member(phone))
        return member

    def finish(self):
        self.cart.heard_customer()
        review = self.cart.review("Sam")
        self.cart.heard_customer()
        return self.cart.place(review)

    def test_phone_numbers(self):
        self.member()
        for same in ("2175550142", "+1 217 555 0142", "1-217-555-0142", "217.555.0142"):
            self.assertEqual(self.shop.find_member(same)["name"], "Sam")
        for bad in ("", "555-0142", "21755501423", "217555014x", "0175550142", "\u0662175550142"):
            self.refuse("10-digit", self.shop.find_member, bad)
        self.refuse("0199", self.shop.find_member, "3125550199")

    def test_joining_twice_opens_the_first_profile(self):
        self.assertTrue(self.shop.join("Sam", "2175550142")[1])
        member, created = self.shop.join("Imposter", "217-555-0142")
        self.assertEqual((member["name"], created), ("Sam", False))
        self.refuse("name", self.shop.join, " ", "3125550199")

    def test_earning(self):
        self.member(points=0)
        self.cart.add("latte", LATTE, 2)
        self.cart.add("fruit cup")
        self.finish()
        self.assertEqual(self.cart.placed["points"], {"used": 0, "earned": 30, "balance": 30})
        self.assertEqual(self.shop.find_member("2175550142")["points"], 30)

    def test_free_drink_is_one_unit_of_the_dearest(self):
        self.member()
        self.cart.add("latte", LATTE, 2)
        self.cart.add("lemonade", {"size": "small"})
        self.assertEqual(self.cart.offers(), ["drink"])
        self.cart.ask_points()
        self.cart.heard_customer()
        self.cart.use_points("drink")
        self.assertEqual((self.cart.discount, self.cart.total), (575, 575 + 350))
        self.finish()
        self.assertEqual(self.cart.placed["points"], {"used": 50, "earned": 20, "balance": 30})
        self.assertEqual(self.shop.orders()[0]["total_cents"], 925)

    def test_points_need_the_question_and_an_answer(self):
        self.member()
        self.cart.add("latte", LATTE)
        self.cart.heard_customer()
        self.refuse("Ask", self.cart.use_points, "drink")
        self.cart.ask_points()
        self.refuse("Ask", self.cart.use_points, "drink")
        self.cart.heard_customer()
        self.cart.ask_points()  # asking about the same thing again keeps the answer
        self.cart.use_points("drink")

    def test_no_keeps_points_and_is_remembered(self):
        self.member(100)
        self.cart.add("latte", LATTE)
        self.cart.ask_points()
        self.cart.use_points("none")
        self.assertEqual((self.cart.offers(), self.cart.total), ([], 575))
        self.cart.add("fruit cup")
        self.assertEqual(self.cart.offers(), ["food"])  # new, so worth asking about

    def test_cannot_afford_or_nothing_fits(self):
        self.member(99)
        self.cart.add("fruit cup")
        self.assertEqual(self.cart.offers(), [])
        self.cart.heard_customer()
        self.refuse("food", self.cart.use_points, "food")
        self.refuse("reward", self.cart.use_points, "car")

    def test_reward_follows_edits(self):
        self.member()
        self.cart.add("latte", LATTE)
        self.cart.add("lemonade", {"size": "small"})
        self.cart.ask_points()
        self.cart.heard_customer()
        self.cart.use_points("drink")
        self.cart.remove(1)
        self.assertEqual(self.cart.discount, 350)
        self.cart.remove(2)
        self.assertEqual((self.cart.reward, self.cart.discount), (None, 0))

    def test_using_points_needs_a_new_review(self):
        self.member()
        self.cart.add("latte", LATTE)
        self.cart.ask_points()
        review = self.cart.review("Sam")
        self.cart.heard_customer()
        self.cart.use_points("drink")
        self.refuse("review", self.cart.place, review)

    def test_two_pages_cannot_spend_the_same_points(self):
        self.member()
        other = Cart(self.shop)
        other.set_member(self.shop.find_member("2175550142"))
        for cart in (self.cart, other):
            cart.add("latte", LATTE)
            cart.ask_points()
            cart.heard_customer()
            cart.use_points("drink")
        self.finish()
        review = other.review("Sam")
        other.heard_customer()
        self.refuse("points", other.place, review)
        self.assertEqual((len(self.shop.orders()), other.reward, other.total), (1, None, 575))
        self.assertEqual(self.shop.find_member("2175550142")["points"], 10)

    def test_history_adds_up(self):
        self.test_free_drink_is_one_unit_of_the_dearest()
        rows = self.shop.db.execute("SELECT change, reason FROM points_history ORDER BY rowid").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(-50, "used"), (20, "earned")])

    def test_database_from_before_loyalty_still_opens(self):
        path = Path(self.dir.name) / "old.db"
        old = sqlite3.connect(path)
        old.execute(
            "CREATE TABLE orders (number INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
            "total_cents INTEGER NOT NULL, placed_at REAL NOT NULL, done_at REAL)"
        )
        old.execute("INSERT INTO orders (name, total_cents, placed_at) VALUES ('Ana', 450, 0)")
        old.commit()
        old.close()
        for _ in range(2):
            shop = Shop(path, MENU)
            self.assertEqual(shop.orders()[0]["name"], "Ana")
            shop.close()

    def test_an_edit_makes_the_points_question_new_again(self):
        self.member()
        self.cart.add("latte", LATTE)
        self.cart.ask_points()
        self.cart.heard_customer()  # "...and a muffin"
        self.cart.add("fruit cup")
        self.cart.ask_points()
        self.refuse("Ask", self.cart.use_points, "drink")

    def test_a_late_call_cannot_undo_a_no(self):
        self.member()
        self.cart.add("latte", LATTE)
        self.cart.ask_points()
        self.cart.heard_customer()
        self.cart.use_points("none")
        self.refuse("Ask", self.cart.use_points, "drink")
        self.assertEqual(self.cart.offers(), [])
        self.cart.heard_customer()  # they changed their mind
        self.cart.use_points("drink")
        self.assertEqual(self.cart.total, 0)

    def test_next_order_forgets_the_member(self):
        self.member()
        self.cart.add("latte", LATTE)
        self.finish()
        self.cart.add("fruit cup")
        self.assertEqual((self.cart.member, self.cart.name), (None, ""))


if __name__ == "__main__":
    unittest.main()
