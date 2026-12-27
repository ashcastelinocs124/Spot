"use strict";
const PHONES = ["start-phone", "find-phone", "join-phone"];
const VIEWS = ["start", "welcome", "menu", "order", "member", "points", "confirm", "placed"];
let state = null;
let call = null;          // {pc, mic, audio, ready} while a voice call is open
let starting = false;     // between pressing Start talking and the call opening
let moveFocus = false;    // the customer pressed something that changes the view
let announceTotal = false;
let live = { id: null, text: "" };

const socket = new WebSocket(`ws://${location.host}/ws`);
const send = (type, fields = {}) => {
  if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type, ...fields }));
};
const go = (type, fields) => { moveFocus = true; send(type, fields); };
const heading = () => document.querySelector("section:not([hidden]) h1");

socket.onmessage = (message) => {
  const event = JSON.parse(message.data);
  if (event.type === "state") render(event);
  else if (event.type === "line") showLine(event);
  else if (event.type === "delta") {
    if (live.id !== event.id) live = { id: event.id, text: "" };
    live.text += event.text;
    showSay(live.text);
  } else if (event.type === "answer") answer(event.sdp);
  else if (event.type === "hangup") endCall();
  else if (event.type === "answer_needed" && !call) $("text").focus();
  else if (event.type === "find_error") {
    const field = state.view === "start" ? "start-phone" : "find-phone";
    fieldOk(field, false, event.text);
    $(field).focus();
  } else if (event.type === "cleared") clearConversation();
};
socket.onclose = () => {
  endCall();
  setNotice("This page lost its connection to Spot. Reload the page to start again.");
  document.querySelectorAll("button, input").forEach((control) => { control.disabled = true; });
};

function setNotice(text) {
  if ($("notice").textContent !== text) $("notice").textContent = text;
}

// Drawing

function lineItem(line, editable) {
  const contains = line.allergens.length ? `Contains ${line.allergens.join(", ")}` : "";
  const full = [line.name, ...Object.values(line.options)].join(", ");
  const button = (label, name, act, key, disabled = false) => el("button", {
    type: "button", "aria-label": `${name} ${full}`, "data-key": `${key}-${line.id}`,
    disabled: disabled || state.offline, onclick: () => { announceTotal = true; act(); },
  }, label);
  const quantity = (q) => () => send("quantity", { line: line.id, quantity: q });
  return el("li", {},
    el("span", { class: "name" }, editable ? line.name : `${line.quantity} × ${line.name}`),
    el("span", { class: "price" }, line.price),
    el("span", { class: "detail" }, sentence(Object.values(line.options))),
    el("span", { class: "detail" }, contains),
    editable ? el("div", { class: "row" },
      button("−", "One fewer", quantity(line.quantity - 1), "less", line.quantity <= 1),
      el("span", {}, `Quantity ${line.quantity}`),
      button("+", "One more", quantity(line.quantity + 1), "more", line.quantity >= 20),
      button("Remove", "Remove", () => send("remove", { line: line.id }), "remove")) : "");
}

function rewardItem({ label, cost, price }) {
  return el("li", {},
    el("span", { class: "name" }, label),
    el("span", { class: "price" }, `−${price}`),
    el("span", { class: "detail" }, `Uses ${cost} of your ${state.member.points} points`));
}

function showJoin(open) {
  $("join").hidden = !open;
  $("find").hidden = $("join-open").hidden = open;
}

function menuCard(item, small) {
  const facts = [];
  const choices = Object.values(item.options || {});
  const about = item.times ? sentence(choices) : item.like ? `Similar to the ${item.like}` : item.description;
  if (item.allergens.length) facts.push(`Contains ${item.allergens.join(", ")}`);
  if (item.allergens_depend_on.length) facts.push(`Allergens depend on ${item.allergens_depend_on.join(" and ")} choice`);
  if (item.times) facts.push(item.times === 1 ? "Ordered once" : `Ordered ${item.times} times`);
  return el("li", { class: item.sold_out ? "out" : "" },
    el("img", { src: item.picture, alt: `Picture of ${item.name}`, width: 600, height: 400 }),
    el("div", {},
      el("span", { class: "name" }, item.name),
      el("span", { class: "price" }, item.price),
      small ? "" : el("span", { class: "detail" }, about),
      el("span", { class: "detail" }, facts.join(". "))),
    item.sold_out ? el("strong", {}, "Sold out today") : el("button", {
      type: "button", "aria-label": `Add ${[item.name, ...choices].join(", ")}`, "data-key": `add-${item.name}`, disabled: state.offline,
      onclick: () => { announceTotal = true; send(item.times ? "usual" : "add", { item: item.name }); },
    }, "Add"));
}

/** Picture cards, with the items Spot is talking about first and bigger. */
function menuCards({ items, named }) {
  const cards = (list, style) => el("ul", { class: `cards ${style}` }, ...list.map((i) => menuCard(i, style === "small")));
  if (!named.length) return [cards(items, "")];
  const rest = items.filter((i) => !named.includes(i.name));
  return [
    el("h2", {}, "Spot mentioned"), cards(named.map((name) => items.find((i) => i.name === name)), "big"),
    ...(rest.length ? [el("h2", {}, "Everything else"), cards(rest, "small")] : []),
  ];
}

/** Suggestions for a member who has signed in. */
function suggestedCards({ usuals, similar, popular }) {
  const group = (title, list) => !list.length ? []
    : [el("h2", {}, title), el("ul", { class: "cards" }, ...list.map((i) => menuCard(i, false)))];
  return [
    ...group(usuals.some((i) => i.times > 1) ? "Your usuals" : "You had before", usuals),
    ...group("You might also like", similar), ...group("Popular here", popular),
  ];
}

function render(next) {
  const old = state;
  const focused = document.activeElement;
  state = next;
  const changedView = !old || old.view !== state.view;
  const lines = state.lines;
  const count = lines.reduce((sum, line) => sum + line.quantity, 0);
  let kept = true;

  setNotice(state.notice);
  for (const view of VIEWS) $(`view-${view}`).hidden = view !== state.view;
  $("menu-toggle").textContent = state.view === "menu" ? "Close menu" : "View menu";
  $("retry").hidden = !state.offline;

  if (state.view === "start") {
    $("start-phone").disabled = $("sign-in-go").disabled = state.offline;
  } else if (state.view === "welcome") {
    $("welcome-title").textContent = `Welcome back, ${state.member.name}!`;
    $("welcome-points").textContent = `You have ${state.member.points} points.`;
    kept = refill($("suggested"), suggestedCards(state.suggested));
    $("welcome-count").textContent = `Your order: ${count} ${count === 1 ? "item" : "items"}`;
    $("welcome-total").textContent = state.total;
    $("start-phone").value = "";
  } else if (state.view === "menu") {
    const { section, tags } = state.menu;
    const title = { drinks: "Drinks", food: "Food", both: "Menu" }[section];
    $("menu-title").textContent = tags.length ? `${title}: ${tags.join(", ")}` : title;
    $("sections").querySelectorAll("button").forEach((b) => {
      const showing = b.dataset.section === section;
      b.setAttribute("aria-pressed", showing);
      b.classList.toggle("go", showing);
    });
    kept = refill($("menu-items"), menuCards(state.menu));
    $("menu-count").textContent = `Your order: ${count} ${count === 1 ? "item" : "items"}`;
    $("menu-total").textContent = state.total;
  } else if (state.view === "order") {
    kept = refill($("lines"), lines.map((line) => lineItem(line, true)));
    $("empty").hidden = count > 0;
    $("total").textContent = state.total;
  } else if (state.view === "member") {
    if (changedView) {
      showJoin(false);
      for (const id of ["find-phone", "join-name", "join-phone"]) fieldOk(id, true);
    }
    $("view-member").querySelectorAll("button, input").forEach((control) => { control.disabled = state.offline; });
  } else if (state.view === "points") {
    $("points-balance").textContent = `${state.member.name}, you have ${state.member.points} points.`;
    $("points-lines").replaceChildren(...lines.map((line) => lineItem(line, false)));
    $("points-total").textContent = state.total;
    const choose = (choice, label, style) => el("button", {
      type: "button", class: style, "data-key": choice, disabled: state.offline, onclick: () => go("reward", { choice }),
    }, label);
    kept = refill($("offers"), [
      ...state.offers.map((o) => choose(o.reward, `Use ${o.cost} points for a free ${o.item}`, "go")),
      choose("none", "No, keep my points", ""),
    ]);
  } else if (state.view === "confirm") {
    $("confirm-lines").replaceChildren(
      ...lines.map((line) => lineItem(line, false)), ...(state.reward ? [rewardItem(state.reward)] : []));
    $("confirm-total").textContent = state.total;
    $("confirm-member").hidden = !state.member;
    $("confirm-who").textContent = state.member ? `Loyalty member: ${state.member.name}, ${state.member.points} points.` : "";
    if (document.activeElement !== $("name") && (state.name || changedView)) $("name").value = state.name;
    if (changedView) $("name-error").textContent = "";
    $("place").textContent = `Place order, ${state.total}`;
    $("place").disabled = state.offline || !count;
  } else if (state.view === "placed" && state.placed) {
    $("placed-title").textContent = `Thanks, ${state.placed.name}. You're order`;
    $("placed-number").textContent = state.placed.number;
    $("placed-detail").textContent = state.placed.total === "$0.00" ? "Nothing to pay."
      : `Please pay ${state.placed.total} at the counter.`;
    const points = state.placed.points;
    $("placed-points").textContent = !points ? "" : `You ${points.used ? `used ${points.used} points and ` : ""}`
      + `earned ${points.earned}. You now have ${points.balance} points.`;
    for (const id of [...PHONES, "join-name"]) $(id).value = "";
    $("name").value = "";
  }

  const voice = state.mode === "voice";
  $("review").hidden = !count || !["order", "menu", "welcome"].includes(state.view);
  $("review").disabled = state.offline;
  $("talk").hidden = voice || state.view === "placed";
  $("talk").disabled = state.offline;
  $("talk").classList.toggle("go", ["start", "welcome"].includes(state.view) && !count);
  $("talk").textContent = starting ? "Connecting…" : "Start talking";
  $("type").hidden = state.view === "placed";
  $("text").disabled = $("send").disabled = state.offline;
  $("voice-bar").hidden = !voice;
  if (voice) showVoiceState();
  if (state.view === "placed" && !voice) $("said").hidden = true;

  if (announceTotal && old && old.version !== state.version) {
    announceTotal = false;
    $("announce").textContent = `${count} ${count === 1 ? "item" : "items"}, total ${state.total}`;
  }
  const now = document.activeElement;
  const lostFocus = old && focused !== document.body
    && (now === document.body || now.disabled || !now.getClientRects().length);
  if ((changedView && moveFocus) || !kept || lostFocus) heading().focus();
  // After a button moves things on, Spot's last typed line no longer fits the screen.
  if (changedView && moveFocus && !voice) showSay("");
  if (changedView) moveFocus = false;
}

// Conversation

function showSay(text) {
  $("said").hidden = !text;
  $("say").textContent = text;
}

function showLine({ id, role, text }) {
  let row = document.querySelector(`#history [data-id="${CSS.escape(id)}"]`);
  if (!row) {
    row = el("li", { "data-id": id }, el("b", {}, role === "Customer" ? "You" : "Spot"), el("span"));
    $("history").append(row);
  }
  row.hidden = !text;
  row.lastChild.textContent = text;
  if (text) $("history-toggle").hidden = false;
  if (role === "Spot") {
    showSay(text);
    // During a call the words are already spoken aloud, so don't make a screen reader repeat them.
    if (state.mode !== "voice") $("announce").textContent = `Spot says: ${text}`;
  }
}

function clearConversation() {
  for (const id of [...PHONES, "join-name", "name"]) $(id).value = "";
  $("history").replaceChildren();
  $("history").hidden = $("history-toggle").hidden = true;
  $("history-toggle").setAttribute("aria-expanded", "false");
  $("history-toggle").textContent = "Show conversation";
  showSay("");
}

// Voice call

function showVoiceState() {
  // Once the order is placed, stop listening while Spot says goodbye.
  if (call) call.mic.enabled = !call.muted && !state.ending;
  const muted = call && call.muted;
  const text = state.ending ? "Order placed. The microphone is off and the call is ending." : call && !call.ready ? "Connecting. One moment…" : muted ? "Microphone muted. Spot can't hear you."
    : state.view === "confirm" ? "Listening. Say yes to place it." : "Listening. Go ahead and talk.";
  if ($("voice-state").textContent !== text) $("voice-state").textContent = text;
  $("mute").hidden = state.ending;
  $("mute").textContent = muted ? "Unmute microphone" : "Mute microphone";
}

async function startCall() {
  if (starting || state.mode === "connecting") return;
  starting = true;
  render(state);
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    starting = false;
    render(state);
    setNotice("Spot can't use your microphone. Allow it in your browser's site settings, or type your order below.");
    $("text").focus();
    return;
  }
  const pc = new RTCPeerConnection();
  const mine = { pc, mic: stream.getAudioTracks()[0], audio: new Audio(), ready: false, muted: false };
  call = mine;
  mine.audio.autoplay = true;
  pc.ontrack = (event) => { mine.audio.srcObject = event.streams[0]; };
  pc.onconnectionstatechange = () => {
    if (call !== mine) return;
    if (pc.connectionState === "connected" && !mine.ready) {
      mine.ready = true;
      showVoiceState();
      send("voice_ready");
    }
    if (pc.connectionState === "failed") {
      endCall();
      send("call_failed");
    }
  };
  pc.addTrack(mine.mic, stream);
  pc.createDataChannel("oai-events");
  await pc.setLocalDescription(await pc.createOffer());
  send("offer", { sdp: pc.localDescription.sdp });
}

async function answer(sdp) {
  starting = false;
  if (!call) return send("stop");
  try {
    await call.pc.setRemoteDescription({ type: "answer", sdp });
  } catch {
    endCall();
    send("call_failed");
    return;
  }
  render(state);
  $("mute").focus();
}

function endCall() {
  starting = false;
  if (!call) return;
  const { pc, mic, audio } = call;
  call = null;
  mic.stop();
  pc.close();
  audio.srcObject = null;
  if ($("voice-bar").contains(document.activeElement)) heading().focus();
}

// Controls

$("talk").onclick = startCall;
$("stop").onclick = () => { endCall(); send("stop"); };
$("mute").onclick = () => { call.muted = !call.muted; showVoiceState(); };
$("retry").onclick = () => go("retry");
$("menu-toggle").onclick = () => {
  if (state.view === "menu") go("order");
  else go("menu", { section: "both" });
};
$("sections").onclick = (event) => {
  const section = event.target.dataset.section;
  if (section) send("menu", { section });
};
$("review").onclick = () => go("review");
$("change").onclick = () => go("order");
$("new-order").onclick = () => go("new_order");
$("history-toggle").onclick = () => {
  const open = $("history").hidden;
  $("history").hidden = !open;
  $("history-toggle").setAttribute("aria-expanded", open);
  $("history-toggle").textContent = open ? "Hide conversation" : "Show conversation";
};
$("join-open").onclick = () => { showJoin(true); $("join-name").focus(); };
$("join-cancel").onclick = () => { showJoin(false); $("find-phone").focus(); };
document.querySelectorAll(".not-me").forEach((b) => { b.onclick = () => go("not_me"); });
$("skip").onclick = () => go("skip");

/** Show or clear a field's error. True if the field is fine. */
function fieldOk(id, good, message) {
  $(id).setAttribute("aria-invalid", !good);
  $(id === "find-phone" ? "find-error" : `${id}-error`).textContent = good ? "" : message;
  return good;
}
const phoneOk = (id) => fieldOk(id, /^1?[2-9]\d{9}$/.test($(id).value.replace(/\D/g, "")),
  "Enter a 10-digit phone number, like 217 555 0142.");
$("find").onsubmit = (event) => {
  event.preventDefault();
  if (phoneOk("find-phone")) go("find", { phone: $("find-phone").value });
  else $("find-phone").focus();
};
$("sign-in").onsubmit = (event) => {
  event.preventDefault();
  if (phoneOk("start-phone")) go("find", { phone: $("start-phone").value });
  else $("start-phone").focus();
};
$("join").onsubmit = (event) => {
  event.preventDefault();
  const name = $("join-name").value.trim();
  const named = fieldOk("join-name", Boolean(name), "Enter your first name.");
  const numbered = phoneOk("join-phone");
  if (named && numbered) go("join", { name, phone: $("join-phone").value });
  else $(named ? "join-phone" : "join-name").focus();
};
$("name").onchange = () => { if ($("name").value.trim()) send("name", { name: $("name").value }); };
$("confirm").onsubmit = (event) => {
  event.preventDefault();
  const name = $("name").value.trim();
  $("name").setAttribute("aria-invalid", !name);
  $("name-error").textContent = name ? "" : "Enter a first name so we can call you when it's ready.";
  if (name) go("place", { version: state.version, name });
  else $("name").focus();
};
$("type").onsubmit = (event) => {
  event.preventDefault();
  const text = $("text").value.trim();
  if (text) send("text", { text });
  $("text").value = "";
};
