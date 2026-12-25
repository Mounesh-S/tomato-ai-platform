import { api, query } from "../api.js";
import { trafficChart } from "../chart.js";
import { BREAKER_TONE, bar, chip, empty, fmt, h, table } from "../ui.js";

const OVERHEAD_TARGET_MS = 50;

function platformCapCard({ daily_budget_inr: budget, spent_today_inr: spent }) {
  const head = h("div", { class: "card-head" }, h("h2", { text: "Platform cap today" }), budget ? null : chip("off"));
  if (!budget) return h("section", { class: "card" }, head, h("p", { class: "muted", text: "Set PLATFORM_DAILY_BUDGET_INR to limit what all teams together spend in one day." }));
  const used = spent / budget;
  return h("section", { class: "card" }, head,
    h("div", { class: "bars" }, h("div", { class: "item" }, h("span", { text: `${fmt.inr(spent)} of ${fmt.inr(budget)}` }), h("span", { class: "num", text: fmt.pct(used) }),
      bar(used, used >= 1 ? "no" : used >= 0.8 ? "warn" : "ok"))),
    h("p", { class: "muted", text: "All teams share it. When it is full, new requests get 429 until 00:00 UTC (5:30 am IST)." }));
}

function kpi(label, value, ...sub) {
  return h("div", { class: "kpi" }, h("div", { class: "label", text: label }), h("div", { class: "value", text: value }), h("div", { class: "sub" }, ...sub));
}

export async function render({ windowMinutes, navigate }) {
  const window = query({ window_minutes: windowMinutes });
  const [overview, teams, models, platformSpend] = await Promise.all([
    api(`/api/admin/overview?${window}`),
    api(`/api/admin/teams?${window}`),
    api(`/api/admin/models?${window}`),
    api("/api/admin/platform-spend"),
  ]);
  const overheadOk = overview.overhead_p95_ms !== null && overview.overhead_p95_ms < OVERHEAD_TARGET_MS;
  const kpis = h("section", { class: "kpis", "aria-label": "Key numbers" },
    kpi("Requests", fmt.count(overview.requests), `${fmt.compact(overview.tokens)} tokens · ${overview.active_teams} teams`),
    kpi("Error rate", fmt.pct(overview.error_rate), `${overview.errors} errors · ${overview.rejected} rejected`),
    kpi("Latency p50 / p95", `${fmt.ms(overview.p50_ms)} / ${fmt.ms(overview.p95_ms)}`, "successful answers"),
    kpi("Gateway overhead p95", fmt.ms(overview.overhead_p95_ms),
      overview.overhead_p95_ms === null ? "no data" : chip(overheadOk ? `under ${OVERHEAD_TARGET_MS} ms` : `over ${OVERHEAD_TARGET_MS} ms`, overheadOk ? "ok" : "no"),
      `p50 ${fmt.ms(overview.overhead_p50_ms)}`),
    kpi("Spend", fmt.inr(overview.spend_inr), "provider cost in this window"),
    kpi("Cache hit rate", fmt.pct(overview.cache_hit_rate), "of requests that could use it"),
    kpi("Fallback rate", fmt.pct(overview.fallback_rate), "answered by a backup model"),
    kpi("Cancelled", fmt.count(overview.cancelled), "client went away"),
  );

  const traffic = h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", { text: "Traffic and p95 latency" }),
      h("div", { class: "legend" }, h("span", {}, h("i", { class: "requests" }), "Requests"), h("span", {}, h("i", { class: "errors" }), "Errors"), h("span", {}, h("i", { class: "latency" }), "p95 latency"))),
    overview.requests ? trafficChart(overview.series) : empty("No requests in this window", "Send a request to the gateway and it shows up here."));

  const spenders = teams.filter(team => team.window_spend_inr > 0).sort((a, b) => b.window_spend_inr - a.window_spend_inr).slice(0, 8);
  const topSpend = spenders[0]?.window_spend_inr || 1;
  const spend = h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", { text: "Spend by team" })),
    spenders.length
      ? h("div", { class: "bars" }, spenders.map(team => h("button", { class: "item", type: "button", onclick: () => navigate("teams", { team: team.id }) },
          h("span", { text: team.name }), h("span", { class: "num", text: fmt.inr(team.window_spend_inr) }), bar(team.window_spend_inr / topSpend))))
      : empty("No spend yet"));

  const usedModels = models.filter(model => model.attempts > 0);
  const health = h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", { text: "Model health" })),
    usedModels.length
      ? table([
          { label: "Model", render: model => h("span", {}, model.id, h("br"), h("span", { class: "muted", text: model.provider })) },
          { label: "Breaker", render: model => chip(model.breaker.replace("_", " "), BREAKER_TONE[model.breaker]) },
          { label: "Success", align: "right", render: model => fmt.pct(model.success_rate) },
          { label: "p50", align: "right", render: model => fmt.ms(model.p50_ms) },
          { label: "p95", align: "right", render: model => fmt.ms(model.p95_ms) },
          { label: "Tries", align: "right", render: model => fmt.count(model.attempts) },
        ], usedModels, { onRow: model => navigate("traces", { model: model.id }) })
      : empty("No model calls yet"));

  return [kpis, platformCapCard(platformSpend), traffic, h("div", { class: "grid-2" }, spend, health)];
}
