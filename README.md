# Spot

A voice agent that takes coffee shop orders on a web page. Customers talk or type. Spot shows the menu to
people who are browsing, checks every item and price against its database, reads the order back, and saves
it after a yes. A second page shows baristas what to make.

This is a demo. It only runs on your own computer, and customers pay at the counter.

## How it works

```mermaid
flowchart TD
    accTitle: How Spot takes an order
    accDescr: The customer talks to OpenAI's voice model through the web page. The model asks the Spot server to look up the menu and change the order. The server checks every rule against the database, and saved orders appear on the barista page. The steps are listed below the diagram.

    customer(["Customer talks, types or taps"]) --> page["Customer page<br/>menu, order and confirm screens"]
    page <-->|"live audio"| model["OpenAI voice model<br/>is the customer ordering or browsing?"]
    page <-->|"typed text and buttons,<br/>screen updates"| server["Spot server<br/>holds the order, checks every rule"]
    model <-->|"show menu, add, change, remove,<br/>review, place"| server
    server <-->|"items, prices, sold out,<br/>saved orders"| db[("SQLite database")]
    server -->|"new orders"| barista["Barista page<br/>mark done, undo"]
```

1. The customer talks, types or presses buttons on the customer page. Audio goes straight from the browser to
   OpenAI. Typed text and button presses go through the Spot server.
2. The voice model decides whether they know what they want. If they do, it adds the item and asks only for
   missing choices, such as size or milk. If they're browsing, it shows drinks, food or both.
3. The model can't change anything itself. It asks the server, which checks each item, choice and price
   against the database and refuses anything that isn't allowed.
4. Spot reads the order back. The server refuses to save it if it changed after the read-back, or if the
   customer hasn't responded.
5. The saved order appears on the barista page, where staff mark it done.

The OpenAI key stays on the server. The browser never sees it.

## Start it

1. Install [uv](https://docs.astral.sh/uv/), then run `uv sync` in this folder.
2. Create a file named `.env` containing `OPENAI_API_KEY=your-key`. The key needs billing turned on.
3. Run `uv run python -m spot`.
4. Open <http://localhost:8000> to order and <http://localhost:8000/barista> to see orders.

Set `PORT` in `.env` to use a different port.

## Change the menu

Edit `spot/menu.json`, then restart Spot. Prices are in cents. Set `"sold_out": true` to stop an item being
ordered. The starter menu, including its allergens, is made up.

## Check it

- `uv run python -m unittest` tests the rules and the server. It doesn't use OpenAI.
- `uv run python -m evals.phrases` tries 30 phrases on the real model, which costs a little. It passes at 27
  correct with no order placed without a clear yes.

## Cost and privacy

Voice costs roughly $0.10 a minute, estimated from OpenAI's token prices in December 2026. Spot ends a call
after about 90 seconds of silence.

Customers' audio and typed words go to OpenAI. Spot keeps orders in `data/spot.db` and a written record of
conversations in `data/conversations.log`. It never saves audio. You can delete either file while Spot is
stopped.
