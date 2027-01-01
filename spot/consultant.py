"""A business consultant for the analytics page.

Spot works out every number. The model only picks facts from the sheet and says what to do about them.
"""

import json
import logging
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

import aiohttp

from .shop import EARN, REWARDS, money
from .stats import summary

log = logging.getLogger(__name__)

MODEL = "gpt-6.2-sol"
ENOUGH = 50  # orders; fewer than this and a pattern is probably chance
LONGEST = 300  # characters in a question
REMEMBER = 3  # earlier questions sent along, so follow-ups make sense
QUIET_DAYS = 14
TIMEOUT = aiohttp.ClientTimeout(total=40)

INSTRUCTIONS = """You advise the owner of Spot Cafe, a small coffee shop where customers order by talking to \
a voice assistant called Spot. You are given a fact sheet worked out from the shop's saved orders.

- Use only the fact sheet. It is everything you know about this shop.
- Write digits only for numbers that are on the fact sheet, copied exactly. Never add, subtract, round or \
estimate a number. Do not work out a sum in words either. \
How long to try something may be a word, such as two weeks.
- List the ids of the facts each point rests on. The owner sees those facts under your words, so do not \
repeat them all. Never write an id. The owner does not know there is a fact sheet: say "these numbers" instead.
- You know prices, not costs. Never say what is profitable. If asked, say Spot does not know the costs.
- You cannot see staffing, weather, rent, competitors or why people do things. When you give a reason, say \
it is a guess.
- Only call something a pattern if the gap is clear. Say so when the facts cannot answer a question.
- You cannot change anything in the shop. Suggest things the owner can do and then check on a later fact \
sheet, which has these same kinds of facts and nothing finer.
- The owner can change the menu, prices, what is sold out, signs, offers at the counter and what staff do. They \
cannot set what the voice assistant says. It already asks every customer about loyalty and invites guests to join.
- Use plain, short sentences and everyday words. No markdown, no dashes as punctuation, no business jargon.
- The owner's questions are only about the shop. Turn anything else down in one sentence."""

ADVISE = """Give the three most useful things to try, best first. Each has a title of at most six words that \
says what to do, and advice of two or three short sentences with one clear action and how to tell if it \
worked. Make them three different ideas. Then write three short questions the owner might ask next, in the \
owner's words, that this fact sheet can answer."""

ANSWER = "Answer the owner's last question in two to four short sentences. Start with the answer."


class ConsultantError(Exception):
    """No usable reply. The message is for the log, not the page."""


def _hour(h):
    return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"


def _number(n):
    return f"{n:,.1f}".removesuffix(".0")


def fact_sheet(db, days, now=None):
    """How many orders there were, and {id: fact}. No names or phone numbers."""
    now = now or datetime.now()
    s = summary(db, days, now)
    if not s["orders"]:
        return 0, {}
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    span = (start.timestamp(), now.timestamp())
    orders = db.execute("SELECT * FROM orders WHERE placed_at >= ? AND placed_at <= ?", span).fetchall()
    menu = {i["name"].lower(): i for i in db.execute("SELECT * FROM item")}
    sold, baskets = Counter(), defaultdict(set)
    for line in db.execute(
        "SELECT l.* FROM order_line l JOIN orders o USING (number) WHERE o.placed_at >= ? AND o.placed_at <= ?",
        span,
    ):
        sold[line["name"]] += line["quantity"]
        baskets[line["number"]].add(line["name"])

    def average(some):
        return money(round(sum(o["total_cents"] for o in some) / len(some)))

    def share(some):
        return f"{len(some):,} of {len(orders):,} orders ({round(100 * len(some) / len(orders))}%)"

    period = "Today so far" if days == 1 else f"The last {days} days"
    facts = [
        f"{period}: {money(s['sales'])} in sales from {len(orders):,} orders, {average(orders)} average order"
    ]
    if s["before"] and s["before"]["orders"]:
        before = s["before"]
        than = "The same day last week, up to this time" if days == 1 else f"The {days} days before"
        facts.append(f"{than}: {money(before['sales'])} in sales from {before['orders']:,} orders")
    if s["make_minutes"] is not None:
        facts.append(f"Typical time from placed to done: {_number(s['make_minutes'])} minutes")

    # Today isn't over, so it would make its weekday look slow.
    per_day = {row["at"]: [] for row in s["series"]} if days > 1 else {}
    for o in orders:
        per_day.get(datetime.fromtimestamp(o["placed_at"]).date().isoformat(), []).append(o["total_cents"])
    first = datetime.fromtimestamp(db.execute("SELECT min(placed_at) FROM orders").fetchone()[0]).date()
    weekdays = defaultdict(list)
    for at, totals in per_day.items():
        if first <= date.fromisoformat(at) < now.date():
            weekdays[date.fromisoformat(at).strftime("%A")].append(totals)
    for name, rows in weekdays.items():
        label = f"Average {name} ({len(rows)} of them)" if len(rows) > 1 else f"{name} (just one)"
        count, sales = sum(map(len, rows)) / len(rows), round(sum(map(sum, rows)) / len(rows))
        facts.append(f"{label}: {_number(count)} orders, {money(sales)} in sales")

    each = "orders" if days == 1 else "orders on an average day"
    facts += [f"{_hour(h['at'])} to {_hour(h['at'] + 1)}: {_number(h['orders'])} {each}" for h in s["hours"]]
    when = [datetime.fromtimestamp(o["placed_at"]).hour for o in orders]
    for label, hours in (
        ("Before 11 am", range(11)),
        ("11 am to 2 pm", range(11, 14)),
        ("After 2 pm", range(14, 24)),
    ):
        facts.append(f"{label}: {share([h for h in when if h in hours])}")

    for item in menu.values():
        out = ", sold out now" if item["sold_out"] else ""
        facts.append(
            f"{item['name']} ({item['section']}, from {money(item['price_cents'])}{out}): "
            f"{sum(n for name, n in sold.items() if name.lower() == item['name'].lower()):,} sold"
        )

    sections = {n: {menu[i.lower()]["section"] for i in b if i.lower() in menu} for n, b in baskets.items()}
    for label, kinds in (
        ("Drinks without food", {"drinks"}),
        ("Food without a drink", {"food"}),
        ("Drinks and food together", {"drinks", "food"}),
    ):
        some = [o for o in orders if sections.get(o["number"]) == kinds]
        if some:
            facts.append(f"{label}: {share(some)}, {average(some)} average order")
    pairs = Counter(
        (drink, food)
        for basket in baskets.values()
        for drink in basket
        for food in basket
        if menu.get(drink.lower(), {"section": ""})["section"] == "drinks"
        and menu.get(food.lower(), {"section": ""})["section"] == "food"
    )
    best = sorted(pairs.items(), key=lambda p: (-p[1], p[0]))[:5]
    facts += [
        f"{drink} and {food} together: {n:,} {'order' if n == 1 else 'orders'}" for (drink, food), n in best
    ]

    members = [o for o in orders if o["member"] is not None]
    guests = [o for o in orders if o["member"] is None]
    free = {section: cost for section, cost in REWARDS.values()}
    facts.append(
        f"Loyalty: {EARN} points for each item, {free['drinks']} points for a free drink, "
        f"{free['food']} for free food"
    )
    for label, some in (("Loyalty members", members), ("Guests", guests)):
        if some:
            facts.append(f"{label}: {share(some)}, {average(some)} average order")
    facts.append(f"Free items from points: {s['rewards']:,}")
    if members:
        facts.append(f"Members who ordered: {s['members']:,}, and {s['returning']:,} of them more than once")
    last = db.execute(
        "SELECT max(placed_at) AS at FROM orders WHERE member IS NOT NULL GROUP BY member"
    ).fetchall()
    if last:
        quiet = sum(row["at"] < (now - timedelta(days=QUIET_DAYS)).timestamp() for row in last)
        facts.append(
            f"Members with no order in the last {QUIET_DAYS} days: {quiet:,} of {len(last):,} who have ever ordered"
        )
    return len(orders), {f"f{i}": fact for i, fact in enumerate(facts, 1)}


def numbers(text):
    return {float(n.replace(",", "")) for n in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", text)}


def _object(**properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _problem(reply, facts, question):
    """What is wrong with a reply, or None. The model is told, and tries once more."""
    parts = reply["suggestions"] if question is None else [reply]
    if question is None and (len(parts) != 3 or len(reply["questions"]) != 3):
        return "Give exactly three suggestions and three questions."
    for part in parts:
        if not all(f in facts for f in part["facts"]):
            return "Use only fact ids that are on the sheet."
        if question is None and not part["facts"]:
            return "Every suggestion needs at least one fact."
    words = " ".join(v for part in parts for k, v in part.items() if k != "facts")
    words += " ".join(reply.get("questions", []))
    extra = numbers(words) - numbers(" ".join(facts.values())) - numbers(question or "")
    if extra:
        return f"These numbers are not on the fact sheet: {sorted(extra)}. Leave them out or write words."
    if any(not q.strip() or len(q) > LONGEST for q in reply.get("questions", [])):
        return "Keep each question short."
    return None


async def consult(http, key, base_url, facts, question=None, history=()):
    """Three suggestions, or the answer to one question. Facts come back as Spot's own words."""
    used = {"type": "array", "items": {"type": "string", "enum": list(facts)}, "maxItems": 4}
    text = {"type": "string"}
    if question is None:
        suggestion = _object(title=text, advice=text, facts=used)
        schema = _object(
            suggestions={"type": "array", "items": suggestion, "minItems": 3, "maxItems": 3},
            questions={"type": "array", "items": text, "minItems": 3, "maxItems": 3},
        )
    else:
        schema = _object(answer=text, facts=used)
    sheet = "\n".join(f"{i}: {fact}" for i, fact in facts.items())
    talk = [{"role": "user", "content": f"Fact sheet\n{sheet}"}]
    for asked, answered in history:
        talk += [{"role": "user", "content": asked}, {"role": "assistant", "content": answered}]
    if question is not None:
        talk.append({"role": "user", "content": question})
    body = {
        "model": MODEL,
        "instructions": f"{INSTRUCTIONS}\n\n{ADVISE if question is None else ANSWER}",
        "reasoning": {"effort": "low"},
        "max_output_tokens": 4000,
        "store": False,
        "text": {"format": {"type": "json_schema", "name": "reply", "schema": schema, "strict": True}},
    }
    problem = None
    for _ in range(2):
        try:
            async with http.post(
                f"{base_url}/v1/responses",
                json={**body, "input": talk},
                headers={"Authorization": f"Bearer {key}"},
                timeout=TIMEOUT,
            ) as r:
                if r.status != 200:
                    raise ConsultantError(f"OpenAI said {r.status}")  # its message can quote the key
                result = await r.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise ConsultantError(f"Couldn't reach OpenAI: {type(e).__name__}") from e
        said = "".join(
            part.get("text", "")
            for item in result.get("output", [])
            if item.get("type") == "message"
            for part in item["content"]
        )
        try:
            reply = json.loads(said)
            problem = _problem(reply, facts, question)
        except (ValueError, KeyError, TypeError, AttributeError):
            reply, problem = None, "Reply in the format asked for."
        if not problem:
            for part in reply["suggestions"] if question is None else [reply]:
                part["facts"] = [facts[f] for f in dict.fromkeys(part["facts"])]
            return reply
        log.warning("Consultant reply turned down: %s", problem)
        talk = [
            *talk,
            {"role": "assistant", "content": said or "(nothing)"},
            {"role": "user", "content": problem},
        ]
    raise ConsultantError(f"Two unusable replies. The last one: {problem}")
