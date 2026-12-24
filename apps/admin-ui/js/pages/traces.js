import { api, query } from "../api.js";
import { STATUS_TONE, chip, copyButton, empty, fmt, h, icon, openDialog, table, toast } from "../ui.js";

const OUTCOME = { succeeded: ["ok", "check"], failed: ["no", "cross"], circuit_open: ["warn", "skip"] };

function facts(entries) {
  return h("dl", { class: "facts" }, entries.filter(([, value]) => value !== undefined && value !== null && value !== "")
    .map(([label, value]) => h("div", {}, h("dt", { text: label }), h("dd", { text: String(value) }))));
}

async function openTrace(requestId, navigate) {
  const trace = await api(`/api/admin/traces/${encodeURIComponent(requestId)}`);
  const longest = Math.max(1, ...trace.attempts.map(attempt => attempt.duration_ms || 0));
  const attempts = h("div", { class: "timeline" }, trace.attempts.length ? trace.attempts.map(attempt => {
    const [tone, mark] = OUTCOME[attempt.outcome] ?? ["", "skip"];
    const width = h("span");
    width.style.setProperty("width", `${((attempt.duration_ms || 0) / longest) * 100}%`);
    return h("div", { class: "attempt" }, h("span", { class: `dot ${tone}` }, icon(mark, 12)),
      h("div", {}, h("div", { class: "row" }, h("strong", { text: attempt.model_id }), chip(attempt.outcome.replace("_", " "), tone),
        h("span", { class: "muted num", text: `${fmt.ms(attempt.duration_ms)}${attempt.status_code ? ` · HTTP ${attempt.status_code}` : ""}` })),
        h("div", { class: `bar ${tone}` }, width),
        attempt.error_message ? h("p", { class: "muted mono", text: attempt.error_message }) : null));
  }) : [h("p", { class: "muted", text: "No model was called (rejected or answered from cache)." })]);
  const body = h("div", { class: "dialog-body" },
    h("div", { class: "row" }, chip(trace.status, STATUS_TONE[trace.status]), trace.http_status ? chip(`HTTP ${trace.http_status}`) : null,
      trace.used_fallback ? chip("fallback", "warn") : null, trace.cache_result ? chip(`cache ${trace.cache_result.replace("_", " ")}`, "info") : null,
      h("span", { class: "muted", text: fmt.time(trace.started_at) })),
    h("div", { class: "row" }, h("span", { class: "mono", text: trace.request_id }), copyButton(trace.request_id, "Copy id"),
      copyButton(`${location.origin}${location.pathname}#/traces?trace=${encodeURIComponent(trace.request_id)}`, "Copy link")),
    trace.error_message ? h("p", { class: "error-text", text: `${trace.error_type}: ${trace.error_message}` }) : null,
    facts([["Team", trace.team_name], ["Model", trace.model_id ?? "—"], ["Asked for", trace.requested_model],
      ["Route", trace.route_name], ["A/B side", trace.experiment_arm], ["Strategy", trace.strategy],
      ["Latency", fmt.ms(trace.latency_ms)], ["First token", fmt.ms(trace.first_token_ms)], ["Gateway overhead", fmt.ms(trace.gateway_overhead_ms)],
      ["Tokens in / out", `${trace.prompt_tokens} / ${trace.completion_tokens}${trace.usage_estimated ? " (est.)" : ""}`], ["Cost", fmt.inr(trace.cost_inr)],
      ["Stream", trace.stream ? "yes" : "no"], ["PII hidden", trace.pii_redacted_count], ["JSON repaired", trace.json_repair_used ? "yes" : "no"],
      ["Prompt", trace.prompt_name ? `${trace.prompt_name} v${trace.prompt_version}` : null]]),
    h("h3", { text: "Attempts" }), attempts,
    trace.session_id ? h("button", { class: "btn", type: "button", text: `Whole session: ${trace.session_id}`,
      onclick: () => { dialogHandle.close(); navigate("traces", { session: trace.session_id }) } }) : null);
  const dialogHandle = openDialog("Request", body);
}

export async function render({ params, navigate }) {
  const showTrace = requestId => openTrace(requestId, navigate).catch(error => toast(error.message, "no"));
  const filters = { team: params.get("team"), session: params.get("session"), status: params.get("status"), model: params.get("model") };
  const [teams, models] = await Promise.all([api("/api/admin/teams?window_minutes=43200"), api("/api/admin/models")]);
  const teamPicker = h("select", { "aria-label": "Team" }, h("option", { value: "", text: "All teams" }),
    teams.map(team => h("option", { value: team.id, selected: team.id === filters.team, text: team.name })));
  const statusPicker = h("select", { "aria-label": "Status" }, [["", "Any status"], ["ok", "OK"], ["error", "Error"], ["cancelled", "Cancelled"]]
    .map(([value, label]) => h("option", { value, selected: value === (filters.status || ""), text: label })));
  const modelPicker = h("select", { "aria-label": "Model" }, h("option", { value: "", text: "Any model" }),
    models.map(model => h("option", { value: model.id, selected: model.id === filters.model, text: model.id })));
  const session = h("input", { type: "search", placeholder: "Session id", "aria-label": "Session id", value: filters.session || "" });
  const apply = () => navigate("traces", { team: teamPicker.value, status: statusPicker.value, model: modelPicker.value, session: session.value.trim() });
  for (const control of [teamPicker, statusPicker, modelPicker]) control.addEventListener("change", apply);
  session.addEventListener("change", apply);

  const rows = h("div");
  const more = h("button", { class: "btn", type: "button", text: "Load more" });
  const seen = [];
  let cursor = null;
  const load = async () => {
    more.disabled = true;
    const page = await api(`/api/admin/traces?${query({ team_id: filters.team, status: filters.status, model_id: filters.model, session_id: filters.session, cursor, limit: 50 })}`);
    seen.push(...page.traces);
    cursor = page.next_cursor;
    more.hidden = !cursor;
    more.disabled = false;
    rows.replaceChildren(seen.length ? table([
      { label: "Time", render: trace => h("span", { class: "num", title: fmt.time(trace.started_at), text: fmt.ago(trace.started_at) }) },
      { label: "Team", render: trace => trace.team_name },
      { label: "Model", render: trace => trace.model_id ?? h("span", { class: "muted", text: trace.requested_model }) },
      { label: "Status", render: trace => h("span", { class: "row" }, chip(trace.http_status ? `${trace.status} ${trace.http_status}` : trace.status, STATUS_TONE[trace.status]),
        trace.used_fallback ? chip("fallback", "warn") : null, trace.cache_result && trace.cache_result !== "miss" ? chip("cache", "info") : null) },
      { label: "Latency", align: "right", render: trace => fmt.ms(trace.latency_ms) },
      { label: "Tokens", align: "right", render: trace => fmt.count(trace.prompt_tokens + trace.completion_tokens) },
      { label: "Cost", align: "right", render: trace => fmt.inr(trace.cost_inr) },
    ], seen, { onRow: trace => showTrace(trace.request_id) }) : empty("No traces match", "Every authenticated request is traced; try a wider filter."));
  };
  more.addEventListener("click", load);
  await load();
  if (params.get("trace")) showTrace(params.get("trace"));
  const clear = Object.values(filters).some(Boolean)
    ? h("button", { class: "btn", type: "button", text: "Clear filters", onclick: () => navigate("traces") }) : null;
  return h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", { text: filters.session ? `Session ${filters.session}` : "Requests" }),
      h("div", { class: "row" }, teamPicker, statusPicker, modelPicker, session, clear)),
    rows, h("div", { class: "row end" }, more));
}
