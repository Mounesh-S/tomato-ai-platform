import { api, query } from "../api.js";
import { busy, chip, confirmAction, empty, field, fmt, h, openDialog, segmented, table, toast } from "../ui.js";

const STRATEGIES = [["cheapest", "Cheapest"], ["fastest", "Fastest"], ["best_quality", "Best quality"]];
const STRATEGY_HELP = {
  cheapest: "Lowest price per token first.",
  fastest: "Lowest measured latency first (models not timed yet count as 1 s).",
  best_quality: "Highest quality score first.",
};
const UNMEASURED_MS = 1000;
const DEFAULT_ROUTE = "default";
const ROUTE_NAME = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const cheaperFirst = (a, b) => a.blended_usd_per_million - b.blended_usd_per_million;

// The gateway's ordering; for speed it uses each gateway's recent average, the preview uses the traces' p50.
function plannedOrder(strategy, candidates, models) {
  const score = {
    cheapest: model => model.blended_usd_per_million,
    fastest: model => model.p50_ms ?? UNMEASURED_MS,
    best_quality: model => -model.quality_score,
  }[strategy];
  const byScore = (a, b) => score(a) - score(b) || cheaperFirst(a, b);
  const fastestFirst = (a, b) => (a.p50_ms ?? UNMEASURED_MS) - (b.p50_ms ?? UNMEASURED_MS) || cheaperFirst(a, b);
  const inRoute = models.filter(model => !candidates.length || candidates.includes(model.id)).sort(byScore);
  const outside = models.filter(model => !inRoute.includes(model)).sort(fastestFirst);
  return { inRoute, outside };
}

function editor(teamId, routeName, savedRoute, models, onSaved, onDeleted) {
  const route = { ...savedRoute, candidates: [...savedRoute.candidates] };
  const preview = h("ol", { class: "list" });
  const showPreview = () => {
    const { inRoute, outside } = plannedOrder(route.strategy, route.candidates, models);
    preview.replaceChildren(
      ...inRoute.map((model, index) => h("li", { class: "row" }, chip(String(index + 1), "brand"), h("span", { text: model.id }),
        h("span", { class: "muted num", text: `${fmt.ms(model.p50_ms)} · q${model.quality_score} · $${model.blended_usd_per_million.toFixed(2)}/M` }))),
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
  const save = h("button", { class: "btn primary", type: "submit", text: `Save "${routeName}"` });
  const remove = routeName === DEFAULT_ROUTE ? null : h("button", { class: "btn", type: "button", text: "Delete route" });
  remove?.addEventListener("click", async () => {
    if (!await confirmAction("Delete route?", `Route "${routeName}" and its settings are removed. This cannot be undone.`, "Delete route")) return;
    busy(remove, async () => {
      await api(`/api/admin/teams/${teamId}/routes/${routeName}`, { method: "DELETE" });
      toast(`Route "${routeName}" deleted.`);
      onDeleted();
    });
  });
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
        errorLine, h("div", { class: "row end" }, remove, save))));
  form.addEventListener("submit", event => {
    event.preventDefault();
    busy(save, async () => {
      errorLine.textContent = "";
      try {
        await api(`/api/admin/teams/${teamId}/routes/${routeName}`, { method: "PUT", body: {
          strategy: route.strategy, candidates: route.candidates, timeout_ms: Number(timeout.value), max_retries: Number(retries.value),
          cache_enabled: cacheOn.checked, cache_threshold: Number(threshold.value), cache_ttl_s: Number(ttl.value) } });
        toast("Routing saved. Gateways apply it within seconds.");
        onSaved();
      } catch (error) { errorLine.textContent = error.message }
    });
  });
  return form;
}

function newRouteDialog(teamId, copyFrom, onCreated) {
  const name = h("input", { type: "text", placeholder: "e.g. fast-lane", maxlength: 32, pattern: ROUTE_NAME.source, required: true });
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const create = h("button", { class: "btn primary", type: "submit", text: "Create route" });
  const form = h("form", { class: "dialog-body" },
    field("Route name", name, "Lowercase letters, digits, - and _. Starts as a copy of the route you are viewing."), errorLine,
    h("div", { class: "row end" }, create));
  const { close } = openDialog("New route", form, { kind: "modal" });
  form.addEventListener("submit", event => {
    event.preventDefault();
    busy(create, async () => {
      try {
        await api(`/api/admin/teams/${teamId}/routes/${name.value}`, { method: "PUT", body: copyFrom });
        close();
        onCreated(name.value);
      } catch (error) { errorLine.textContent = error.message }
    });
  });
}

const lowerIsBetter = (arms, key) => {
  const values = arms.map(arm => arm[key]).filter(value => value !== null);
  return arm => arms.length === 2 && values.length === 2 && values[0] !== values[1] && arm[key] === Math.min(...values);
};

function comparison(arms) {
  if (!arms.length) return empty("No traffic yet", "Numbers appear as requests without an X-Tomato-Route header arrive.");
  const better = Object.fromEntries(["error_rate", "p50_ms", "p95_ms", "inr_per_request"].map(key => [key, lowerIsBetter(arms, key)]));
  const marked = (key, text) => arm => h("span", { class: "row end" }, text(arm), better[key](arm) ? chip("better", "ok") : null);
  return table([
    { label: "Side", render: arm => h("span", { class: "row" }, chip(arm.arm === "variant" ? "B" : "A", arm.arm === "variant" ? "info" : ""), arm.route_name) },
    { label: "Requests", align: "right", render: arm => fmt.count(arm.requests) },
    { label: "Errors", align: "right", render: marked("error_rate", arm => fmt.pct(arm.error_rate)) },
    { label: "p50", align: "right", render: marked("p50_ms", arm => fmt.ms(arm.p50_ms)) },
    { label: "p95", align: "right", render: marked("p95_ms", arm => fmt.ms(arm.p95_ms)) },
    { label: "₹ / request", align: "right", render: marked("inr_per_request", arm => fmt.inr(arm.inr_per_request)) },
    { label: "Fallbacks", align: "right", render: arm => fmt.pct(arm.fallback_rate) },
    { label: "Cache hits", align: "right", render: arm => fmt.pct(arm.cache_hit_rate) },
  ], arms);
}

function abTestCard(teamId, routeNames, experiment, refresh) {
  const variants = routeNames.filter(name => name !== DEFAULT_ROUTE);
  const card = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "A/B test" }),
    experiment ? chip(`running · started ${fmt.ago(experiment.started_at)}`, "ok") : chip("off")));
  if (!variants.length) {
    card.append(empty("Needs a second route", "Create another route, change what you want to test, then split traffic here."));
    return card;
  }
  const variant = h("select", {}, variants.map(name => h("option", { value: name, selected: name === experiment?.variant_route, text: name })));
  const percent = h("input", { type: "number", min: 1, max: 99, step: 1, value: experiment?.variant_percent ?? 20 });
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const call = (button, path, method, body, message) => busy(button, async () => {
    errorLine.textContent = "";
    try {
      await api(`/api/admin/teams/${teamId}/experiment${path}`, { method, body });
      toast(message);
      refresh();
    } catch (error) { errorLine.textContent = error.message }
  });
  const start = h("button", { class: "btn primary", type: "button", text: experiment ? "Update split" : "Start test" });
  start.addEventListener("click", () => call(start, "", "PUT", { variant_route: variant.value, variant_percent: Number(percent.value) },
    "A/B split saved. Gateways apply it within seconds."));
  const actions = [start];
  if (experiment) {
    const stop = h("button", { class: "btn", type: "button", text: "Stop test" });
    stop.addEventListener("click", async () => {
      if (!await confirmAction("Stop the A/B test?", "Everyone goes back to the default route. The numbers so far stay in the traces.", "Stop test")) return;
      call(stop, "", "DELETE", undefined, "Test stopped. Everyone is on the default route.");
    });
    const promote = h("button", { class: "btn", type: "button", text: `Make "${experiment.variant_route}" the default` });
    promote.addEventListener("click", async () => {
      const message = `The default route's settings are replaced by "${experiment.variant_route}"'s and the test ends. The old default settings are not kept.`;
      if (!await confirmAction("Make B the default?", message, "Replace default")) return;
      call(promote, "/promote", "POST", undefined, "The default route now has B's settings.");
    });
    actions.unshift(stop, promote);
  }
  card.append(
    h("p", { class: "muted", text: "Requests that do not name a route are split by user (the request's user field, else the session, else the API key), so each person always gets the same side. A new route B starts a fresh test; changing only the share keeps everyone where they are." }),
    h("div", { class: "form-grid" }, field("Route B", variant), field("Share of users on B (%)", percent)),
    errorLine, h("div", { class: "row end" }, actions));
  if (experiment) card.append(comparison(experiment.arms));
  return card;
}

function shadowCard(teamId, models, shadow, refresh) {
  const card = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Shadow test" }),
    shadow ? chip(`running · started ${fmt.ago(shadow.started_at)}`, "ok") : chip("off")));
  const model = h("select", {}, models.map(item => h("option", { value: item.id, selected: item.id === shadow?.model_id, text: item.id })));
  const percent = h("input", { type: "number", min: 1, max: 100, step: 1, value: shadow?.sample_percent ?? 10 });
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const call = (button, method, body, message) => busy(button, async () => {
    errorLine.textContent = "";
    try {
      await api(`/api/admin/teams/${teamId}/shadow`, { method, body });
      toast(message);
      refresh();
    } catch (error) { errorLine.textContent = error.message }
  });
  const save = h("button", { class: "btn primary", type: "button", text: shadow ? "Update" : "Start shadowing" });
  save.addEventListener("click", () => call(save, "PUT", { model_id: model.value, sample_percent: Number(percent.value) },
    "Shadow test saved. Gateways apply it within seconds."));
  const stop = shadow ? h("button", { class: "btn", type: "button", text: "Stop" }) : null;
  stop?.addEventListener("click", () => call(stop, "DELETE", undefined, "Shadow test stopped."));
  card.append(
    h("p", { class: "muted", text: "After a caller has their answer, a sample of the same requests (with personal data still masked) goes to this model in the background. Callers never see it; only its numbers are kept, not its answers. Its cost is shown here and is not charged to the team." }),
    h("div", { class: "form-grid" }, field("Shadow model", model), field("Share of answered requests (%)", percent)),
    errorLine, h("div", { class: "row end" }, stop, save));
  if (!shadow) return card;
  if (!shadow.requests) {
    card.append(empty("No shadowed requests yet", "Numbers appear as sampled requests are answered."));
    return card;
  }
  const sides = [{ side: "Live answer", ...shadow.main }, { side: shadow.model_id, ...shadow.shadow }];
  card.append(
    h("div", { class: "row" }, chip(`${fmt.count(shadow.requests)} requests compared`),
      shadow.agreement !== null ? chip(`agreement ${fmt.pct(shadow.agreement)}`, shadow.agreement >= 0.6 ? "ok" : "warn") : null,
      shadow.schema_pass_rate !== null ? chip(`schema passed ${fmt.pct(shadow.schema_pass_rate)}`, shadow.schema_pass_rate >= 0.95 ? "ok" : "warn") : null),
    table([
      { label: "Side", render: row => row.side },
      { label: "Success", align: "right", render: row => fmt.pct(row.success_rate) },
      { label: "p50", align: "right", render: row => fmt.ms(row.p50_ms) },
      { label: "p95", align: "right", render: row => fmt.ms(row.p95_ms) },
      { label: "₹ / request", align: "right", render: row => fmt.inr(row.inr_per_request) },
    ], sides));
  return card;
}

export async function render({ windowMinutes, params, navigate, refresh }) {
  const [teams, models] = await Promise.all([
    api(`/api/admin/teams?${query({ window_minutes: windowMinutes })}`),
    api(`/api/admin/models?${query({ window_minutes: windowMinutes })}`),
  ]);
  if (!teams.length) return empty("No teams yet", "Create a team first.");
  const team = teams.find(candidate => candidate.id === params.get("team")) ?? teams[0];
  const [routes, experiment, shadow] = await Promise.all([
    api(`/api/admin/teams/${team.id}/routes`), api(`/api/admin/teams/${team.id}/experiment`), api(`/api/admin/teams/${team.id}/shadow`),
  ]);
  const routeNames = Object.keys(routes);
  const routeName = routeNames.includes(params.get("route")) ? params.get("route") : DEFAULT_ROUTE;
  const show = (name, teamId = team.id) => navigate("routes", { team: teamId, route: name });
  const picker = h("select", { "aria-label": "Team" }, teams.map(item => h("option", { value: item.id, selected: item.id === team.id, text: item.name })));
  picker.addEventListener("change", () => show(DEFAULT_ROUTE, picker.value));
  const addRoute = h("button", { class: "btn", type: "button", text: "New route" });
  addRoute.addEventListener("click", () => newRouteDialog(team.id, routes[routeName], show));
  const routeLabel = name => name === experiment?.variant_route ? `${name} (B)` : name;
  return [
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Team" }), picker),
      h("div", { class: "row" }, segmented(routeNames.map(name => [name, routeLabel(name)]), routeName, show), addRoute)),
    abTestCard(team.id, routeNames, experiment, refresh),
    shadowCard(team.id, models, shadow, refresh),
    editor(team.id, routeName, routes[routeName], models, refresh, () => show(DEFAULT_ROUTE)),
  ];
}
