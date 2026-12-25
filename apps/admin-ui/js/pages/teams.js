import { api, query } from "../api.js";
import { bar, busy, chip, confirmAction, copyButton, empty, field, fmt, h, icon, openDialog, table, toast } from "../ui.js";

const HIDE_EVAL_TEAMS_KEY = "tomato-admin-hide-eval-teams";
// POST /api/eval/team names every team it makes eval-<random>.
const isEvalTeam = team => team.name.startsWith("eval-");

function budgetCell(team) {
  if (team.budget_inr === null) return h("span", { class: "muted", text: `${fmt.inr(team.month_spend_inr)} · no limit` });
  const used = team.budget_inr ? team.month_spend_inr / team.budget_inr : 1;
  return h("div", { class: "bars" }, h("div", { class: "item" },
    h("span", { class: "num", text: `${fmt.inr(team.month_spend_inr)} of ${fmt.inr(team.budget_inr)}` }),
    h("span", { class: "muted num", text: fmt.pct(used) }),
    bar(used, used >= 1 ? "no" : used >= 0.8 ? "warn" : "ok")));
}

function shownOnce(apiKey) {
  return h("div", { class: "field" },
    h("span", { class: "label", text: "New API key — shown only now" }),
    h("div", { class: "secret" }, h("code", { text: apiKey }), copyButton(apiKey)),
    h("span", { class: "hint", text: "Only a hash is stored. Copy it now; it can't be shown again." }));
}

function limitsForm(team, onSaved) {
  const budget = h("input", { type: "number", min: 0, step: "0.01", placeholder: "No limit", value: team.budget_inr ?? "" });
  const tokens = h("input", { type: "number", min: 0, step: 1, placeholder: "No limit", value: team.token_budget ?? "" });
  const topics = h("input", { type: "text", placeholder: "e.g. crypto, betting", value: team.blocked_topics.join(", ") });
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const save = h("button", { class: "btn primary", type: "submit", text: "Save limits" });
  const form = h("form", { class: "card" },
    h("div", { class: "card-head" }, h("h2", { text: "Limits" })),
    h("div", { class: "form-grid" },
      field("Monthly budget (₹)", budget, "Requests are refused with 429 once spent."),
      field("Monthly token budget", tokens, "Prompt + completion tokens.")),
    field("Blocked topics", topics, "Comma separated. Matching user messages get a 400."),
    errorLine, h("div", { class: "row end" }, save));
  form.addEventListener("submit", event => {
    event.preventDefault();
    busy(save, async () => {
      errorLine.textContent = "";
      const body = {
        budget_inr: budget.value === "" ? null : Number(budget.value),
        token_budget: tokens.value === "" ? null : Number(tokens.value),
        blocked_topics: topics.value.split(",").map(topic => topic.trim()).filter(Boolean),
      };
      try {
        await api(`/api/admin/teams/${team.id}/limits`, { method: "PUT", body });
        toast("Limits saved. Gateways apply them within seconds.");
        onSaved();
      } catch (error) { errorLine.textContent = error.message }
    });
  });
  return form;
}

async function keysCard(team) {
  const card = h("section", { class: "card" });
  const rpm = h("input", { type: "number", min: 1, step: 1, placeholder: "Default", class: "num" });
  const newKeySlot = h("div");
  const listSlot = h("div");
  const create = h("button", { class: "btn", type: "button" }, icon("plus", 14), "New key");
  const load = async () => {
    const keys = await api(`/api/admin/teams/${team.id}/keys`);
    listSlot.replaceChildren(keys.length ? table([
      { label: "Key", render: key => h("span", { class: "mono", text: `${key.prefix}…` }) },
      { label: "RPM", align: "right", render: key => key.rpm ?? "default" },
      { label: "Created", render: key => fmt.ago(key.created_at) },
      { label: "", align: "right", render: key => key.revoked_at
        ? chip("revoked", "no")
        : h("button", { class: "btn small danger", type: "button", text: "Revoke", onclick: async event => {
            const button = event.currentTarget;
            if (!await confirmAction("Revoke key?", `Apps using ${key.prefix}… stop working within a minute. This cannot be undone.`, "Revoke key")) return;
            busy(button, async () => {
              await api(`/api/admin/teams/${team.id}/keys/${key.key_id}`, { method: "DELETE" });
              toast("Key revoked.");
              load();
            });
          } }) },
    ], keys) : empty("No keys"));
  };
  create.addEventListener("click", () => busy(create, async () => {
    const issued = await api(`/api/admin/teams/${team.id}/keys`, { method: "POST", body: { rpm: rpm.value ? Number(rpm.value) : null } });
    newKeySlot.replaceChildren(shownOnce(issued.api_key));
    load();
  }));
  card.append(h("div", { class: "card-head" }, h("h2", { text: "API keys" }), h("div", { class: "row" }, h("label", { class: "muted", text: "RPM" }), rpm, create)), newKeySlot, listSlot);
  await load();
  return card;
}

async function openTeam(team, refresh) {
  const body = h("div", { class: "dialog-body" });
  const facts = h("dl", { class: "facts" },
    ...[["Requests", fmt.count(team.requests)], ["Error rate", fmt.pct(team.error_rate)], ["p95", fmt.ms(team.p95_ms)],
      ["This month", fmt.inr(team.month_spend_inr)], ["Tokens this month", fmt.compact(team.month_tokens)], ["Created", fmt.ago(team.created_at)]]
      .map(([label, value]) => h("div", {}, h("dt", { text: label }), h("dd", { text: value }))));
  body.append(facts, limitsForm(team, refresh), await keysCard(team),
    h("div", { class: "row" },
      h("a", { class: "btn", href: `#/routes?team=${team.id}`, text: "Edit routing" }),
      h("a", { class: "btn", href: `#/prompts?team=${team.id}`, text: "Prompts & evals" }),
      h("a", { class: "btn", href: `#/traces?team=${team.id}`, text: "Traces" })));
  const { dialog } = openDialog(team.name, body);
  for (const link of body.querySelectorAll("a")) link.addEventListener("click", () => dialog.close());
}

function createTeam(refresh) {
  const name = h("input", { type: "text", required: true, maxlength: 100, placeholder: "e.g. payments-team", autocomplete: "off" });
  const budget = h("input", { type: "number", min: 0, step: "0.01", placeholder: "No limit" });
  const rpm = h("input", { type: "number", min: 1, step: 1, placeholder: "Default" });
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const submit = h("button", { class: "btn primary", type: "submit", text: "Create team" });
  const form = h("form", { class: "dialog-body" }, field("Name", name, "Letters, numbers, spaces, - _ ."), h("div", { class: "form-grid" }, field("Monthly budget (₹)", budget), field("Requests per minute", rpm)), errorLine, h("div", { class: "row end" }, submit));
  const { dialog } = openDialog("New team", form, { kind: "modal", onClose: refresh });
  name.focus();
  form.addEventListener("submit", event => {
    event.preventDefault();
    busy(submit, async () => {
      errorLine.textContent = "";
      try {
        const created = await api("/api/admin/teams", { method: "POST", body: {
          name: name.value.trim(), budget_inr: budget.value === "" ? null : Number(budget.value), rpm: rpm.value ? Number(rpm.value) : null } });
        form.replaceChildren(h("p", { text: `Team "${name.value.trim()}" is ready.` }), shownOnce(created.api_key),
          h("div", { class: "row end" }, h("button", { class: "btn primary", type: "button", text: "Done", onclick: () => dialog.close() })));
      } catch (error) { errorLine.textContent = error.message }
    });
  });
}

export async function render({ windowMinutes, params, refresh }) {
  const search = h("input", { type: "search", placeholder: "Search teams", "aria-label": "Search teams", value: params.get("q") || "" });
  const listSlot = h("div");
  const hideEvalTeams = h("input", { type: "checkbox", checked: localStorage.getItem(HIDE_EVAL_TEAMS_KEY) === "1" });
  const hideEvalLabel = h("span");
  let teams = [];
  const draw = () => {
    const evalCount = teams.filter(isEvalTeam).length;
    const shown = hideEvalTeams.checked ? teams.filter(team => !isEvalTeam(team)) : teams;
    hideEvalLabel.textContent = `Hide eval teams (${evalCount})`;
    const nothingShown = teams.length
      ? empty("Only eval teams here", "Untick Hide eval teams to see them.")
      : empty("No teams match", "Create one with New team.");
    listSlot.replaceChildren(shown.length ? table([
      { label: "Team", render: team => h("strong", { text: team.name }) },
      { label: "Requests", align: "right", render: team => fmt.count(team.requests) },
      { label: "Errors", align: "right", render: team => fmt.pct(team.error_rate) },
      { label: "p95", align: "right", render: team => fmt.ms(team.p95_ms) },
      { label: "Spend this month", render: budgetCell },
      { label: "Keys", align: "right", render: team => team.active_keys },
      { label: "Routing", render: team => team.route ? chip(team.route.strategy.replace("_", " "), "info") : "—" },
    ], shown, { onRow: team => openTeam(team, load) }) : nothingShown);
  };
  const load = async () => {
    teams = await api(`/api/admin/teams?${query({ window_minutes: windowMinutes, q: search.value.trim() })}`);
    draw();
    const wanted = params.get("team");
    const team = wanted && teams.find(candidate => candidate.id === wanted);
    if (team) { params.delete("team"); openTeam(team, load) }
  };
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 250) });
  hideEvalTeams.addEventListener("change", () => { localStorage.setItem(HIDE_EVAL_TEAMS_KEY, hideEvalTeams.checked ? "1" : "0"); draw() });
  await load();
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", { text: "Teams" }), search, h("label", { class: "row" }, hideEvalTeams, hideEvalLabel),
      h("button", { class: "btn primary", type: "button", onclick: () => createTeam(load) }, icon("plus", 14), "New team")),
    listSlot);
}
