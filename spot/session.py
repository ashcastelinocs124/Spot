"""One customer's visit: the screen they see, their order, and the agent helping them."""

import asyncio
import json
import logging
import time

from .agent import Agent, AgentUnavailable, build_instructions, build_tools
from .shop import Cart, OrderError, money

log = logging.getLogger("spot")
DROPPED = "The call dropped. Your order is still here."
COUNTER = "Spot can't take orders right now. Please order at the counter."
HISTORY = 20

# Every message the page may send, and the type of each field.
MESSAGES = {
    "offer": {"sdp": str},
    "voice_ready": {},
    "call_failed": {},
    "stop": {},
    "retry": {},
    "text": {"text": str},
    "add": {"item": str},
    "quantity": {"line": int, "quantity": int},
    "remove": {"line": int},
    "menu": {"section": str},
    "order": {},
    "review": {},
    "name": {"name": str},
    "place": {"version": int, "name": str},
    "new_order": {},
}
EDITS = {"add", "quantity", "remove", "review", "name", "place", "text", "new_order"}


class Session:
    def __init__(self, shop, http, key, base_url, send, log_path, ask_after, end_after, tick):
        self.shop, self.http, self.key, self.base_url = shop, http, key, base_url
        self._send, self.log_path = send, log_path
        self.ask_after, self.end_after, self.tick = ask_after, end_after, tick
        self.cart = Cart(shop)
        self.version = 0  # goes up when the order changes, so a stale click can't place it
        self.view = "start"  # start, order, menu, confirm, placed
        self.menu = {"section": "both", "tags": []}
        self.mode = "idle"  # idle, connecting, voice, text
        self.offline = not key
        self.notice = COUNTER if self.offline else ""
        self.history = []
        self.agent = None
        self.failures = 0
        self.greeted = False
        self.last_activity = time.monotonic()
        self.asked_at = None
        self.connecting = asyncio.Lock()
        self.watcher = asyncio.create_task(self._watch())

    # What the page sees

    async def push(self):
        menu = None
        if self.view == "menu":
            menu = {
                **self.menu,
                "items": [
                    {
                        k: i[k]
                        for k in (
                            "name",
                            "section",
                            "description",
                            "allergens",
                            "allergens_depend_on",
                            "sold_out",
                        )
                    }
                    | {
                        "price": (
                            "from "
                            if any(
                                c["price_cents"]
                                for o in i["options"].values()
                                if o["required"]
                                for c in o["choices"]
                            )
                            else ""
                        )
                        + money(i["price_cents"])
                    }
                    for i in self.shop.menu(self.menu["section"], self.menu["tags"])
                ],
            }
        placed = self.cart.placed
        await self._send(
            {
                "type": "state",
                "view": self.view,
                "mode": self.mode,
                "offline": self.offline,
                "notice": self.notice,
                "menu": menu,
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
                },
            }
        )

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
            line = {"id": item_id, "role": role}
            self.history.append(line)
        line["text"] = text
        if text:
            self._write_log(role=role, text=text)
        await self._send({"type": "line", **line})

    # Called by the agent

    def _active(self):
        self.last_activity, self.asked_at = time.monotonic(), None

    async def started_talking(self, item_id):
        # ponytail: any sound counts as an answer to the read-back, so a cough does too. The model still
        # has to hear a yes. Wait for a non-empty transcript here if it ever places without one.
        self._active()
        self.cart.heard_customer()
        await self._line(item_id, "Customer", "")

    async def heard(self, item_id, text):
        await self._line(item_id, "Customer", text)

    async def delta(self, item_id, text):
        await self._send({"type": "delta", "id": item_id, "text": text})

    async def said(self, item_id, text):
        await self._line(item_id, "Spot", text)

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
        try:
            args = json.loads(arguments)
            result = getattr(self, f"_tool_{name}")(**args)
        except OrderError as e:
            result = {"error": str(e)}
        except (AttributeError, KeyError, TypeError, ValueError):
            log.exception("Bad tool call %s", name)
            result = {"error": "That call was not valid. Check the tool and its arguments."}
        self._write_log(tool=name, arguments=arguments, error=result.get("error"))
        self.notice = ""
        await self.push()
        return result

    def _changed(self, view=None):
        self.version += 1
        if view:
            self.view = view
        return {"order": self.cart.summary()}

    def _tool_show_menu(self, section, tags=()):
        tags = list(tags)
        items, note = self.shop.menu(section, tags), None
        if not items:
            note, tags = "Nothing matches every preference, so this is the whole section.", []
            items = self.shop.menu(section)
        self.menu, self.view = {"section": section, "tags": tags}, "menu"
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

    def _tool_review_order(self, name):
        review_id = self.cart.review(name)
        return {"review_id": review_id, **self._changed("confirm")}

    def _tool_place_order(self, review_id):
        number = self.cart.place(review_id)
        self._changed("placed")
        return {"order_number": number, "total": money(self.cart.placed["total_cents"])}

    # Agent lifecycle

    async def _connect(self, sdp=None):
        """Start a voice call when there is an offer, otherwise a text session. True if it worked."""
        async with self.connecting:
            if sdp is None and self.agent:
                return True
            await self._end_agent()
            self.mode = "connecting"
            await self.push()
            agent = Agent(self.http, self.key, self.base_url, self)
            recent = [h for h in self.history if h["text"]][-HISTORY:]
            setup = build_instructions(self.shop, self.cart.summary(), recent), build_tools(self.shop)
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
                if self.view == "start":
                    self.view = "order"
                await self._send({"type": "answer", "sdp": answer})
            await self.push()
            return True

    async def _end_agent(self, notice=""):
        agent, self.agent = self.agent, None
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
        """End quiet calls, because an open call costs money."""
        while True:
            await asyncio.sleep(self.tick)
            if self.mode != "voice" or not self.agent:
                continue
            now = time.monotonic()
            if self.asked_at is None and now - self.last_activity > self.ask_after:
                self.asked_at = now
                if not self.cart.placed:
                    await self.agent.note("The customer has gone quiet. Ask if they are still there.", True)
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
            await self.agent.note(
                f"{text} The order is now: {json.dumps(self.cart.summary())}",
                respond and self.mode == "voice",
            )

    async def _on_offer(self, sdp):
        await self._connect(sdp)

    async def _on_voice_ready(self):
        if self.agent and self.mode == "voice" and not self.greeted:  # audio can reconnect mid-call
            self.greeted = True
            said = any(h["text"] for h in self.history)
            await self.agent.note(
                "The customer can hear you now. "
                + (
                    "Pick up where you left off, in one sentence."
                    if said
                    else "Say hi and ask what you can get them, in one sentence."
                ),
                True,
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
        self.menu, self.view = {"section": section, "tags": []}, "menu"

    async def _on_order(self):
        await self._leave_confirm()
        self.view = "placed" if self.cart.placed else "order"

    async def _leave_confirm(self):
        if self.view == "confirm":
            self.cart.withdraw_review()
            await self._note(
                "The customer left the confirm screen, so they are not ready to place the order. "
                "Read it back again before placing it."
            )

    async def _on_review(self):
        if not self.cart.lines:
            raise OrderError("Your order is empty.")
        self.view = "confirm"
        await self._note(
            "The customer pressed Review order. If there is no name, ask for one. "
            "Then call review_order and read it back.",
            True,
        )

    async def _on_name(self, name):
        if name.strip() and name.strip() != self.cart.name:
            review_id = self.cart.review(name)
            await self._note(f"The customer typed the pickup name. The review_id is now {review_id}.")

    async def _on_place(self, version, name):
        if self.cart.placed:
            return  # a double click
        if version != self.version:
            raise OrderError("The order just changed. Please check it, then place it.")
        review_id = self.cart.review(name)
        self.cart.heard_customer()  # pressing the button is the yes
        number = self.cart.place(review_id)
        self._changed("placed")
        self._write_log(button="place", number=number)
        await self._note(
            f"The customer placed the order with the button. It is order {number}. "
            "Tell them the number and to pay at the counter.",
            True,
        )

    async def _on_new_order(self):
        await self._end_agent()
        self.cart, self.history, self.view = Cart(self.shop), [], "start"
        self._changed()
        await self._send({"type": "cleared"})
