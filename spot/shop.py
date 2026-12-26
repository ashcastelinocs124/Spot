"""Menu, order rules and storage. Nothing in here knows about voice or the web."""

import json
import re
import secrets
import sqlite3
import time
from pathlib import Path

MAX_QUANTITY = 20
MAX_LINES = 30
MAX_NAME = 40
EARN = 10  # points for each unit bought
REWARDS = {"drink": ("drinks", 50), "food": ("food", 100)}  # reward: (menu section, points it costs)

PICTURES = Path(__file__).parent / "static" / "menu"

SCHEMA = """
CREATE TABLE IF NOT EXISTS item (
  name TEXT PRIMARY KEY COLLATE NOCASE, section TEXT NOT NULL CHECK (section IN ('drinks', 'food')),
  description TEXT NOT NULL, price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
  tags TEXT NOT NULL, allergens TEXT NOT NULL, sold_out INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS choice (
  item TEXT NOT NULL COLLATE NOCASE REFERENCES item(name), grp TEXT NOT NULL, name TEXT NOT NULL,
  price_cents INTEGER NOT NULL, required INTEGER NOT NULL, allergens TEXT NOT NULL,
  PRIMARY KEY (item, grp, name));
CREATE TABLE IF NOT EXISTS orders (
  number INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, total_cents INTEGER NOT NULL,
  placed_at REAL NOT NULL, done_at REAL);
CREATE TABLE IF NOT EXISTS order_line (
  number INTEGER NOT NULL REFERENCES orders(number), name TEXT NOT NULL, options TEXT NOT NULL,
  quantity INTEGER NOT NULL, unit_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS member (
  id INTEGER PRIMARY KEY, phone TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  points INTEGER NOT NULL DEFAULT 0 CHECK (points >= 0), joined_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS points_history (
  member INTEGER NOT NULL REFERENCES member(id), number INTEGER NOT NULL REFERENCES orders(number),
  change INTEGER NOT NULL, reason TEXT NOT NULL CHECK (reason IN ('earned', 'used')));
"""


class OrderError(Exception):
    """A rule was broken. The message is safe to show or say to the customer."""


def money(cents):
    return f"${cents / 100:.2f}"


def _key(text):
    return " ".join(str(text).split()).casefold()


def clean_name(name):
    name = " ".join(str(name).split())
    if not name:
        raise OrderError("A first name is needed.")
    if len(name) > MAX_NAME:
        raise OrderError(f"The name can be at most {MAX_NAME} characters.")
    return name


def clean_phone(phone):
    match = re.fullmatch(r"\+?1?([2-9][0-9]{9})", re.sub(r"[\s().-]", "", str(phone)))
    if not match:
        raise OrderError("Enter a 10-digit phone number.")
    return match[1]


def picture(item):
    """The item's picture file, named after it: "Cold brew" is cold-brew.jpg. Otherwise a plain drawing."""
    name = re.sub(r"[^a-z0-9]+", "-", item["name"].lower()).strip("-")
    found = (f"{name}{kind}" for kind in (".jpg", ".svg") if (PICTURES / f"{name}{kind}").is_file())
    return next(found, f"{item['section']}.svg")


def named_in(text, names):
    """The menu items a sentence names, in the order it names them."""

    # ponytail: full names only, so "the muffin" is missed. Add nicknames to menu.json if Spot shortens names.
    def plain(s):
        return f" {' '.join(w for w in re.findall(r'[^\W_]+', s.lower()) if w != 'and')} "

    text, found = plain(text), {}
    for name in sorted(names, key=len, reverse=True):  # so "iced latte" is not also a latte
        for match in re.finditer(rf"(?<= ){re.escape(plain(name).strip())}s?(?= )", text):
            found.setdefault(name, match.start())
            text = text[: match.start()] + "#" * len(match[0]) + text[match.end() :]
    return sorted(found, key=found.get)


class Shop:
    def __init__(self, db_path, menu_path):
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {c["name"] for c in self.db.execute("PRAGMA table_info(orders)")}
        if "member" not in columns:  # a database from before loyalty points
            self.db.execute("ALTER TABLE orders ADD COLUMN member INTEGER REFERENCES member(id)")
        if "discount_cents" not in columns:
            self.db.execute("ALTER TABLE orders ADD COLUMN discount_cents INTEGER NOT NULL DEFAULT 0")
        self._load_menu(json.loads(menu_path.read_text()))

    def close(self):
        self.db.close()

    def _load_menu(self, items):
        """menu.json is the file the owner edits; it replaces the menu tables on every start."""
        with self.db:
            self.db.execute("DELETE FROM choice")
            self.db.execute("DELETE FROM item")
            for i in items:
                self.db.execute(
                    "INSERT INTO item VALUES (?,?,?,?,?,?,?)",
                    (
                        i["name"],
                        i["section"],
                        i["description"],
                        i["price_cents"],
                        json.dumps(i["tags"]),
                        json.dumps(i["allergens"]),
                        i.get("sold_out", False),
                    ),
                )
                for option in i["options"]:
                    for c in option["choices"]:
                        self.db.execute(
                            "INSERT INTO choice VALUES (?,?,?,?,?,?)",
                            (
                                i["name"],
                                option["group"],
                                c["name"],
                                c.get("price_cents", 0),
                                option["required"],
                                json.dumps(c.get("allergens", [])),
                            ),
                        )

    def _item(self, row):
        options = {}
        for c in self.db.execute("SELECT * FROM choice WHERE item = ? ORDER BY rowid", (row["name"],)):
            option = options.setdefault(c["grp"], {"required": bool(c["required"]), "choices": []})
            option["choices"].append(
                {"name": c["name"], "price_cents": c["price_cents"], "allergens": json.loads(c["allergens"])}
            )
        return {
            "name": row["name"],
            "section": row["section"],
            "description": row["description"],
            "price_cents": row["price_cents"],
            "tags": json.loads(row["tags"]),
            "allergens": json.loads(row["allergens"]),
            "sold_out": bool(row["sold_out"]),
            "options": options,
            "allergens_depend_on": [
                g for g, o in options.items() if any(c["allergens"] for c in o["choices"])
            ],
        }

    def menu(self, section="both", tags=()):
        items = [self._item(r) for r in self.db.execute("SELECT * FROM item ORDER BY rowid")]
        return [i for i in items if section in ("both", i["section"]) and set(tags) <= set(i["tags"])]

    def find(self, name):
        row = self.db.execute("SELECT * FROM item WHERE name = ?", (" ".join(str(name).split()),)).fetchone()
        if row is None:
            raise OrderError(f"{str(name)[:60]} is not on the menu.")
        return self._item(row)

    def find_member(self, phone):
        phone = clean_phone(phone)
        row = self.db.execute("SELECT id, name, points FROM member WHERE phone = ?", (phone,)).fetchone()
        if row is None:
            raise OrderError(f"There is no loyalty profile for the number ending in {phone[-4:]}.")
        return dict(row)

    def join(self, name, phone):
        """Returns the member and whether they are new. A known number keeps its profile and name."""
        name, phone = clean_name(name), clean_phone(phone)
        with self.db:
            created = self.db.execute(
                "INSERT OR IGNORE INTO member (phone, name, joined_at) VALUES (?,?,?)",
                (phone, name, time.time()),
            ).rowcount
        return self.find_member(phone), created == 1

    def points(self, member_id):
        return self.db.execute("SELECT points FROM member WHERE id = ?", (member_id,)).fetchone()["points"]

    def save(self, name, lines, discount=0, member_id=None, used=0, earned=0):
        """Save the order and its points together, or neither."""
        with self.db:
            subtotal = sum(line["unit_cents"] * line["quantity"] for line in lines)
            number = self.db.execute(
                "INSERT INTO orders (name, total_cents, placed_at, member, discount_cents) VALUES (?,?,?,?,?)",
                (name, subtotal - discount, time.time(), member_id, discount),
            ).lastrowid
            if member_id is not None:
                paid = self.db.execute(
                    "UPDATE member SET points = points - ? + ? WHERE id = ? AND points >= ?",
                    (used, earned, member_id, used),
                ).rowcount
                if not paid:
                    raise OrderError(
                        "There are no longer enough points for that reward, so it came off. Check the new total before placing the order."
                    )
                changes = [(member_id, number, -used, "used"), (member_id, number, earned, "earned")]
                self.db.executemany(
                    "INSERT INTO points_history VALUES (?,?,?,?)", [c for c in changes if c[2]]
                )
            self.db.executemany(
                "INSERT INTO order_line VALUES (?,?,?,?,?)",
                [
                    (number, l["name"], json.dumps(l["options"]), l["quantity"], l["unit_cents"])
                    for l in lines
                ],
            )
        return number

    def orders(self):
        """Orders still to make, oldest first."""
        result = []
        for o in self.db.execute("SELECT * FROM orders WHERE done_at IS NULL ORDER BY number"):
            lines = self.db.execute(
                "SELECT * FROM order_line WHERE number = ? ORDER BY rowid", (o["number"],)
            )
            result.append(
                {
                    "number": o["number"],
                    "name": o["name"],
                    "total_cents": o["total_cents"],
                    "waiting_minutes": max(0, int((time.time() - o["placed_at"]) // 60)),
                    "lines": [
                        {
                            "name": l["name"],
                            "options": json.loads(l["options"]),
                            "quantity": l["quantity"],
                            "unit_cents": l["unit_cents"],
                        }
                        for l in lines
                    ],
                }
            )
        return result

    def set_done(self, number, done):
        with self.db:
            return (
                self.db.execute(
                    "UPDATE orders SET done_at = ? WHERE number = ?", (time.time() if done else None, number)
                ).rowcount
                == 1
            )


class Cart:
    """One customer's order in progress."""

    def __init__(self, shop):
        self.shop = shop
        self.lines = []
        self.name = ""
        self.placed = None  # {"number", "name", "total_cents"} once saved
        self.review_id = None
        self._answered = False  # has the customer done anything since the review?
        self._next_line = 1
        self.member = None  # {"id", "name", "points"}
        self.reward = None  # a key of REWARDS
        self._asked = set()  # rewards the customer has been asked about
        self._declined = set()
        self._lost_reward = False

    @property
    def total(self):
        return sum(line["unit_cents"] * line["quantity"] for line in self.lines) - self.discount

    @property
    def discount(self):
        return self.reward_line(self.reward)["unit_cents"] if self.reward else 0

    def reward_line(self, reward):
        """The dearest line a reward could cover, or None."""
        section = REWARDS[reward][0]
        fits = [line for line in self.lines if line["section"] == section]
        return max(fits, key=lambda line: line["unit_cents"], default=None)

    def _affordable(self):
        if not self.member:
            return []
        return [
            r for r, (_, cost) in REWARDS.items() if self.member["points"] >= cost and self.reward_line(r)
        ]

    def offers(self):
        """Rewards still worth asking about."""
        return [] if self.reward else [r for r in self._affordable() if r not in self._declined]

    def clear_member(self):
        self.member, self.name = None, ""
        self.reward, self.review_id = None, None
        self._asked, self._declined = set(), set()

    def take_lost_reward(self):
        """True once after an edit removed the item a reward was covering."""
        lost, self._lost_reward = self._lost_reward, False
        return lost

    def set_member(self, member):
        self.member = member
        self.name = member["name"]
        self.reward, self.review_id = None, None
        self._asked, self._declined = set(), set()

    def ask_points(self):
        """The customer is being asked about offers() now. Only what they do next can be a yes."""
        if set(self.offers()) != self._asked:
            self._asked = set(self.offers())
            self._answered = False

    def use_points(self, reward):
        if reward == "none":
            self._declined |= set(self._affordable())
            self.reward = None
        elif reward not in REWARDS:
            raise OrderError("That is not a reward. The choices are drink, food or none.")
        elif reward not in self._affordable():
            raise OrderError(f"The points or the order don't allow a free {reward}.")
        elif reward not in self._asked or not self._answered:
            self._asked.add(reward)  # so a yes after this counts
            self._answered = False
            raise OrderError("Ask the customer if they want to use their points, then wait for a yes.")
        else:
            self.reward = reward
        self.review_id = None
        self._answered = False  # that answer is used up

    def _edited(self):
        self.review_id = None
        self._asked = set()  # the offer may have changed, so an earlier answer no longer counts
        if self.placed:  # this starts a new order, maybe for someone else
            self.placed = None
            self.clear_member()
        if self.reward and not self.reward_line(self.reward):
            self.reward, self._lost_reward = None, True

    def _line(self, line_id):
        for line in self.lines:
            if line["id"] == line_id:
                return line
        raise OrderError(f"There is no line {line_id} in the order.")

    def _quantity(self, quantity):
        if type(quantity) is not int or not 1 <= quantity <= MAX_QUANTITY:
            raise OrderError(f"The quantity must be 1 to {MAX_QUANTITY}. Larger orders need a staff member.")
        return quantity

    def _build(self, item_name, options):
        """Check the choices and return the parts of a line that depend on them."""
        item = self.shop.find(item_name)
        if item["sold_out"]:
            raise OrderError(f"{item['name']} is sold out.")
        wanted = {_key(g): _key(c) for g, c in options.items()}
        groups = {_key(g): g for g in item["options"]}
        for group in wanted:
            if group not in groups:
                raise OrderError(f"{item['name']} has no {group[:40]} option.")
        chosen, missing, price, allergens = {}, [], item["price_cents"], set(item["allergens"])
        for key, group in groups.items():
            option = item["options"][group]
            names = ", ".join(c["name"] for c in option["choices"])
            if key not in wanted or (wanted[key] == "none" and not option["required"]):
                if option["required"]:
                    missing.append(f"{group} ({names})")
                continue
            choice = next((c for c in option["choices"] if _key(c["name"]) == wanted[key]), None)
            if choice is None:
                raise OrderError(
                    f"That is not a {group} we have for {item['name']}. The choices are {names}."
                )
            chosen[group] = choice["name"]
            price += choice["price_cents"]
            allergens |= set(choice["allergens"])
        if missing:
            raise OrderError(f"{item['name']} is not added yet. Ask the customer for: {'; '.join(missing)}.")
        return {
            "name": item["name"],
            "section": item["section"],
            "options": chosen,
            "unit_cents": price,
            "allergens": sorted(allergens),
        }

    def add(self, item_name, options=None, quantity=1):
        quantity = self._quantity(quantity)
        built = self._build(item_name, options or {})
        same = next((l for l in self.lines if all(l[k] == built[k] for k in ("name", "options"))), None)
        if same:
            same["quantity"] = self._quantity(same["quantity"] + quantity)
        elif len(self.lines) >= MAX_LINES:
            raise OrderError(f"An order can have at most {MAX_LINES} different items.")
        else:
            self.lines.append({"id": self._next_line, "quantity": quantity, **built})
            self._next_line += 1
        self._edited()

    def change(self, line_id, options=None, quantity=None):
        line = self._line(line_id)
        quantity = line["quantity"] if quantity is None else self._quantity(quantity)
        # Compare group names loosely, so {"Milk": ...} replaces the old milk.
        merged = {_key(g): c for g, c in line["options"].items()}
        merged |= {_key(g): c for g, c in (options or {}).items()}
        line.update(self._build(line["name"], merged), quantity=quantity)
        self._edited()

    def remove(self, line_id):
        self.lines.remove(self._line(line_id))
        self._edited()

    def withdraw_review(self):
        self.review_id = None

    def review(self, name):
        name = clean_name(name)
        if self.placed:
            raise OrderError(f"This order is already placed. It is number {self.placed['number']}.")
        if not self.lines:
            raise OrderError("The order is empty.")
        self.name = name
        self.review_id = secrets.token_hex(4)
        self._answered = False
        return self.review_id

    @property
    def answered(self):
        return self._answered

    def await_answer(self):
        self._answered = False

    def heard_customer(self):
        self._answered = True

    def place(self, review_id):
        if self.placed:  # any edit starts a new order and clears this
            return self.placed["number"]
        if not self.review_id or review_id != self.review_id:
            raise OrderError("The order changed or was not read back. Call review_order again first.")
        if not self._answered:
            raise OrderError("Read the order back, then wait for the customer to say yes.")
        total, points = self.total, None
        if self.member:
            units = sum(line["quantity"] for line in self.lines)
            used = REWARDS[self.reward][1] if self.reward else 0
            points = {"used": used, "earned": EARN * (units - bool(self.reward))}
            try:
                number = self.shop.save(
                    self.name, self.lines, self.discount, self.member["id"], used, points["earned"]
                )
            except OrderError:  # another page spent them first
                self.reward, self.review_id = None, None
                self.member["points"] = self.shop.points(self.member["id"])
                raise
            points["balance"] = self.member["points"] = self.shop.points(self.member["id"])
        else:
            number = self.shop.save(self.name, self.lines)
        self.placed = {"number": number, "name": self.name, "total_cents": total, "points": points}
        self.lines, self.review_id, self.reward = [], None, None
        self.name = self.member["name"] if self.member else ""
        self._asked, self._declined = set(), set()
        return number

    def summary(self):
        """The order as the voice model sees it."""
        return {
            "lines": [
                {
                    "line_id": l["id"],
                    "quantity": l["quantity"],
                    "item": l["name"],
                    "options": l["options"],
                    "price": money(l["unit_cents"] * l["quantity"]),
                    "contains": l["allergens"],
                }
                for l in self.lines
            ],
            "member": self.member and {"name": self.member["name"], "points": self.member["points"]},
            "free": self.reward and self.reward_line(self.reward)["name"],
            "total": money(self.total),
            "name": self.name or None,
        }
