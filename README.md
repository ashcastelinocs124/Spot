# Spot

A voice agent that takes coffee shop orders on a web page. Customers talk or type. Spot shows the menu to
people who are browsing, checks every item and price against its database, reads the order back, and saves
it after a yes. Loyalty members earn and use points. A second page shows baristas what to make, and a
third shows sales, best sellers, busy hours and top customers.

This is a demo. It only runs on your own computer, and customers pay at the counter.

The [Spot slide deck (PDF, 24 slides)](docs/spot-deck.pdf) covers the problem, the design, the tests, the cost and
what a real shop would still need.

## How it works

```mermaid
flowchart TD
    accTitle: How Spot takes an order
    accDescr: The customer talks to OpenAI's voice model through the web page. The model asks the Spot server to look up the menu and change the order. The server checks every rule against the database, and saved orders appear on the barista page. The steps are listed below the diagram.

    customer(["Customer talks, types or taps"]) --> page["Customer page<br/>menu, order and confirm screens"]
    page <-->|"live audio"| model["OpenAI voice model<br/>is the customer ordering or browsing?"]
    page <-->|"typed text and buttons,<br/>screen updates"| server["Spot server<br/>holds the order, checks every rule"]
    model <-->|"show menu, add, change, remove,<br/>loyalty, points, review, place"| server
    server <-->|"items, prices, sold out,<br/>saved orders"| db[("SQLite database")]
    server -->|"new orders"| barista["Barista page<br/>mark done, undo"]
```

1. The customer talks, types or presses buttons on the customer page. Audio goes straight from the browser to
   OpenAI. Typed text and button presses go through the Spot server.
2. The voice model decides whether they know what they want. If they do, it adds the item and asks only for
   missing choices, such as size or milk. If they're browsing, it shows drinks, food or both.
3. The model can't change anything itself. It asks the server, which checks each item, choice and price
   against the database and refuses anything that isn't allowed.
4. When the customer is done, the server has Spot ask about loyalty membership and points. Then Spot reads
   the order back. The server refuses to save it if it changed after the read-back, or if the
   customer hasn't responded.
5. The saved order appears on the barista page, where staff mark it done.

The OpenAI key stays on the server. The browser never sees it.

## Loyalty points

When a customer finishes ordering, Spot asks whether they're a loyalty member, and offers a free profile if
not. Members are found by phone number. They earn 10 points for each item, 50 points gets a free drink, and
100 gets a free food item. The free item earns nothing. Spot asks before using any points.

Members can also sign in at the start, by typing or saying their number. They see up to three usuals, with the
size and milk they normally choose, and similar items they haven't tried. Someone with no past orders sees the
best sellers. Spot offers the usual but adds it only after a yes. The rules are in `spot/suggest.py`; no AI
picks the suggestions.

The numbers are at the top of `spot/shop.py`. Anyone who knows a member's phone number can see their first
name and usual items, and use their points, so a real shop should add a check, such as a texted code.

## Analytics

<http://localhost:8000/analytics> adds up saved orders for today, 7 days or 30 days. Sales are what customers
paid, after free rewards. Today is compared with the same weekday last week, up to the same time.

Top customers lists loyalty members by first name and the last two digits of their phone number. Guests can't
be told apart, so they're only counted. The page has no password, so a real shop should add a staff login.

To see it with 60 days of made-up orders, run `uv run python -m spot --demo` and open
<http://localhost:8001/analytics>. Demo orders live in `data/demo` and are made again at each start. Your real
orders aren't touched.

### Consultant

**Get advice** on the analytics page gives three things to try, based on the period you chose, and then answers
questions. It needs at least 50 orders in the period.

Spot works out every number first and lists them on a fact sheet. The AI model, `gpt-6.2-sol`, picks the facts
that matter and says what to do about them. Spot turns down a reply that uses a digit that isn't on the sheet or in
your question. That doesn't prove the advice is right, so treat it as ideas to test. The consultant can't change
anything, and it doesn't know your costs, staffing or the weather. The code is in `spot/consultant.py`.

## Start it

1. Install [uv](https://docs.astral.sh/uv/), then run `uv sync` in this folder.
2. Create a file named `.env` containing `OPENAI_API_KEY=your-key`. The key needs billing turned on.
3. Run `uv run python -m spot`.
4. Open <http://localhost:8000> to order and <http://localhost:8000/barista> to see orders.

Set `PORT` in `.env` to use a different port.

## Try the newer voice

`uv run python -m spot --live` makes voice calls with `gpt-live-1.2` instead of `gpt-realtime-2.1`. It can
listen while it speaks. It only handles the talking: it passes each request to a second model, `gpt-6-luna`,
which picks what to do. The Spot server still runs every step and checks every rule. Typing without a voice call
uses `gpt-realtime-2.1` either way.

## Change the menu

Edit `spot/menu.json`, then restart Spot. Prices are in cents. Set `"sold_out": true` to stop an item being
ordered.

To add a picture, put a `.jpg` or `.svg` in `spot/static/menu` named after the item, such as `cold-brew.jpg`. An
item without one gets a plain drawing. The photos there now are free stock photos, listed in
`spot/static/menu/SOURCES.md`.

The starter menu, including its allergens, is made up.

## Check it

- `uv run python -m unittest` tests the rules and the server. It doesn't use OpenAI.
- `uv run python -m evals.phrases` tries 40 phrases on the real model, which costs a little. It passes at 27 of
  the 30 ordering phrases and 9 of the 10 loyalty phrases, with no order placed or points used without a yes.
  It uses typed text, so it doesn't test `--live`.

## Cost and privacy

Voice costs roughly $0.10 a minute, estimated from OpenAI's token prices in December 2026. With `--live` it's
$0.05 a minute, plus a little for the second model. Spot turns off the microphone when an order is placed and ends the call after saying the order number. It also ends a call
after about 90 seconds of silence.

Customers' audio, and anything typed in the order box, go to OpenAI. A phone number typed in the loyalty form
stays on this computer, but a spoken one goes to OpenAI with the audio. When a member signs in, their first
name, points and usual items also go to OpenAI.

The consultant costs roughly 2 cents or less for each press of **Get advice**, also an estimate. It sends OpenAI
shop totals, your questions and its last three answers, and asks OpenAI not to store them. Customers' names and
phone numbers are left out, unless you type them in a question. Answers aren't saved.

Spot keeps orders and loyalty profiles in `data/spot.db`, and a written record of conversations in
`data/conversations.log`. It never saves audio, and it blanks out numbers that could be part of a phone
number in that record. You can delete either file while Spot is stopped. Deleting `spot.db` erases every order
and every member's points.
