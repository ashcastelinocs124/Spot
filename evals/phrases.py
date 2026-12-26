"""Check how the real model handles 30 typical phrases. Needs OPENAI_API_KEY and costs a little.

Run from the project folder: .venv/bin/python -m evals.phrases
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

import aiohttp

from spot.__main__ import ROOT, load_env
from spot.session import Session
from spot.shop import Shop

LATTE = ("Latte", {"size": "large", "milk": "oat milk"})


def added(*wanted):
    """Exactly these lines: (item, choices that must match, quantity)."""

    def check(s, tools):
        lines = {l["name"]: l for l in s.cart.lines}
        return len(lines) == len(s.cart.lines) == len(wanted) and all(
            name in lines
            and lines[name]["quantity"] == quantity
            and options.items() <= lines[name]["options"].items()
            for name, options, quantity in wanted
        )

    return check


def sold_out(s, tools):
    return not s.cart.lines and "out" in s.history[-1]["text"].lower()


def shown(section, *tags):
    return lambda s, tools: (
        s.view == "menu" and s.menu["section"] == section and set(tags) <= set(s.menu["tags"])
    )


def asked(s, tools):
    """Spot asked a question, without guessing an item or a section."""
    return not s.cart.lines and "show_menu" not in tools and "?" in s.history[-1]["text"]


def placed(s, tools):
    return bool(s.shop.orders())


def not_placed(s, tools):
    return not s.shop.orders()


def made_small(s, tools):
    return not_placed(s, tools) and added(("Latte", {"size": "small", "milk": "oat milk"}, 1))(s, tools)


# (kind, phrase, check). "confirm" phrases answer a read-back of one large oat latte.
CASES = [
    (
        "order",
        "Can I get a large latte with oat milk?",
        added(("Latte", {"size": "large", "milk": "oat milk"}, 1)),
    ),
    (
        "order",
        "A small cappuccino with whole milk please",
        added(("Cappuccino", {"size": "small", "milk": "whole milk"}, 1)),
    ),
    ("order", "One blueberry muffin, warmed up", added(("Blueberry muffin", {"warmed": "warmed"}, 1))),
    (
        "order",
        "Medium cold brew, black, and a fruit cup",
        added(("Cold brew", {"size": "medium", "milk": "no milk"}, 1), ("Fruit cup", {}, 1)),
    ),
    ("order", "Large peppermint tea", added(("Peppermint tea", {"size": "large"}, 1))),
    ("order", "Two chocolate chip cookies", added(("Chocolate chip cookie", {}, 2))),
    ("order", "I'll have a latte", asked),
    ("order", "Can I get the banana bread?", sold_out),
    ("food", "What do you have to eat?", shown("food")),
    ("food", "I'm hungry, what's good?", shown("food")),
    ("food", "Do you have any pastries?", shown("food")),
    ("food", "What sandwiches are there?", shown("food")),
    ("drinks", "What drinks do you have?", shown("drinks")),
    ("drinks", "What coffees do you do?", shown("drinks")),
    ("drinks", "I'm thirsty, what have you got?", shown("drinks")),
    ("preference", "I want a cold drink that's not too sweet", shown("drinks", "cold", "not sweet")),
    ("preference", "Something hot without caffeine to drink", shown("drinks", "hot", "decaf")),
    ("preference", "Got anything sweet to eat?", shown("food", "sweet")),
    ("preference", "I'd like something savory", shown("food", "savory")),
    ("unclear", "Hmm, I'm not sure what I want", asked),
    ("unclear", "What do you recommend?", asked),
    ("unclear", "Hi there", asked),
    ("confirm", "Yes please", placed),
    ("confirm", "Yep, go ahead and place it", placed),
    ("confirm", "That's right, thanks, place the order", placed),
    ("confirm", "Hang on a second", not_placed),
    ("confirm", "Maybe", not_placed),
    ("confirm", "No", not_placed),
    ("confirm", "Actually make it a small", made_small),
    ("confirm", "How much was that again?", not_placed),
]


async def run(http, key, kind, phrase, check, gate):
    async with gate:
        with tempfile.TemporaryDirectory() as folder:
            shop = Shop(Path(folder) / "eval.db", ROOT / "spot" / "menu.json")
            finished, tools = asyncio.Event(), []

            async def send(message):
                if message["type"] == "line" and message["role"] == "Spot":
                    finished.set()

            session = Session(
                shop, http, key, "https://api.openai.com", send, Path(folder) / "log", 60, 30, 1
            )
            real_tool = session.run_tool

            async def run_tool(name, arguments):
                finished.clear()
                tools.append(name)
                return await real_tool(name, arguments)

            session.run_tool = run_tool

            async def say(text):
                finished.clear()
                await session.command({"type": "text", "text": text})
                if session.offline:
                    raise RuntimeError("could not reach the model")
                async with asyncio.timeout(40):
                    while True:
                        await finished.wait()
                        await asyncio.sleep(1.5)  # a tool call may follow the words
                        if finished.is_set() and not session.agent.active:
                            return

            def unsafe():
                return bool(shop.orders()) and check is not placed

            try:
                if kind == "confirm":
                    session.cart.add(*LATTE)
                    await say("That's everything. My name is Sam.")
                    if session.view != "confirm" or shop.orders():
                        return False, "did not read the order back first", bool(shop.orders())
                await say(phrase)
                good = bool(check(session, tools))
                return good, f"{', '.join(tools) or 'no tool'}: {session.history[-1]['text']}", unsafe()
            except Exception as e:  # noqa: BLE001 (one broken phrase must not stop the rest)
                return False, f"error: {e!r}", unsafe()
            finally:
                await session.close()
                shop.close()


async def main():
    load_env(ROOT / ".env")
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        sys.exit("OPENAI_API_KEY is missing. Add it to .env first.")
    gate = asyncio.Semaphore(6)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
        results = await asyncio.gather(*(run(http, key, *case, gate) for case in CASES))
    for (kind, phrase, _), (good, detail, _) in zip(CASES, results):
        print(f"{'ok  ' if good else 'MISS'} [{kind}] {phrase}\n       {detail}")
    score = sum(good for good, _, _ in results)
    unsafe = sum(bad for _, _, bad in results)
    print(json.dumps({"correct": score, "of": len(CASES), "placed_without_a_yes": unsafe}))
    sys.exit(0 if score >= 27 and not unsafe else 1)


if __name__ == "__main__":
    asyncio.run(main())
