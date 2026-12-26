import tempfile
import unittest
from pathlib import Path

from spot.shop import Cart, OrderError, Shop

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


if __name__ == "__main__":
    unittest.main()
