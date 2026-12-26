"use strict";
let shown = "";
let lastDone = null;

function card(order) {
  const waited = order.waiting_minutes === 0 ? "Just now"
    : `Waiting ${order.waiting_minutes} ${order.waiting_minutes === 1 ? "minute" : "minutes"}`;
  return el("li", { class: "panel" },
    el("h2", {}, el("b", {}, String(order.number)), ` ${order.name}`),
    el("p", { class: "hint" }, waited),
    el("ul", { class: "items" }, ...order.lines.map((line) => el("li", {},
      el("span", { class: "name" }, `${line.quantity} × ${line.name}`),
      el("span", { class: "detail" }, sentence(Object.values(line.options)))))),
    el("button", { type: "button", class: "go", "data-key": `done-${order.number}`,
      onclick: () => setDone(order.number, true) }, `Mark order ${order.number} done`));
}

async function refresh() {
  try {
    const response = await fetch("/api/orders");
    if (!response.ok) throw new Error(response.status);
    const text = await response.text();
    if ($("notice").textContent) $("notice").textContent = "";
    if (text === shown) return;
    shown = text;
    const orders = JSON.parse(text);
    const count = `${orders.length} waiting`;
    if ($("count").textContent !== count) $("count").textContent = count;
    $("empty").hidden = orders.length > 0;
    if (!refill($("queue"), orders.map(card))) $("title").focus();
  } catch {
    const problem = "Can't reach Spot. Trying again every few seconds.";
    if ($("notice").textContent !== problem) $("notice").textContent = problem;
  }
}

async function setDone(number, done) {
  try {
    const response = await fetch(`/api/orders/${number}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ done }),
    });
    if (!response.ok) throw new Error(response.status);
  } catch {
    $("done-text").textContent = `Order ${number} was not updated. Please try again.`;
    return;
  }
  lastDone = done ? number : null;
  $("done-text").textContent = done ? `Order ${number} is done.` : `Order ${number} is back on the list.`;
  $("undo").hidden = !done;
  $("undo").textContent = `Undo order ${number}`;
  (done ? $("undo") : $("title")).focus();
  await refresh();
}

$("undo").onclick = () => setDone(lastDone, false);
// ponytail: asks every 2 seconds; push updates if there are ever many barista screens
(async function loop() {
  await refresh();
  setTimeout(loop, 2000);
})();
