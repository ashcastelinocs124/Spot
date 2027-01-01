"use strict";
const $ = (id) => document.getElementById(id);

/** Build an element. Text is always set as text, never as HTML. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "onclick") node.onclick = value;
    else if (name === "disabled") node.disabled = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((c) => c !== null && c !== ""));
  return node;
}

/** Replace a list's contents without losing keyboard focus on a button that is still there. */
function refill(list, children) {
  const key = list.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  list.replaceChildren(...children);
  if (!key) return true;
  const again = [...list.querySelectorAll("[data-key]")].find((b) => b.dataset.key === key && !b.disabled);
  if (again) again.focus();
  return Boolean(again);
}

const sentence = (words) => {
  const text = words.join(", ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

/** Show or clear a field's error. True if the field is fine. */
function fieldOk(id, good, message) {
  $(id).setAttribute("aria-invalid", !good);
  $(id === "find-phone" ? "find-error" : `${id}-error`).textContent = good ? "" : message;
  return good;
}
