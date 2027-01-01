"use strict";
// The Consultant panel. The 30-second refresh never touches it. Uses `days` from analytics.js.
const ABOUT = $("advice-about").textContent;
const PERIOD = { 1: "today's orders so far", 7: "the last 7 days", 30: "the last 30 days" };
let asking = null;  // the AbortController of the request in progress
let past = [];  // [question, answer], sent along so follow-ups make sense

const tell = (text) => { $("consultant-status").textContent = text; };
function note(id, text) {
  $(id).textContent = text;
  $(id).hidden = !text;
}

/** Only one request at a time. The buttons keep keyboard focus, so they are never `disabled`. */
function setAsking(controller) {
  asking = controller;
  document.querySelectorAll(".consultant button").forEach((b) => {
    if (controller) b.setAttribute("aria-disabled", "true");
    else b.removeAttribute("aria-disabled");
  });
}

/** The reply, or null if the period changed while waiting. Throws if there is no good reply. */
async function consult(question) {
  const mine = new AbortController();
  setAsking(mine);
  const slow = setTimeout(() => tell("Still working on it."), 10000);
  try {
    const response = await fetch("/api/consultant", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ days, question, history: question ? past : [] }),
      signal: AbortSignal.any([mine.signal, AbortSignal.timeout(90000)]),
    });
    if (!response.ok) throw new Error(response.status);
    const reply = await response.json();
    return asking === mine ? reply : null;
  } catch (error) {
    if (asking !== mine) return null;
    throw error;
  } finally {
    clearTimeout(slow);
    if (asking === mine) setAsking(null);
  }
}

const numbers = (facts) => !facts.length ? [] : [
  el("b", {}, "The numbers behind it"), el("ul", {}, ...facts.map((fact) => el("li", {}, fact)))];
const tooFew = ({ orders, needed }) =>
  `There ${orders === 1 ? "is" : "are"} ${plural(orders, "order")} in this period. The consultant needs at least ${needed} to spot a pattern.`;

$("get-advice").onclick = async () => {
  if (asking) return;
  $("advice-problem").textContent = "";
  note("advice-note", "Reading your orders. This can take up to 20 seconds.");
  tell("Getting advice. This can take up to 20 seconds.");
  const period = days;
  try {
    const reply = await consult();
    if (!reply) return;
    if (!reply.suggestions) {
      note("advice-note", tooFew(reply));
      return tell(tooFew(reply));
    }
    $("advice").replaceChildren(...reply.suggestions.map((s) => el("li", {},
      el("h3", {}, s.title), el("p", {}, s.advice), ...numbers(s.facts))));
    if ($("ideas").contains(document.activeElement)) $("get-advice").focus();
    $("ideas").replaceChildren(...reply.questions.map((q) => el("button", { type: "button" }, q)));
    $("advice").hidden = $("ask-box").hidden = false;
    note("advice-note", "");
    const at = new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
    $("advice-about").textContent = `Based on ${PERIOD[period]}, as of ${at}. It sees orders, not costs, staffing or weather.`;
    $("get-advice").textContent = "Get new advice";
    tell("3 suggestions ready, below the Get new advice button.");
  } catch {
    note("advice-note", "");
    tell("");
    $("advice-problem").textContent = `Couldn't get advice. Press ${$("get-advice").textContent} to try again.`;
  }
};

$("ideas").onclick = (event) => {
  if (asking || event.target.tagName !== "BUTTON") return;
  $("question").value = event.target.textContent;
  $("ask").requestSubmit();
};

$("ask").onsubmit = async (event) => {
  event.preventDefault();
  if (asking) return tell("Still working on the last answer.");
  $("ask-problem").textContent = "";
  const question = $("question").value.trim();
  const good = fieldOk("question", question && question.length <= 300, question
    ? `Your question is ${question.length} characters. Shorten it to 300 or fewer.`
    : "Type a question, like: What sells best after 2 pm?");
  if (!good) return $("question").focus();
  $("ask-wait").hidden = false;
  tell("Getting an answer.");
  try {
    const reply = await consult(question);
    if (!reply) return;
    const answer = reply.answer ?? tooFew(reply);
    const entry = el("li", {}, el("h3", {}, question), el("p", {}, answer), ...numbers(reply.facts ?? []));
    $("answers").append(entry);
    past = [...past, [question, answer]].slice(-3);
    if ($("question").value.trim() === question) $("question").value = "";
    $("ask-wait").hidden = true;
    if ($("ask-box").contains(document.activeElement)) entry.scrollIntoView({ block: "nearest" });
    tell("Answer ready, last in the list below the question box.");
  } catch {
    $("ask-wait").hidden = true;
    tell("");
    $("ask-problem").textContent = "Couldn't get an answer. Your question is still in the box. Press Ask to try again.";
  }
};

// Runs before analytics.js changes the period, while `days` is still the old one.
$("periods").addEventListener("click", (event) => {
  const chosen = Number(event.target.dataset.days);
  if (!chosen || chosen === days) return;
  const had = !$("advice").hidden;
  const waiting = asking;
  setAsking(null);
  waiting?.abort();
  $("advice").hidden = $("ask-box").hidden = $("ask-wait").hidden = true;
  note("advice-note", "");
  past = [];
  $("answers").replaceChildren();
  $("advice-problem").textContent = $("ask-problem").textContent = "";
  $("get-advice").textContent = "Get advice";
  $("advice-about").textContent = ABOUT;
  tell(had ? "Earlier advice cleared." : "");
}, true);
