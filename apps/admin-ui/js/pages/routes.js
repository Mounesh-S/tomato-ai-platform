import { api, query } from "../api.js";
import { busy, chip, empty, field, fmt, h, segmented, toast } from "../ui.js";

const STRATEGIES = [["cheapest", "Cheapest"], ["fastest", "Fastest"], ["best_quality", "Best quality"]];
const STRATEGY_HELP = {
  cheapest: "Lowest price per token first.",
  fastest: "Lowest measured latency first (models not timed yet count as 1 s).",
  best_quality: "Highest quality score first.",
};
const UNMEASURED_MS = 1000;
const blendedPrice = model => (model.input_usd_per_million + model.output_usd_per_million) / 2;

// The same ordering the gateway uses, so the preview matches what will really happen.
function plannedOrder(strategy, candidates, models) {
  const score = {
    cheapest: model => blendedPrice(model),
    fastest: model => model.p50_ms ?? UNMEASURED_MS,
    best_quality: model => -model.quality_score,
  }[strategy];
  const byScore = (a, b) => score(a) - score(b) || blendedPrice(a) - blendedPrice(b);
  const fastestFirst = (a, b) => (a.p50_ms ?? UNMEASURED_MS) - (b.p50_ms ?? UNMEASURED_MS) || blendedPrice(a) - blendedPrice(b);
  const inRoute = models.filter(model => !candidates.length || candidates.includes(model.id)).sort(byScore);
  const outside = models.filter(model => !inRoute.includes(model)).sort(fastestFirst);
  return { inRoute, outside };
}

function editor(team, models, onSaved) {
  const route = { ...team.route, candidates: [...team.route.candidates] };
  const preview = h("ol", { class: "list" });
  const showPreview = () => {
    const { inRoute, outside } = plannedOrder(route.strategy, route.candidates, models);
    preview.replaceChildren(
      ...inRoute.map((model, index) => h("li", { class: "row" }, chip(String(index + 1), "brand"), h("span", { text: model.id }),
        h("span", { class: "muted num", text: `${fmt.ms(model.p50_ms)} · q${model.quality_score} · $${blendedPrice(model).toFixed(2)}/M` }))),
      outside.length ? h("li", { class: "muted", text: `If all fail: ${outside.slice(0, 4).map(model => model.id).join(", ")}${outside.length > 4 ? "…" : ""} (fastest first)` }) : null);
  };
  const help = h("p", { class: "muted", text: STRATEGY_HELP[route.strategy] });
  const modelPicker = h("div", { class: "list" }, models.map(model => {
    const box = h("input", { type: "checkbox", checked: route.candidates.includes(model.id) });
    box.addEventListener("change", () => {
      route.candidates = box.checked ? [...route.candidates, model.id] : route.candidates.filter(id => id !== model.id);
      showPreview();
    });
    return h("label", { class: "row" }, box, h("span", { text: model.id }), h("span", { class: "muted", text: model.provider }),
      model.breaker !== "closed" ? chip(`breaker ${model.breaker.replace("_", " ")}`, "no") : null);
  }));
  const timeout = h("input", { type: "number", min: 1000, max: 300000, step: 500, value: route.timeout_ms });
  const retries = h("input", { type: "number", min: 0, max: 5, step: 1, value: route.max_retries });
  const cacheOn = h("input", { type: "checkbox", checked: route.cache_enabled });
  const threshold = h("input", { type: "range", min: 0.8, max: 0.99, step: 0.01, value: route.cache_threshold });
  const thresholdValue = h("span", { class: "num", text: Number(route.cache_threshold).toFixed(2) });
  threshold.addEventListener("input", () => { thresholdValue.textContent = Number(threshold.value).toFixed(2) });
  const ttl = h("input", { type: "number", min: 60, step: 60, value: route.cache_ttl_s });
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const save = h("button", { class: "btn primary", type: "submit", text: "Save routing" });
  showPreview();

  const form = h("form", { class: "grid-2" },
    h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h2", { text: "Strategy" })),
      segmented(STRATEGIES, route.strategy, value => { route.strategy = value; help.textContent = STRATEGY_HELP[value]; showPreview() }),
      help,
      h("h3", { text: "Models in this team's list", class: "muted" }),
      h("p", { class: "muted", text: "None ticked = every model." }),
      modelPicker),
    h("div", { class: "grid-stack" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Try order now" })), preview),
      h("section", { class: "card" },
        h("div", { class: "card-head" }, h("h2", { text: "Resilience and cache" })),
        h("div", { class: "form-grid" }, field("Timeout per try (ms)", timeout), field("Retries per model", retries)),
        h("label", { class: "row" }, cacheOn, "Semantic cache on"),
        h("div", { class: "field" }, h("span", { class: "label" }, "Match threshold ", thresholdValue), threshold, h("span", { class: "hint", text: "Higher = only near-identical questions share an answer." })),
        field("Cache lifetime (seconds)", ttl),
        errorLine, h("div", { class: "row end" }, save))));
  form.addEventListener("submit", event => {
    event.preventDefault();
    busy(save, async () => {
      errorLine.textContent = "";
      try {
        await api(`/api/admin/teams/${team.id}/route`, { method: "PUT", body: {
          strategy: route.strategy, candidates: route.candidates, timeout_ms: Number(timeout.value), max_retries: Number(retries.value),
          cache_enabled: cacheOn.checked, cache_threshold: Number(threshold.value), cache_ttl_s: Number(ttl.value) } });
        toast("Routing saved. Gateways apply it within seconds.");
        onSaved();
      } catch (error) { errorLine.textContent = error.message }
    });
  });
  return form;
}

export async function render({ windowMinutes, params, navigate, refresh }) {
  const [teams, models] = await Promise.all([
    api(`/api/admin/teams?${query({ window_minutes: windowMinutes })}`),
    api(`/api/admin/models?${query({ window_minutes: windowMinutes })}`),
  ]);
  const routed = teams.filter(team => team.route);
  if (!routed.length) return empty("No teams yet", "Create a team first.");
  const selected = routed.find(team => team.id === params.get("team")) ?? routed[0];
  const picker = h("select", { "aria-label": "Team" }, routed.map(team => h("option", { value: team.id, selected: team.id === selected.id, text: team.name })));
  picker.addEventListener("change", () => navigate("routes", { team: picker.value }));
  return [
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Team" }), picker)),
    editor(selected, models, refresh),
  ];
}
