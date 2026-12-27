import tempfile
import unittest
from pathlib import Path

from spot.shop import Shop
from spot.suggest import suggest

MENU = Path(__file__).parent.parent / "spot" / "menu.json"
OAT = {"size": "medium", "milk": "oat milk"}
WHOLE = {"size": "small", "milk": "whole milk"}


class SuggestTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.shop = Shop(Path(self.dir.name) / "spot.db", MENU)
        self.addCleanup(self.shop.close)
        self.sam = self.shop.join("Sam", "2175550142")[0]["id"]
        self.ana = self.shop.join("Ana", "2175550143")[0]["id"]

    def order(self, member, *lines):
        lines = [{"name": n, "options": o, "quantity": 1, "unit_cents": 100} for n, o in lines]
        self.shop.save("x", lines, member_id=member)

    def usuals(self):
        return [(u["name"], u["options"], u["times"]) for u in suggest(self.shop, self.sam)["usuals"]]

    def test_most_ordered_first_with_the_choices_they_make(self):
        self.order(self.sam, ("Latte", WHOLE))
        for _ in range(2):
            self.order(self.sam, ("Latte", OAT), ("Fruit cup", {}))
        self.order(self.sam, ("Fruit cup", {}))
        self.order(self.ana, ("Mocha", OAT))
        self.assertEqual(self.usuals(), [("Fruit cup", {}, 3), ("Latte", OAT, 2)])
        latte = suggest(self.shop, self.sam)["usuals"][1]
        self.assertEqual((latte["unit_cents"], latte["allergens"]), (525, ["oats"]))  # today's price

    def test_only_what_can_be_ordered_today(self):
        self.order(self.sam, ("Banana bread", {}), ("Unicorn tea", {}), ("Latte", {"size": "bucket"}))
        self.assertEqual(self.usuals(), [])

    def test_similar_items_are_new_to_them_and_available(self):
        self.order(self.sam, ("Iced latte", OAT), ("Egg and cheese sandwich", {}))
        similar = suggest(self.shop, self.sam)["similar"]
        self.assertEqual(
            [(i["name"], i["like"]) for i in similar],
            [("Cold brew", "Iced latte"), ("Turkey and pesto sandwich", "Egg and cheese sandwich")],
        )

    def test_best_sellers_for_someone_new(self):
        self.assertFalse(any(suggest(self.shop, self.sam).values()))  # nothing sold yet
        self.order(self.ana, ("Mocha", OAT), ("Banana bread", {}))
        found = suggest(self.shop, self.sam)
        self.assertEqual(([i["name"] for i in found["popular"]], found["similar"]), (["Mocha"], []))


if __name__ == "__main__":
    unittest.main()
