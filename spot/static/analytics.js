"use strict";
const KINDS = { drinks: "Drinks", food: "Food", other: "No longer on the menu" };
let days = 7;
let shown = "";
let data = null;

const plural = (n, one, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
const money = (cents, digits = 2) => (cents / 100).toLocaleString("en-US",
  { style: "currency", currency: "USD", minimumFractionDigits: digits, maximumFractionDigits: digits });
const hour = (h) => `${h % 12 || 12} ${h < 12 ? "am" : "pm"}`;
const date = (iso) => new Date(`${iso}T12:00`);  // midday, so no time zone can shift the day
const day = (iso) => date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric" });
const decimal = (n) => n.toLocaleString("en-US", { maximumFractionDigits: 1 });

function change(now, before) {
  if (!before) return "Nothing earlier to compare with yet";
  const than = days === 1
    ? `last ${date(data.today).toLocaleDateString("en-US", { weekday: "long" })} by this time` : `the ${days} days before`;
  const percent = Math.round((now / before - 1) * 100);
  if (!percent) return `About the same as ${than}`;
  return `${percent > 0 ? "▲ Up" : "▼ Down"} ${Math.abs(percent)}% on ${than}`;
}

function table(id, heads, rows) {
  $(id).replaceChildren(
    el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, ...rows.map(([first, ...rest]) => el("tr", {},
      el("th", { scope: "row" }, first), ...rest.map((cell) => el("td", {}, cell))))));
}

function key(id, kinds) {
  $(id).replaceChildren(...kinds.map((k) => el("span", {}, el("i", { class: k }), KINDS[k])));
}

/** A number with a bar as long as its share of the biggest one. */
function meter(value, biggest, kind) {
  const bar = el("i", { class: kind });
  bar.style.width = `${(value / biggest) * 75}%`;
  return el("span", { class: "meter" }, bar, String(value));
}

// Charts

function svg(tag, props, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(props)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

/** The gap between gridlines: 1, 2 or 5 times a power of ten, giving about four lines. */
function gridStep(biggest, smallest) {
  const power = 10 ** Math.floor(Math.log10(biggest / 4));
  return Math.max(smallest, [1, 2, 5, 10].map((n) => n * power).find((n) => n * 4 >= biggest));
}

/** Draw stacked columns. Each row is {label, tip, parts: [[kind, value]]}. */
function columns(id, name, rows, format, smallest) {
  const box = $(id);
  const focused = box.contains(document.activeElement) ? Number(document.activeElement.dataset.i) : -1;
  const width = Math.max(box.clientWidth, 220), height = 230, left = 52, bottom = 204;
  const total = (row) => row.parts.reduce((sum, [, value]) => sum + value, 0);
  const biggest = Math.max(...rows.map(total), smallest);
  const step = gridStep(biggest, smallest), top = Math.ceil(biggest / step) * step;
  const y = (value) => bottom - (value / top) * (bottom - 14);
  const slot = (width - left) / rows.length, thick = Math.max(2, Math.min(24, slot - 2));
  const every = Math.ceil(54 / slot);  // leave out labels that would touch
  const chart = svg("svg", { width, height, role: "group", "aria-label": `${name}. Use the arrow keys to read each bar.` });
  for (let line = 0; line <= top + step / 2; line += step) {
    chart.append(svg("path", { d: `M${left} ${y(line)}H${width}`, class: line ? "grid" : "axis" }),
      svg("text", { x: left - 8, y: y(line) + 4, "text-anchor": "end", "aria-hidden": "true" }, format(line)));
  }
  const stop = focused >= 0 ? Math.min(focused, rows.length - 1) : rows.length - 1;
  rows.forEach((row, i) => {
    const x = left + i * slot + (slot - thick) / 2;
    const bar = svg("g", { tabindex: i === stop ? 0 : -1, role: "img", "aria-label": row.tip.join(", "), "data-i": i },
      svg("rect", { x: left + i * slot, y: 8, width: slot, height: bottom - 8, class: "hit" }));
    bar.tip = row.tip;
    const parts = row.parts.filter(([, value]) => value > 0);
    let from = 0;
    parts.forEach(([kind, value], n) => {
      const low = y(from) - (n ? 2 : 0), high = Math.min(y(from + value), low - 1);
      const round = n === parts.length - 1 ? Math.min(4, thick / 2, low - high) : 0;
      bar.append(svg("path", { class: kind,
        d: `M${x} ${low}V${high + round}q0-${round} ${round}-${round}h${thick - 2 * round}q${round} 0 ${round} ${round}V${low}z` }));
      from += value;
    });
    chart.append(bar);
    if (i % every === 0) {
      chart.append(svg("text", { x: x + thick / 2, y: height - 6, "text-anchor": "middle", "aria-hidden": "true" }, row.label));
    }
  });
  box.replaceChildren(chart);
  if (focused >= 0) chart.querySelector('[tabindex="0"]').focus();
}

function showTip(bar) {
  const tip = $("tip");
  tip.hidden = !bar;
  if (!bar) return;
  tip.replaceChildren(...bar.tip.map((line, i) => el(i === 1 ? "b" : "span", {}, line)));
  const at = bar.getBoundingClientRect();
  const x = at.left + at.width / 2 - tip.offsetWidth / 2;
  tip.style.left = `${Math.max(4, Math.min(document.documentElement.clientWidth - tip.offsetWidth - 4, x))}px`;
  tip.style.top = `${at.top + scrollY - tip.offsetHeight}px`;
}
const barOf = (event) => event.target.closest?.(".chart g[data-i]");
document.addEventListener("pointerover", (event) => { if (!event.target.closest?.("#tip")) showTip(barOf(event)); });
document.addEventListener("focusin", (event) => showTip(barOf(event)));
document.addEventListener("focusout", () => showTip(null));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") return showTip(null);
  const bar = barOf(event);
  const move = { ArrowRight: 1, ArrowLeft: -1, Home: -Infinity, End: Infinity }[event.key];
  if (!bar || !move) return;
  event.preventDefault();
  const bars = [...bar.parentNode.querySelectorAll("g[data-i]")];
  const next = bars[Math.max(0, Math.min(bars.length - 1, Number(bar.dataset.i) + move))];
  bar.setAttribute("tabindex", -1);
  next.setAttribute("tabindex", 0);
  next.focus();
});

// The page

function drawCharts() {
  const kinds = Object.keys(KINDS).filter((k) => k !== "other" || data.series.some((r) => r.other));
  const label = days === 1 ? hour : day;
  const sum = (row) => row.drinks + row.food + row.other;
  columns("series", `Sales by ${days === 1 ? "hour" : "day"}`, data.series.map((row) => ({
    label: label(row.at),
    tip: [label(row.at), `${money(sum(row))} total`, ...kinds.map((k) => `${KINDS[k]} ${money(row[k])}`)],
    parts: kinds.map((k) => [k, row[k]]),
  })), (cents) => money(cents, 0), 100);
  columns("hours", "Orders by hour", data.hours.map((row) => ({
    label: hour(row.at), tip: [hour(row.at), days === 1 ? plural(row.orders, "order") : `${decimal(row.orders)} orders on an average day`],
    parts: [["drinks", row.orders]],
  })), (n) => n.toLocaleString("en-US", { maximumFractionDigits: 2 }), days === 1 ? 1 : 0.1);
  return { kinds, label, sum };
}

function render() {
  const { before, customers } = data;
  document.querySelectorAll("#periods button").forEach((b) => {
    b.setAttribute("aria-pressed", Number(b.dataset.days) === days);
    b.classList.toggle("go", Number(b.dataset.days) === days);
  });
  $("report").hidden = !data.orders;
  $("empty").hidden = data.orders > 0;
  $("empty").textContent = days === 1 ? "No orders yet today. New ones show up here by themselves." : `No orders in the last ${days} days.`;
  if (!data.orders) return;

  $("sales").textContent = money(data.sales, data.sales < 100000 ? 2 : 0);
  $("sales-change").textContent = change(data.sales, before?.sales);
  $("orders").textContent = data.orders.toLocaleString("en-US");
  $("orders-change").textContent = change(data.orders, before?.orders);
  $("average").textContent = money(data.sales / data.orders);
  $("average-change").textContent = before?.orders ? `${money(before.sales / before.orders)} before` : "";
  $("make").textContent = data.make_minutes === null ? "–" : `${decimal(data.make_minutes)} min`;

  const { kinds, label, sum } = drawCharts();
  $("series-title").textContent = `Sales by ${days === 1 ? "hour" : "day"}`;
  key("series-key", kinds);
  table("series-table", [days === 1 ? "Hour" : "Day", ...kinds.map((k) => KINDS[k]), "Total"],
    data.series.map((row) => [label(row.at), ...kinds.map((k) => money(row[k])), money(sum(row))]));
  $("hours-about").textContent = days === 1 ? "Orders today" : "Orders on an average day";
  table("hours-table", ["Hour", "Orders"], data.hours.map((row) => [hour(row.at), decimal(row.orders)]));

  key("items-key", Object.keys(KINDS).filter((k) => data.items.some((i) => i.section === k)));
  $("items").replaceChildren(...data.items.map((i) => el("li", {},
    el("img", { src: i.picture, alt: `Picture of ${i.name}`, width: 52, height: 42 }), el("span", {}, i.name),
    meter(i.sold, data.items[0].sold, i.section))));

  $("loyalty").textContent = `${Math.round((data.member_orders / data.orders) * 100)}% of orders came from members. `
    + `They used points for ${plural(data.rewards, "free item")}.`;
  $("customers").parentNode.hidden = !customers.length;
  table("customers", ["Member", "Orders", "Spent", "Usual order", "Last order"], customers.map((c) => [
    el("span", {}, c.name, el("span", { class: "hint" }, ` ends ${c.ends}`)),
    meter(c.orders, customers[0].orders, "drinks"), money(c.spent), c.usual,
    c.last === data.today ? "Today" : day(c.last)]));
  const guests = data.orders - data.member_orders;
  $("customers-about").textContent = customers.length
    ? `${plural(data.members, "member")} ordered, and ${data.returning} of them ordered more than once. Guests placed the other ${plural(guests, "order")}.`
    : "No loyalty members ordered in this period.";
}

async function refresh() {
  const asked = days;
  try {
    const response = await fetch(`/api/analytics?days=${asked}`);
    if (!response.ok) throw new Error(response.status);
    const text = await response.text();
    if (asked !== days) return;  // another period was chosen while this one loaded
    if ($("notice").textContent) $("notice").textContent = "";
    if (text === shown) return;
    shown = text;
    data = JSON.parse(text);
    render();
  } catch {
    const problem = "Can't reach Spot. Trying again every few seconds.";
    if ($("notice").textContent !== problem) $("notice").textContent = problem;
  }
}

$("periods").onclick = async (event) => {
  const chosen = Number(event.target.dataset.days);
  if (!chosen) return;
  days = chosen;
  showTip(null);
  await refresh();
  if (data?.days === chosen) {
    $("announce").textContent = `${event.target.textContent}: ${plural(data.orders, "order")}, ${money(data.sales)} in sales.`;
  }
};

let width = 0;
new ResizeObserver(([{ contentRect }]) => {
  if (data?.orders && contentRect.width !== width) drawCharts();
  width = contentRect.width;
}).observe($("report"));

(async function loop() {
  await refresh();
  setTimeout(loop, $("notice").textContent ? 5000 : 30000);
})();
