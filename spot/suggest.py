"""What to offer a member, from the orders they have placed. Plain rules, no AI."""

import json
from collections import Counter

from .shop import Cart, OrderError

USUALS = 3


def suggest(shop, member_id):
    """{"usuals": lines ready to add, with how many orders had them, "similar": menu items to try}.
    A member with no usable past orders gets no usuals, and the best sellers as "popular"."""
    menu = {i["name"]: i for i in shop.menu() if not i["sold_out"]}
    rows = shop.db.execute(
        "SELECT l.name, l.options, COUNT(DISTINCT o.number) AS times FROM order_line l JOIN orders o USING (number) "
        "WHERE o.member = ? GROUP BY l.name, l.options ORDER BY times DESC, MAX(o.number) DESC, MIN(l.rowid)",
        (member_id,),
    ).fetchall()
    usuals, had = [], {r["name"] for r in rows}
    for r in rows:
        if r["name"] not in menu or r["name"] in [u["name"] for u in usuals]:
            continue
        try:  # at today's price, and only if the choices are still on the menu
            usuals.append(Cart(shop)._build(r["name"], json.loads(r["options"])) | {"times": r["times"]})
        except OrderError:
            continue
        if len(usuals) == USUALS:
            break

    sold = Counter(
        dict(shop.db.execute("SELECT name, SUM(quantity) FROM order_line GROUP BY name ORDER BY name"))
    )
    best = sorted(menu.values(), key=lambda i: -sold[i["name"]])  # ties keep the menu's order
    if not usuals:
        popular = [i for i in best if sold[i["name"]]][:USUALS]
        return {"usuals": [], "similar": [], "popular": popular}
    similar = []
    for section in dict.fromkeys(u["section"] for u in usuals):  # one drink, one food, if they buy both
        like = menu[next(u["name"] for u in usuals if u["section"] == section)]
        new = [i for i in best if i["section"] == section and i["name"] not in had]
        pick = max(new, key=lambda i: len(set(i["tags"]) & set(like["tags"])), default=None)
        if pick and set(pick["tags"]) & set(like["tags"]):
            similar.append(pick | {"like": like["name"]})
    return {"usuals": usuals, "similar": similar, "popular": []}
