"""One customer's visit: the screen they see, their order, and the agent helping them."""

import asyncio
import json
import logging
import re
import time

from .agent import Agent, AgentUnavailable, build_instructions, build_tools
from .live import LiveAgent
from .shop import REWARDS, Cart, OrderError, clean_name, clean_phone, money, named_in, picture
from .suggest import suggest

log = logging.getLogger("spot")
DROPPED = "The call dropped. Your order is still here."
COUNTER = "Spot can't take orders right now. Please order at the counter."
HISTORY = 20
GOODBYE = 25  # longest wait, in seconds, for Spot to say the order number before the call ends anyway
LOST_REWARD = "The free item is no longer in the order, so your points were not used."
UNITS = "zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple"
TENS = (
    "ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen|(?:twen|thir|for|fif|six|seven|eigh|nine)ty"
)
NUMBERS = re.compile(rf"(\$[0-9.]+|\b[0-9]+ points?\b)|[0-9]|\b(?:{UNITS}|{TENS}|hundred)\b", re.IGNORECASE)


def hide_numbers(text):
    """Blank every number in a line that could hold part of a phone number: three or more digits, as
    figures or words. Prices and points stay readable."""
    if sum(not m[1] for m in NUMBERS.finditer(text)) < 3:
        return text
    return NUMBERS.sub(lambda m: m[1] or "#", text)


# Every message the page may send, and the type of each field.
MESSAGES = {
    "offer": {"sdp": str},
    "voice_ready": {},
    "call_failed": {},
    "stop": {},
    "retry": {},
    "text": {"text": str},
    "add": {"item": str},
    "usual": {"item": str},
    "quantity": {"line": int, "quantity": int},
    "remove": {"line": int},
    "menu": {"section": str},
    "order": {},
    "review": {},
    "name": {"name": str},
    "place": {"version": int, "name": str},
    "new_order": {},
    "find": {"phone": str},
    "join": {"name": str, "phone": str},
    "skip": {},
    "not_me": {},
    "reward": {"choice": str},
}
EDITS = set(MESSAGES) - {"offer", "voice_ready", "call_failed", "stop", "retry", "menu", "order"}


class Session:
    def __init__(self, shop, http, key, base_url, send, log_path, ask_after, end_after, tick, live=False):
        self.shop, self.http, self.key, self.base_url = shop, http, key, base_url
        self._send, self.log_path = send, log_path
        self.ask_after, self.end_after, self.tick = ask_after, end_after, tick
        self.live = live  # make voice calls with GPT-Live
        self.cart = Cart(shop)
        self.version = 0  # goes up when the order changes, so a stale click can't place it
        self.view = "start"  # start, welcome, order, menu, member, points, confirm, placed
        self.menu = {"section": "both", "tags": [], "named": []}  # named: items Spot just talked about
        self.hang_up_at = None  # set once an order is placed during a call
        self.last_reply = None  # the reply Spot was giving when the order was placed
        self.saying = (None, "")  # the line Spot is part way through: id, text
        self.mode = "idle"  # idle, connecting, voice, text
        self.offline = not key
        self.notice = COUNTER if self.offline else ""
        self.history = []
        self.agent = None
        self.failures = 0
        self.greeted = False
        self.loyalty_done = False  # they gave a number, joined, or said no
        self.suggested = None  # what to offer a member who has signed in
        self.finishing = False  # they want nothing else
        self.served = False  # an order was placed, so the next edit starts a new one
        self.clear_page = False
        self.joining = None  # the number being read back before a profile is made
        self.last_activity = time.monotonic()
        self.asked_at = None
        self.connecting = asyncio.Lock()
        self.watcher = asyncio.create_task(self._watch())

    # What the page sees

    async def push(self):
        if self.clear_page:
            self.clear_page = False
            await self._send({"type": "cleared"})
        menu = None
        if self.view == "menu":
            menu = {
                **self.menu,
                "items": [self._card(i) for i in self.shop.menu(self.menu["section"], self.menu["tags"])],
            }
        placed, member, reward = self.cart.placed, self.cart.member, self.cart.reward
        await self._send(
            {
                "type": "state",
                "view": self.view,
                "mode": self.mode,
                "ending": self.hang_up_at is not None,
                "offline": self.offline,
                "notice": self.notice,
                "menu": menu,
                "suggested": self._suggested_cards() if self.view == "welcome" else None,
                "version": self.version,
                "name": self.cart.name,
                "lines": [
                    {k: l[k] for k in ("id", "name", "options", "quantity", "allergens")}
                    | {"price": money(l["unit_cents"] * l["quantity"])}
                    for l in self.cart.lines
                ],
                "total": money(self.cart.total),
                "placed": placed
                and {
                    "number": placed["number"],
                    "name": placed["name"],
                    "total": money(placed["total_cents"]),
                    "points": placed["points"],
                },
                "member": member and {"name": member["name"], "points": member["points"]},
                "offers": [self._offer(r) for r in self.cart.offers()] if self.view == "points" else [],
                "reward": reward
                and {
                    "label": f"Free {reward}",
                    "cost": REWARDS[reward][1],
                    "price": money(self.cart.discount),
                },
            }
        )

    def _card(self, i):
        keys = ("name", "section", "description", "allergens", "allergens_depend_on", "sold_out")
        required = [c for o in i["options"].values() if o["required"] for c in o["choices"]]
        varies = any(c["price_cents"] for c in required)
        return {k: i[k] for k in keys} | {
            "price": ("from " if varies else "") + money(i["price_cents"]),
            "picture": f"/static/menu/{picture(i)}",
        }

    def _suggested_cards(self):
        s = self.suggested
        return {
            "usuals": [
                self._card(self.shop.find(u["name"]))
                | {k: u[k] for k in ("options", "allergens", "times")}
                | {"price": money(u["unit_cents"]), "allergens_depend_on": []}
                for u in s["usuals"]
            ],
            "similar": [self._card(i) | {"like": i["like"]} for i in s["similar"]],
            "popular": [self._card(i) for i in s["popular"]],
        }

    def _known(self):
        """What the model is told about a member's past orders."""
        s = self.suggested
        return s and {
            "usuals": [
                {"item": u["name"], "options": u["options"], "price": money(u["unit_cents"])}
                | {"contains": u["allergens"], "times_ordered": u["times"]}
                for u in s["usuals"]
            ],
            "new_to_them": [i["name"] for i in s["similar"]],
            "popular_here": [i["name"] for i in s["popular"]],
        }

    def _offer(self, reward):
        line = self.cart.reward_line(reward)
        return {
            "reward": reward,
            "cost": REWARDS[reward][1],
            "item": line["name"],
            "price": money(line["unit_cents"]),
        }

    def _write_log(self, **entry):
        with self.log_path.open("a") as f:
            f.write(
                json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "session": id(self), **entry}) + "\n"
            )

    async def _line(self, item_id, role, text):
        """Record a line of conversation. The customer's words can arrive after Spot's answer to
        them, so a blank line holds their place."""
        line = next((h for h in self.history if h["id"] == item_id), None)
        if line is None:
            private = self.view == "member"
            line = {"id": item_id, "role": role, "private": private}
            self.history.append(line)
        line["text"] = text
        if text:
            self._write_log(role=role, text="[loyalty step]" if line["private"] else hide_numbers(text))
        await self._send({"type": "line", "id": item_id, "role": role, "text": text})

    # Called by the agent

    def _active(self):
        self.last_activity, self.asked_at = time.monotonic(), None

    def answered(self):
        self._active()
        self.cart.heard_customer()

    async def started_talking(self, item_id, answers=True):
        # ponytail: any sound counts as an answer to the read-back, so a cough does too. The model still
        # has to hear a yes. Wait for a non-empty transcript here if it ever places without one.
        self._active()
        if answers:
            self.answered()
        await self._line(item_id, "Customer", "")

    async def heard(self, item_id, text):
        await self._line(item_id, "Customer", text)

    async def delta(self, item_id, text):
        await self._send({"type": "delta", "id": item_id, "text": text})
        self.saying = (item_id, (self.saying[1] if self.saying[0] == item_id else "") + text)
        await self._show_named(self.saying[1])

    async def _show_named(self, text):
        """Put the items Spot is talking about at the top of the menu."""
        if self.view in ("start", "order"):  # two suggestions or more means they are browsing again
            ordered = {l["name"] for l in self.cart.lines}
            items = [i for i in self.shop.menu() if i["name"] not in ordered and not i["sold_out"]]
            named = named_in(text, [i["name"] for i in self.shop.menu()])
            sections = {i["section"] for i in items if i["name"] in named}
            if sum(i["name"] in named for i in items) < 2:
                return
            section = sections.pop() if len(sections) == 1 else "both"
            self.menu, self.view = {"section": section, "tags": [], "named": []}, "menu"
        if self.view != "menu":
            return
        items = self.shop.menu(self.menu["section"], self.menu["tags"])
        named = named_in(text, [i["name"] for i in items])
        sold_out = {i["name"] for i in items if i["sold_out"]}
        named = [n for n in named if n not in sold_out][:3]
        if named and named != self.menu["named"]:
            self.menu["named"] = named
            await self.push()

    async def said(self, item_id, text):
        await self._line(item_id, "Spot", text)
        await self._show_named(text)

    async def finished_speaking(self, reply):
        """The customer has heard all of a reply. If it was the goodbye, the call is over."""
        if self.hang_up_at and reply != self.last_reply:
            self.hang_up_at = time.monotonic() + 0.5  # let the last word reach the speaker

    async def replied(self, ok):
        if self.asked_at is None:
            self.last_activity = time.monotonic()
        if ok:
            self.failures = 0
            return
        self.failures += 1
        if self.failures > 1:
            await self._go_offline("OpenAI failed twice in a row")
        else:
            self.notice = "Spot had trouble answering. Please say that again."
            await self.push()

    async def lost(self, agent):
        if agent is self.agent:
            if self.mode == "voice":
                notice = DROPPED
            else:
                notice = "Spot lost the connection. Please send that again." if agent.active else ""
            await self._end_agent(notice)

    async def setup_refused(self):
        await self._go_offline("OpenAI refused the session settings")

    async def run_tool(self, name, arguments):
        self.notice = ""
        try:
            args = json.loads(arguments)
            result = getattr(self, f"_tool_{name}")(**args)
        except OrderError as e:
            result = {"error": str(e)}
        except (AttributeError, KeyError, TypeError, ValueError):
            log.exception("Bad tool call %s", name)
            result = {"error": "That call was not valid. Check the tool and its arguments."}
        if name in ("find_member", "join_loyalty"):  # these hold a phone number
            self._write_log(tool=name, arguments="[loyalty step]", error="error" in result)
        else:
            self._write_log(tool=name, arguments=arguments, error=result.get("error"))
        await self.push()
        return result

    def _changed(self, view=None):
        self.version += 1
        if view:
            self.view = view
            self.finishing = view == "confirm"
        if self.served and not self.cart.placed:  # the next order may be for someone else
            self.served, self.loyalty_done, self.joining, self.suggested = False, False, None, None
            self.hang_up_at = None
            self.history, self.clear_page = [], True
        result = {"order": self.cart.summary()}
        if self.cart.take_lost_reward():
            self.notice = result["note"] = LOST_REWARD
        return result

    def _tool_show_menu(self, section, tags=()):
        tags = list(tags)
        items, note = self.shop.menu(section, tags), None
        if not items:
            note, tags = "Nothing matches every preference, so this is the whole section.", []
            items = self.shop.menu(section)
        self.menu, self.view = {"section": section, "tags": tags, "named": []}, "menu"
        return {
            "note": note,
            "items": [
                {
                    "name": i["name"],
                    "description": i["description"],
                    "price": f"from {money(i['price_cents'])}",
                    "sold_out": i["sold_out"],
                    "contains": i["allergens"],
                    "more_allergens_depend_on": i["allergens_depend_on"],
                    "options": {
                        g: [
                            {"name": c["name"], "adds": money(c["price_cents"]), "contains": c["allergens"]}
                            for c in o["choices"]
                        ]
                        for g, o in i["options"].items()
                    },
                }
                for i in items
            ],
        }

    def _tool_add_item(self, item, options=None, quantity=1):
        self.cart.add(item, options, quantity)
        return self._changed("order")

    def _tool_change_item(self, line_id, options=None, quantity=None):
        self.cart.change(line_id, options, quantity)
        return self._changed("order")

    def _tool_remove_item(self, line_id):
        self.cart.remove(line_id)
        return self._changed("order")

    # Finishing: membership, then points, then the read-back. The server decides what comes next.

    def _step(self):
        """Show the next question, and return what the model should do about it."""
        if not self.cart.lines:
            raise OrderError("The order is empty.")
        self.finishing = True
        if not self.loyalty_done:
            self.view = "member"
            return (
                "Ask if they are a loyalty member. If so, ask for their phone number and call find_member. "
                "If not, offer to make a free profile: get a first name and phone number and call "
                "join_loyalty. If they aren't interested or don't answer the question, call skip_loyalty."
            )
        offers = [self._offer(r) for r in self.cart.offers()]
        if offers:
            self.view = "points"
            self.cart.ask_points()
            choices = " or ".join(f"{o['cost']} points to get the {o['item']} free" for o in offers)
            return (
                f"They have {self.cart.member['points']} points. Ask if they want to use {choices}. Wait for "
                f"the answer, then call use_points with {' or '.join(o['reward'] for o in offers)}, or with "
                "none if they say no."
            )
        self.view = "confirm"
        return "Get a first name if there isn't one, then call review_order and read the order back."

    def _open_member(self, member):
        self.cart.set_member(member)
        self.loyalty_done, self.joining = True, None
        self.version += 1
        self.suggested = suggest(self.shop, member["id"])
        following = "Carry on with the order."
        if self.finishing and self.cart.lines:
            following = self._step()
        elif not self.cart.lines and not self.cart.placed and any(self.suggested.values()):
            self.view = "welcome"
            following = self._welcome()
        return f"First say: welcome back, {member['name']}, you have {member['points']} points. {following}"

    def _welcome(self):
        if not self.suggested["usuals"]:
            return "Then ask what they would like. The screen shows what is popular here."
        first = self.suggested["usuals"][0]
        what = ", ".join([first["name"], *first["options"].values()])
        ask = "their usual" if first["times"] > 1 else "what they had before"
        return (
            f"Then ask if they would like {ask}: {what}. It is on screen and not in the order yet. "
            "After a clear yes, call add_item with exactly those options. If they want something else, help with that."
        )

    def _member_result(self, member):
        following = self._open_member(member)
        return {"next": following, "past_orders": self._known(), **self.cart.summary()}

    def _tool_finish_order(self):
        return {"next": self._step(), "order": self.cart.summary()}

    def _tool_find_member(self, phone):
        return self._member_result(self.shop.find_member(phone))

    def _tool_join_loyalty(self, name, phone):
        name, phone = clean_name(name), clean_phone(phone)
        if self.joining != phone:
            self.joining = phone
            self.cart.await_answer()
        if not self.cart.answered:
            return {
                "next": "No profile yet. Read the whole phone number back, digit by digit, and ask if it is "
                "right. After a yes, call join_loyalty again with the same details."
            }
        return self._member_result(self.shop.join(name, phone)[0])

    def _tool_skip_loyalty(self):
        self._no_member()
        return {"next": self._step() if self.cart.lines else "Carry on with the order."}

    def _no_member(self):
        self.loyalty_done, self.joining, self.suggested = True, None, None
        if self.view == "welcome":
            self.view = "order" if self.cart.lines else "start"
        if self.cart.member and not self.cart.placed:  # it was the wrong profile
            self.cart.clear_member()
            self.version += 1

    def _tool_use_points(self, reward):
        self.cart.use_points(reward)
        self.version += 1
        return {"next": self._step(), "order": self.cart.summary()}

    def _unfinished(self):
        return not self.loyalty_done or self.cart.offers()

    def _place(self, review_id):
        reward = self.cart.reward
        try:
            number = self.cart.place(review_id)
            self.served = True
            if self.agent and self.mode == "voice":
                self.hang_up_at, self.last_reply = time.monotonic() + GOODBYE, self.agent.reply
            return number
        finally:
            if self.cart.reward != reward:  # placed, or the points were gone
                self.version += 1

    def _tool_review_order(self, name):
        if self.cart.lines and self._unfinished():
            return {"error": f"Not yet. {self._step()}"}
        review_id = self.cart.review(name)
        return {"review_id": review_id, **self._changed("confirm")}

    def _tool_place_order(self, review_id):
        if self.cart.lines and self._unfinished():
            return {"error": f"Not yet. {self._step()}"}
        number = self._place(review_id)
        self._changed("placed")
        placed = self.cart.placed
        return {"order_number": number, "total": money(placed["total_cents"]), "points": placed["points"]}

    # Agent lifecycle

    async def _connect(self, sdp=None):
        """Start a voice call when there is an offer, otherwise a text session. True if it worked."""
        async with self.connecting:
            if sdp is None and self.agent:
                return True
            await self._end_agent()
            self.mode = "connecting"
            await self.push()
            kind = LiveAgent if self.live and sdp is not None else Agent
            agent = kind(self.http, self.key, self.base_url, self)
            recent = [h for h in self.history if h["text"]][-HISTORY:]
            step = self._step() if self._mid_step() else ""
            order = self.cart.summary() | {"past_orders": self._known()}
            setup = build_instructions(self.shop, order, recent, step), build_tools(self.shop)
            try:
                if sdp is None:
                    await agent.connect_text(*setup)
                else:
                    answer = await agent.connect_voice(sdp, *setup)
            except AgentUnavailable as e:
                await self._go_offline(str(e))
                return False
            self.agent, self.offline, self.notice, self.failures = agent, False, "", 0
            self.greeted = False
            self.mode = "text" if sdp is None else "voice"
            self._active()
            if sdp is not None:
                await self._send({"type": "answer", "sdp": answer})
            await self.push()
            return True

    async def _end_agent(self, notice=""):
        agent, self.agent = self.agent, None
        self.hang_up_at = None
        if agent:
            agent.closing = True  # from here on, nothing it asks for is run
        had_call, self.mode, self.notice = self.mode in ("voice", "connecting"), "idle", notice
        if had_call:  # the page also closes its microphone
            await self._send({"type": "hangup"})
        await self.push()
        if agent:
            await agent.close()

    async def _go_offline(self, reason):
        log.error("Voice ordering is unavailable: %s", reason)
        self.offline = True
        await self._end_agent(COUNTER)

    async def _watch(self):
        """End finished and quiet calls. An open call costs money and hears everyone nearby."""
        while True:
            await asyncio.sleep(self.tick)
            if self.mode != "voice" or not self.agent:
                continue
            now = time.monotonic()
            if self.hang_up_at:
                if now > self.hang_up_at:
                    await self._end_agent()
            elif self.asked_at is None and now - self.last_activity > self.ask_after:
                self.asked_at = now
                if not self.cart.placed:
                    await self.agent.say("The customer has gone quiet. Ask if they are still there.")
            elif self.asked_at and now - self.asked_at > self.end_after:
                await self._end_agent(
                    ""
                    if self.cart.placed
                    else "I ended the call because it went quiet. Your order is still here."
                )

    async def close(self):
        self.watcher.cancel()
        agent, self.agent = self.agent, None
        if agent:
            await agent.close()

    # Called by the page

    async def command(self, message):
        """Handle one message from the page. Anything malformed is dropped."""
        kind = message.pop("type", None)
        fields = MESSAGES.get(kind) if isinstance(kind, str) else None
        if fields is None or {k: type(v) for k, v in message.items()} != fields:
            log.warning("Ignored a malformed message from the page")
            return
        if kind in EDITS and self.offline:
            return await self.push()
        self._active()
        self.notice = ""
        try:
            await getattr(self, f"_on_{kind}")(**message)
        except OrderError as e:
            self.notice = str(e)
        await self.push()

    async def _note(self, text, respond=False):
        if self.agent:
            placed = self.cart.placed  # the cart is empty by then, so its total would say $0.00
            order = (
                f"Order {placed['number']} is placed. Its total is {money(placed['total_cents'])}. "
                f"Loyalty points: {json.dumps(placed['points'])}."
                if placed
                else f"The order is now: {json.dumps(self.cart.summary())}"
            )
            await self.agent.note(
                f"{text} {order}",
                respond and self.mode == "voice",
            )

    async def _on_offer(self, sdp):
        await self._connect(sdp)

    def _mid_step(self):
        return self.cart.lines and self.view in ("member", "points", "confirm")

    async def _on_voice_ready(self):
        if self.agent and self.mode == "voice" and not self.greeted:  # audio can reconnect mid-call
            self.greeted = True
            said = any(h["text"] for h in self.history)
            if self._mid_step():
                await self.agent.note(
                    f"The customer can hear you now. Carry on from here: {self._step()}", True
                )
            elif self.view == "welcome" and not said and not self.cart.lines:
                await self.agent.say(
                    f"The customer can hear you now. Say: Hi {self.cart.member['name']}, welcome back to Spot Cafe! "
                    + self._welcome()
                )
            else:
                await self.agent.say(
                    "The customer can hear you now. Pick up where you left off, in one sentence."
                    if said
                    else "The customer can hear you now. Say: Hi, welcome to Spot Cafe! What can I get you?"
                )

    async def _on_stop(self):
        await self._end_agent()

    async def _on_call_failed(self):
        await self._end_agent(DROPPED)

    async def _on_retry(self):
        await self._connect()

    async def _on_text(self, text):
        text = text.strip()
        if not text:
            return
        if len(text) > 500:
            raise OrderError("That message is too long. Please keep it under 500 characters.")
        if self.view == "start":
            self.view = "order"
        # Connect first: the message must not also be in the history the model starts with.
        connected = await self._connect()
        await self._line(f"typed-{time.monotonic_ns()}", "Customer", text)
        self.cart.heard_customer()
        if connected:
            await self.agent.customer_typed(text)

    async def _on_add(self, item):
        found = self.shop.find(item)
        needed = [g for g, o in found["options"].items() if o["required"]]
        if found["sold_out"] or not needed:
            self.cart.add(item)
            self._changed("order" if self.view == "start" else None)
            await self._note(f"The customer pressed Add on {found['name']}.")
        elif await self._connect():
            await self._send({"type": "answer_needed"})
            await self.agent.note(
                f"The customer pressed Add on {found['name']}. It is not in the order yet. "
                f"Ask them for: {', '.join(needed)}. Then call add_item.",
                True,
            )

    async def _on_usual(self, item):
        usual = next((u for u in (self.suggested or {}).get("usuals", ()) if u["name"] == item), None)
        if usual:
            self.cart.add(item, usual["options"])
            self._changed()
            await self._note(f"The customer pressed Add on their usual {item}. It is in the order.")

    async def _on_quantity(self, line, quantity):
        self.cart.change(line, None, quantity)
        self._changed()
        await self._note("The customer changed a quantity.")

    async def _on_remove(self, line):
        self.cart.remove(line)
        self._changed()
        await self._note("The customer removed an item.")

    async def _on_menu(self, section):
        if section not in ("drinks", "food", "both"):
            return
        await self._leave_confirm()
        self.menu, self.view = {"section": section, "tags": [], "named": []}, "menu"

    async def _on_order(self):
        await self._leave_confirm()
        if self.cart.placed:
            self.view = "placed"
        else:  # with nothing ordered yet, their suggestions are more use than an empty order
            fresh = self.suggested and any(self.suggested.values()) and not self.cart.lines
            self.view = "welcome" if fresh else "order"

    async def _leave_confirm(self):
        if self.view == "confirm":
            self.cart.withdraw_review()
            await self._note(
                "The customer left the confirm screen, so they are not ready to place the order. "
                "Read it back again before placing it."
            )

    async def _on_review(self):
        await self._note(f"The customer pressed Review order. {self._step()}", True)

    async def _on_find(self, phone):
        try:
            member = self.shop.find_member(phone)
        except OrderError as e:
            joining = "join for free" if self.view == "member" else "join when you finish your order"
            text = f"{e} Check the number, or {joining}."
            return await self._send({"type": "find_error", "text": text})
        await self._typed_member(member)

    async def _on_join(self, name, phone):
        await self._typed_member(self.shop.join(name, phone)[0])

    async def _typed_member(self, member):
        if self.cart.placed:
            return
        following = self._open_member(member)
        await self._note(
            f"The customer typed their loyalty number. They are {member['name']} with "
            f"{member['points']} points. Their past orders: {json.dumps(self._known())}. {following}",
            True,
        )

    async def _on_skip(self):
        self._no_member()
        await self._note(f"The customer skipped the loyalty question. {self._step()}", True)

    async def _on_not_me(self):
        if self.cart.placed:
            return
        signing_in = self.view == "welcome"
        self._no_member()
        self.loyalty_done = False
        following = "Ask what they would like." if signing_in else self._step()
        await self._note(f"The customer said that profile is not theirs, so it was closed. {following}", True)

    async def _on_reward(self, choice):
        self.cart.ask_points()
        self.cart.heard_customer()  # pressing the button is the answer
        self.cart.use_points(choice)
        self.version += 1
        await self._note(f"The customer pressed a button to use points for: {choice}. {self._step()}", True)

    async def _on_name(self, name):
        if self.cart.placed or not name.strip() or name.strip() == self.cart.name:
            return
        if self.view != "confirm":  # they typed it, then the screen moved on
            self.cart.name = clean_name(name)
        else:
            review_id = self.cart.review(name)
            await self._note(f"The customer typed the pickup name. The review_id is now {review_id}.")

    async def _on_place(self, version, name):
        if self.cart.placed:
            return  # a double click
        if version != self.version:
            raise OrderError("The order just changed. Please check it, then place it.")
        if self.cart.lines and self._unfinished():
            self._step()
            raise OrderError("Please answer this first.")
        review_id = self.cart.review(name)
        self.cart.heard_customer()  # pressing the button is the yes
        number = self._place(review_id)
        self._changed("placed")
        self._write_log(button="place", number=number)
        await self._note(
            f"The customer placed the order with the button. It is order {number}. "
            "Tell them the number, their new points if they are a member, and to pay at the counter. Then say goodbye.",
            True,
        )

    async def _on_new_order(self):
        await self._end_agent()
        self.cart, self.history, self.view = Cart(self.shop), [], "start"
        self.loyalty_done, self.finishing, self.joining, self.served = False, False, None, False
        self.suggested = None
        self._changed()
        await self._send({"type": "cleared"})
