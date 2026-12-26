"""Adds up saved orders for the analytics page. Only ever reads."""

from collections import Counter
from datetime import datetime, timedelta
from statistics import median

from .shop import REWARDS, picture

PERIODS = (1, 7, 30)  # days
FREE = {cost: section for section, cost in REWARDS.values()}  # points used: menu section of the free item


def summary(db, days, now=None):
    """Sales for the last `days` days up to now, in this computer's time zone. Money is in cents."""
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days - 1)
    # Today is compared with the same weekday last week. Longer periods, with the period before.
    back = timedelta(days=7 if days == 1 else days)

    def orders(since, until):
        return [
            {**o, "at": datetime.fromtimestamp(o["placed_at"]), "lines": []}
            for o in db.execute(
                "SELECT * FROM orders WHERE placed_at >= ? AND placed_at <= ? ORDER BY placed_at",
                (since.timestamp(), until.timestamp()),
            )
        ]

    current = orders(start, now)
    first = db.execute("SELECT min(placed_at) FROM orders").fetchone()[0]
    opened = datetime.fromtimestamp(first).date() if first else now.date()
    before = None
    if opened <= (start - back).date():
        earlier = orders(start - back, now - back)
        before = {"orders": len(earlier), "sales": sum(o["total_cents"] for o in earlier)}

    by_number = {o["number"]: o for o in current}
    since = (min(by_number, default=0),)
    for line in db.execute("SELECT * FROM order_line WHERE number >= ?", since):
        if line["number"] in by_number:
            by_number[line["number"]]["lines"].append(line)
    used = dict(
        db.execute("SELECT number, -change FROM points_history WHERE reason = 'used' AND number >= ?", since)
    )
    menu = {i["name"].lower(): dict(i) for i in db.execute("SELECT name, section FROM item")}

    def section(line):
        return menu.get(line["name"].lower(), {}).get("section", "other")

    if days == 1:
        when = [o["at"].hour for o in current]
        slots = list(range(min(when), max(when) + 1)) if when else []
    else:
        slots = [(start + timedelta(days=d)).date().isoformat() for d in range(days)]
    series = {slot: {"at": slot, "drinks": 0, "food": 0, "other": 0} for slot in slots}
    sold, hours, members = Counter(), Counter(), {}
    for o in current:
        row = series[o["at"].hour if days == 1 else o["at"].date().isoformat()]
        for line in o["lines"]:
            row[section(line)] += line["unit_cents"] * line["quantity"]
            sold[line["name"]] += line["quantity"]
        if o["discount_cents"]:
            row[FREE.get(used.get(o["number"]), "other")] -= o["discount_cents"]
        hours[o["at"].hour] += 1
        if o["member"] is not None:
            m = members.setdefault(o["member"], {"orders": 0, "spent": 0, "items": Counter()})
            m["orders"] += 1
            m["spent"] += o["total_cents"]
            m["last"] = o["at"].date().isoformat()
            m["items"].update({line["name"]: line["quantity"] for line in o["lines"]})

    top = sorted(members.items(), key=lambda m: (-m[1]["orders"], -m[1]["spent"]))[:8]
    people = {i: db.execute("SELECT name, phone FROM member WHERE id = ?", (i,)).fetchone() for i, _ in top}
    made = [(o["done_at"] - o["placed_at"]) / 60 for o in current if o["done_at"]]
    open_days = min(days, (now.date() - opened).days + 1)
    return {
        "days": days,
        "today": now.date().isoformat(),
        "orders": len(current),
        "sales": sum(o["total_cents"] for o in current),
        "before": before,
        "make_minutes": median(made) if made else None,
        "series": list(series.values()),
        "hours": [{"at": h, "orders": hours[h] / open_days} for h in range(min(hours), max(hours) + 1)]
        if hours
        else [],
        "items": [
            {
                "name": name,
                "sold": n,
                "section": section({"name": name}),
                "picture": f"/static/menu/{picture(menu.get(name.lower(), {'name': name, 'section': 'food'}))}",
            }
            for name, n in sold.most_common(6)
        ],
        "rewards": sum(o["discount_cents"] > 0 for o in current),
        "member_orders": sum(m["orders"] for m in members.values()),
        "members": len(members),
        "returning": sum(m["orders"] > 1 for m in members.values()),
        "customers": [
            {
                "name": people[i]["name"],
                "ends": people[i]["phone"][-2:],
                "orders": m["orders"],
                "spent": m["spent"],
                "usual": m["items"].most_common(1)[0][0],
                "last": m["last"],
            }
            for i, m in top
        ],
    }
