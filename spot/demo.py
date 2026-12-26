"""Made-up orders, so the analytics page has something to show in a demo."""

import json
import random
from datetime import datetime, timedelta

from .shop import REWARDS

BUSY = {7: 7, 8: 11, 9: 9, 10: 5, 11: 5, 12: 8, 13: 6, 14: 4, 15: 6, 16: 4, 17: 2}  # orders in each hour
WEEKDAY = (0.95, 1, 1, 1.05, 1.2, 1.1, 0.75)  # Monday first
POPULAR = {"Latte": 9, "Cold brew": 7, "Drip coffee": 6, "Blueberry muffin": 6, "Cappuccino": 5}
NAMES = [
    "Maya",
    "Sam",
    "Priya",
    "Luis",
    "Hannah",
    "Omar",
    "Grace",
    "Theo",
    "Ana",
    "Ben",
    "Chloe",
    "Diego",
    "Ella",
    "Farah",
    "Gus",
    "Imani",
    "Jack",
    "Kira",
    "Leo",
    "Mina",
    "Noor",
    "Owen",
    "Paula",
    "Quinn",
    "Rosa",
    "Sam",
    "Tara",
    "Umar",
    "Vera",
    "Will",
    "Xena",
    "Yusuf",
    "Zoe",
    "Alex",
    "Bea",
    "Cal",
    "Dana",
    "Eli",
    "Fay",
    "Hugo",
]


def fill(shop, now=None):
    """Add 60 days of orders to an empty shop. The same ones every time, give or take the date."""
    now, rng = now or datetime.now(), random.Random(4)
    menu = [i for i in shop.menu() if not i["sold_out"]]
    by_section = {s: [i for i in menu if i["section"] == s] for s in ("drinks", "food")}
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    recent = [now - timedelta(minutes=4), now - timedelta(minutes=1)]  # still to be made
    if recent[0].hour not in BUSY or now.hour not in BUSY:
        recent = []  # the shop is closed
    times = [
        today - timedelta(days=d) + timedelta(hours=hour, seconds=rng.randrange(3600))
        for d in range(60)
        for hour, orders in BUSY.items()
        for _ in range(
            round(
                orders
                * WEEKDAY[(today - timedelta(days=d)).weekday()]
                * (1 - d / 300)
                * rng.uniform(0.6, 1.4)
            )
        )
    ]
    times = sorted(t for t in times if t < (recent or [now])[0]) + recent
    points = {}
    with shop.db as db:
        for i, name in enumerate(NAMES):
            phone, joined = f"21755501{i:02}", times[0].timestamp()
            row = db.execute(
                "INSERT INTO member (phone, name, joined_at) VALUES (?,?,?)", (phone, name, joined)
            )
            points[row.lastrowid] = 0
        regulars = [len(NAMES) / (n + 8) for n in range(len(NAMES))]  # the first few order most
        for at in times:
            lines = []
            for section, chance in (("drinks", 0.85), ("food", 0.45)):
                if rng.random() < chance or (section == "food" and not lines):
                    choices = by_section[section]
                    item = rng.choices(choices, [POPULAR.get(i["name"], 3) for i in choices])[0]
                    chosen = {
                        g: rng.choice(o["choices"]) for g, o in item["options"].items() if o["required"]
                    }
                    price = item["price_cents"] + sum(c["price_cents"] for c in chosen.values())
                    lines.append((section, item["name"], {g: c["name"] for g, c in chosen.items()}, price))
            member = rng.choices(list(points), regulars)[0] if rng.random() < 0.3 else None
            used = discount = 0
            for section, cost in REWARDS.values():
                price = next((line[3] for line in lines if line[0] == section), None)
                if member and not used and price and points[member] >= cost and rng.random() < 0.5:
                    used, discount = cost, price
            name = NAMES[member - 1] if member else rng.choice(NAMES)
            done = None if at in recent else at.timestamp() + 60 * rng.uniform(2, 7)
            number = db.execute(
                "INSERT INTO orders (name, total_cents, placed_at, done_at, member, discount_cents) "
                "VALUES (?,?,?,?,?,?)",
                (name, sum(line[3] for line in lines) - discount, at.timestamp(), done, member, discount),
            ).lastrowid
            db.executemany(
                "INSERT INTO order_line VALUES (?,?,?,1,?)",
                [(number, item, json.dumps(options), price) for _, item, options, price in lines],
            )
            if member:
                earned = 10 * (len(lines) - bool(used))
                points[member] += earned - used
                changes = [(member, number, -used, "used"), (member, number, earned, "earned")]
                db.executemany("INSERT INTO points_history VALUES (?,?,?,?)", [c for c in changes if c[2]])
        db.executemany("UPDATE member SET points = ? WHERE id = ?", [(p, m) for m, p in points.items()])
