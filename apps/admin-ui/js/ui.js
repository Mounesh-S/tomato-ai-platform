// Small DOM helpers: every value from the server goes in as text, never as markup.
export function h(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "class") node.className = value;
    else if (name === "text") node.textContent = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "dataset") Object.assign(node.dataset, value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat().filter(child => child !== null && child !== undefined && child !== false));
  return node;
}

const SVG_NS = "http://www.w3.org/2000/svg";
export function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) if (value !== undefined) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

const ICONS = {
  dashboard: "M3 13h8V3H3zm10 8h8V11h-8zM3 21h8v-6H3zm10-18v6h8V3z",
  teams: "M16 11a4 4 0 1 0-8 0M4 21c.8-3.5 4-6 8-6s7.2 2.5 8 6",
  routes: "M4 6h10M4 18h6M18 6a2 2 0 1 0 0-.1M14 18a2 2 0 1 0 0-.1M6 6v12",
  prompts: "M5 4h14v12H9l-4 4z",
  traces: "M3 12h4l3-8 4 16 3-8h4",
  refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
  plus: "M12 5v14M5 12h14",
  close: "M6 6l12 12M18 6L6 18",
  copy: "M9 9h11v11H9zM5 15V5a1 1 0 0 1 1-1h9",
  check: "M5 12.5l4.5 4.5L19 7.5",
  logout: "M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10",
  cross: "M7 7l10 10M17 7L7 17",
  skip: "M6 12h12",
};
export function icon(name, size = 18) {
  return svg("svg", { width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" },
    svg("path", { d: ICONS[name] }));
}

export const fmt = {
  count: value => Number(value ?? 0).toLocaleString("en-IN"),
  compact: value => Intl.NumberFormat("en-IN", { notation: "compact", maximumFractionDigits: 1 }).format(value ?? 0),
  inr: value => {
    const amount = Number(value ?? 0);
    return "₹" + amount.toLocaleString("en-IN", { minimumFractionDigits: amount && amount < 1 ? 4 : 2, maximumFractionDigits: amount && amount < 1 ? 4 : 2 });
  },
  ms: value => (value === null || value === undefined ? "—" : value >= 1000 ? `${(value / 1000).toFixed(value >= 10_000 ? 0 : 1)} s` : `${Math.round(value)} ms`),
  pct: value => (value === null || value === undefined ? "—" : `${(value * 100).toFixed(value > 0 && value < 0.01 ? 2 : 1)}%`),
  time: value => new Date(value).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }),
  ago: value => {
    const seconds = Math.max(0, (Date.now() - new Date(value)) / 1000);
    if (seconds < 60) return `${Math.round(seconds)} s ago`;
    if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
    if (seconds < 86_400) return `${Math.round(seconds / 3600)} h ago`;
    return `${Math.round(seconds / 86_400)} d ago`;
  },
};

export const chip = (text, tone = "") => h("span", { class: `chip ${tone}`, text });

export const STATUS_TONE = { ok: "ok", error: "no", cancelled: "warn" };
export const BREAKER_TONE = { closed: "ok", half_open: "warn", open: "no" };

export function bar(fraction, tone = "") {
  const fill = h("span");
  fill.style.setProperty("width", `${Math.max(0, Math.min(1, fraction || 0)) * 100}%`);
  return h("div", { class: `bar ${tone}` }, fill);
}

export function empty(title, text = "") {
  return h("div", { class: "empty" }, h("strong", { text: title }), text ? h("span", { text }) : null);
}

export const skeleton = (count = 1) => Array.from({ length: count }, () => h("div", { class: "skeleton" }));

export function toast(message, tone = "") {
  // Inside an open dialog the note must live in the dialog too, or the backdrop covers it.
  const host = document.querySelector("dialog[open]") ?? document.body;
  let box = host.querySelector(":scope > .toasts");
  if (!box) host.append((box = h("div", { class: "toasts", role: "status", "aria-live": "polite" })));
  const note = h("div", { class: `toast ${tone}`, text: message });
  box.append(note);
  setTimeout(() => note.remove(), 3500);
}

export function copyButton(text, label = "Copy") {
  const button = h("button", { class: "btn small", type: "button" }, icon("copy", 14), label);
  button.addEventListener("click", async () => {
    await navigator.clipboard?.writeText(text);
    button.replaceChildren(icon("check", 14), "Copied");
    setTimeout(() => button.replaceChildren(icon("copy", 14), label), 1500);
  });
  return button;
}

// One dialog helper for both side drawers and centred modals; closing removes it.
export function openDialog(title, body, { kind = "drawer", onClose } = {}) {
  const dialog = h("dialog", { class: kind, "aria-label": title });
  const close = () => dialog.close();
  dialog.append(
    h("div", { class: "dialog-head" }, h("h2", { text: title }), h("button", { class: "btn icon-btn", type: "button", "aria-label": "Close", onclick: close }, icon("close", 16))),
    body.classList?.contains("dialog-body") ? body : h("div", { class: "dialog-body" }, body),
  );
  dialog.addEventListener("click", event => { if (event.target === dialog) close() });
  dialog.addEventListener("close", () => { dialog.remove(); onClose?.() });
  document.body.append(dialog);
  dialog.showModal();
  return { dialog, close };
}

// Resolves true only when the action button is pressed; Cancel, Esc and the backdrop all count as no.
export function confirmAction(title, message, actionLabel) {
  return new Promise(resolve => {
    let confirmed = false;
    const cancel = h("button", { class: "btn", type: "button", text: "Cancel" });
    const proceed = h("button", { class: "btn danger", type: "button", text: actionLabel });
    const { close } = openDialog(title, h("div", { class: "dialog-body" }, h("p", { text: message }), h("div", { class: "row end" }, cancel, proceed)),
      { kind: "modal", onClose: () => resolve(confirmed) });
    cancel.addEventListener("click", close);
    proceed.addEventListener("click", () => { confirmed = true; close() });
  });
}

export function segmented(options, selected, onChange) {
  const group = h("div", { class: "seg", role: "group" });
  for (const [value, label] of options) {
    group.append(h("button", { type: "button", "aria-pressed": String(value === selected), onclick: () => {
      for (const button of group.children) button.setAttribute("aria-pressed", "false");
      group.querySelector(`[data-value="${value}"]`).setAttribute("aria-pressed", "true");
      onChange(value);
    }, dataset: { value }, text: label }));
  }
  return group;
}

export function table(columns, rows, { onRow } = {}) {
  const head = h("tr", {}, columns.map(column => h("th", { class: column.align === "right" ? "r" : "", text: column.label })));
  const body = h("tbody", {}, rows.map(row => h("tr", { class: onRow ? "clickable" : "", onclick: onRow ? () => onRow(row) : undefined },
    columns.map(column => {
      const value = column.render(row);
      return h("td", { class: column.align === "right" ? "r num" : "" }, value instanceof Node ? value : String(value ?? "—"));
    }))));
  return h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, head), body));
}

export function field(label, control, hint = "") {
  const id = control.id || `field-${Math.random().toString(36).slice(2, 9)}`;
  control.id = id;
  return h("div", { class: "field" }, h("label", { for: id, text: label }), control, hint ? h("span", { class: "hint", text: hint }) : null);
}

export async function busy(button, work) {
  button.disabled = true;
  try { return await work() } finally { button.disabled = false }
}
