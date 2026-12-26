"use strict";
const VIEWS = ["start", "menu", "order", "confirm", "placed"];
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
  else if (event.type === "cleared") clearConversation();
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

function menuItem(item) {
  const facts = [];
  if (item.allergens.length) facts.push(`Contains ${item.allergens.join(", ")}`);
  if (item.allergens_depend_on.length) facts.push(`Allergens depend on ${item.allergens_depend_on.join(" and ")} choice`);
  return el("li", {},
    el("span", { class: "name" }, item.name),
    el("span", { class: "price" }, item.price),
    el("span", { class: "detail" }, item.description),
    el("span", { class: "detail" }, facts.join(". ")),
    el("div", { class: "row" }, item.sold_out ? el("strong", {}, "Sold out today") : el("button", {
      type: "button", "aria-label": `Add ${item.name}`, "data-key": `add-${item.name}`, disabled: state.offline,
      onclick: () => { announceTotal = true; send("add", { item: item.name }); },
    }, "Add")));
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

  if (state.view === "menu") {
    const { section, tags, items } = state.menu;
    const title = { drinks: "Drinks", food: "Food", both: "Menu" }[section];
    $("menu-title").textContent = tags.length ? `${title}: ${tags.join(", ")}` : title;
    $("sections").querySelectorAll("button").forEach((b) => {
      const showing = b.dataset.section === section;
      b.setAttribute("aria-pressed", showing);
      b.classList.toggle("go", showing);
    });
    kept = refill($("menu-items"), items.map(menuItem));
    $("menu-count").textContent = `Your order: ${count} ${count === 1 ? "item" : "items"}`;
    $("menu-total").textContent = state.total;
  } else if (state.view === "order") {
    kept = refill($("lines"), lines.map((line) => lineItem(line, true)));
    $("empty").hidden = count > 0;
    $("total").textContent = state.total;
  } else if (state.view === "confirm") {
    $("confirm-lines").replaceChildren(...lines.map((line) => lineItem(line, false)));
    $("confirm-total").textContent = state.total;
    if (document.activeElement !== $("name") && state.name) $("name").value = state.name;
    if (changedView) $("name-error").textContent = "";
    $("place").textContent = `Place order, ${state.total}`;
    $("place").disabled = state.offline || !count;
  } else if (state.view === "placed" && state.placed) {
    $("placed-title").textContent = `Thanks, ${state.placed.name}. You're order`;
    $("placed-number").textContent = state.placed.number;
    $("placed-detail").textContent = `Please pay ${state.placed.total} at the counter.`;
    $("name").value = "";
  }

  const voice = state.mode === "voice";
  $("review").hidden = !count || !["order", "menu"].includes(state.view);
  $("review").disabled = state.offline;
  $("talk").hidden = voice || state.view === "placed";
  $("talk").disabled = state.offline;
  $("talk").classList.toggle("go", state.view === "start");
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
  $("history").replaceChildren();
  $("history").hidden = $("history-toggle").hidden = true;
  $("history-toggle").setAttribute("aria-expanded", "false");
  $("history-toggle").textContent = "Show conversation";
  showSay("");
}

// Voice call

function showVoiceState() {
  const muted = call && !call.mic.enabled;
  const text = call && !call.ready ? "Connecting. One moment…" : muted ? "Microphone muted. Spot can't hear you."
    : state.view === "confirm" ? "Listening. Say yes to place it." : "Listening. Go ahead and talk.";
  if ($("voice-state").textContent !== text) $("voice-state").textContent = text;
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
  const mine = { pc, mic: stream.getAudioTracks()[0], audio: new Audio(), ready: false };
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
$("mute").onclick = () => { call.mic.enabled = !call.mic.enabled; showVoiceState(); };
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
