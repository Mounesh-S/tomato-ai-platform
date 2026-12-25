import { api, query } from "../api.js";
import { bar, busy, chip, empty, field, fmt, h, openDialog, table, toast } from "../ui.js";

const PRODUCTION = "production";
const RUN_TONE = { queued: "info", running: "warn", done: "ok", failed: "no" };
const REFRESH_RUNNING_MS = 3000;

const promptText = version => version.messages.map(message => `[${message.role}]\n${message.content}`).join("\n\n");

// Line diff by longest common subsequence; prompts are short, so the simple table is plenty fast.
function lineDiff(before, after) {
  const a = before.split("\n"), b = after.split("\n");
  const lengths = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--)
    lengths[i][j] = a[i] === b[j] ? lengths[i + 1][j + 1] + 1 : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
  const lines = [];
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { lines.push(["", a[i]]); i++; j++ }
    else if (j < b.length && (i === a.length || lengths[i][j + 1] >= lengths[i + 1][j])) lines.push(["add", b[j++]]);
    else lines.push(["del", a[i++]]);
  }
  return h("div", { class: "diff message-block" }, lines.map(([kind, text]) => h("pre", { class: kind, text: `${kind === "add" ? "+ " : kind === "del" ? "− " : "  "}${text}` })));
}

async function promoteToProduction(team, promptName, versionNumber) {
  await api(`/api/prompts/${encodeURIComponent(promptName)}/labels/${PRODUCTION}`, { method: "PUT", body: { version: versionNumber }, team });
  toast(`v${versionNumber} is live. No deploy needed.`);
}

function versionCard(prompt, version, team, reload) {
  const labels = Object.entries(prompt.labels).filter(([, number]) => number === version.version).map(([label]) => label);
  const live = labels.includes(PRODUCTION);
  const productionVersion = prompt.versions.find(candidate => candidate.version === prompt.labels[PRODUCTION]);
  const promote = h("button", { class: "btn small primary", type: "button", text: "Promote to production" });
  promote.addEventListener("click", () => busy(promote, async () => {
    await promoteToProduction(team, prompt.name, version.version);
    reload();
  }));
  const compare = productionVersion && !live
    ? h("button", { class: "btn small", type: "button", text: `Compare with v${productionVersion.version}`,
        onclick: () => openDialog(`v${productionVersion.version} → v${version.version}`, lineDiff(promptText(productionVersion), promptText(version))) })
    : null;
  return h("details", { class: "card", open: live },
    h("summary", { class: "row" }, h("strong", { text: `v${version.version}` }), ...labels.map(label => chip(label, label === PRODUCTION ? "ok" : "info")),
      h("span", { class: "muted", text: version.note || "" }), h("span", { class: "muted", text: fmt.ago(version.created_at) })),
    h("div", { class: "row" }, chip(`model: ${version.model ?? "route picks"}`), ...Object.entries(version.params).map(([name, value]) => chip(`${name}: ${value}`))),
    ...version.messages.map(message => h("div", { class: "message-block" }, h("div", { class: "role", text: message.role }), h("pre", { text: message.content }))),
    h("div", { class: "row end" }, compare, live ? null : promote));
}

async function promptPanel(team, name, reload) {
  const prompt = await api(`/api/prompts/${encodeURIComponent(name)}`, { team });
  return h("div", { class: "grid-stack" }, [...prompt.versions].reverse().map(version => versionCard(prompt, version, team, reload)));
}

function reportTable(report) {
  if (!report.results.length) return empty(report.status === "failed" ? "Run failed" : "No results yet", report.error || "Results appear as items finish.");
  const best = report.best && `${report.best.prompt_version}|${report.best.model}`;
  return table([
    { label: "Version", render: row => h("span", { class: "row" }, `v${row.prompt_version}`, `${row.prompt_version}|${row.model}` === best ? chip("best", "ok") : null) },
    { label: "Model", render: row => row.model },
    { label: "Accuracy", render: row => h("div", { class: "bars" }, h("div", { class: "item" }, h("span", { class: "num", text: fmt.pct(row.accuracy) }), h("span"), bar(row.accuracy, row.accuracy >= 0.8 ? "ok" : row.accuracy >= 0.5 ? "warn" : "no"))) },
    { label: "p50", align: "right", render: row => fmt.ms(row.p50_ms) },
    { label: "p95", align: "right", render: row => fmt.ms(row.p95_ms) },
    { label: "Cost", align: "right", render: row => fmt.inr(row.cost_inr + row.judge_cost_inr) },
    { label: "Failures", align: "right", render: row => row.failures },
  ], report.results);
}

function promoteBestRow(team, report, liveVersion, onPromoted) {
  const { prompt_version: bestVersion, model } = report.best;
  if (bestVersion === liveVersion) return h("div", { class: "row" }, chip(`v${bestVersion} is already live`, "ok"));
  const promote = h("button", { class: "btn small primary", type: "button", text: `Promote v${bestVersion} to production` });
  const row = h("div", { class: "row end" }, h("span", { class: "muted", text: `Best: v${bestVersion} on ${model}. This changes the prompt only, not the model.` }), promote);
  promote.addEventListener("click", () => busy(promote, async () => {
    await promoteToProduction(team, report.prompt, bestVersion);
    row.replaceChildren(chip(`v${bestVersion} is live`, "ok"));
    onPromoted();
  }));
  return row;
}

function openRun(team, runId, prompts, onPromoted) {
  const slot = h("div", { class: "grid-stack" });
  let timer;
  const load = async () => {
    const report = await api(`/api/evals/runs/${runId}`, { team });
    const liveVersion = prompts.find(item => item.name === report.prompt)?.labels[PRODUCTION];
    const summary = h("div", { class: "row" }, chip(report.status, RUN_TONE[report.status]), h("span", { text: `${report.prompt} v${report.versions.join(", v")} on ${report.dataset}` }), chip(report.scorer, "info"));
    slot.replaceChildren(summary, reportTable(report));
    if (report.status === "done" && report.best) slot.append(promoteBestRow(team, report, liveVersion, onPromoted));
    if (["queued", "running"].includes(report.status)) timer = setTimeout(load, REFRESH_RUNNING_MS);
  };
  openDialog("Eval report", slot, { onClose: () => clearTimeout(timer) });
  load();
}

function newRunForm(team, prompts, datasets, models, onStarted) {
  const dataset = h("select", {}, datasets.map(item => h("option", { value: item.name, text: `${item.name} (${item.items} items, ${item.scorer})` })));
  const prompt = h("select", {}, prompts.map(item => h("option", { value: item.name, text: item.name })));
  const versions = h("input", { type: "text", placeholder: "e.g. 1, 2" });
  const modelBoxes = models.map(model => h("label", { class: "row" }, h("input", { type: "checkbox", value: model.id }), model.id));
  const fillVersions = () => {
    const latest = prompts.find(item => item.name === prompt.value)?.latest_version ?? 1;
    versions.value = latest > 1 ? `${latest - 1}, ${latest}` : "1";
  };
  prompt.addEventListener("change", fillVersions);
  fillVersions();
  const errorLine = h("p", { class: "error-text", role: "alert" });
  const start = h("button", { class: "btn primary", type: "submit", text: "Start eval run" });
  const form = h("form", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "New eval run" })),
    h("div", { class: "form-grid" }, field("Dataset", dataset), field("Prompt", prompt)),
    field("Versions", versions, "Up to 4, comma separated."),
    h("div", { class: "field" }, h("span", { class: "label", text: "Models (up to 4)" }), h("div", { class: "list" }, modelBoxes)),
    errorLine, h("div", { class: "row end" }, start));
  form.addEventListener("submit", event => {
    event.preventDefault();
    busy(start, async () => {
      errorLine.textContent = "";
      try {
        const run = await api("/api/evals/runs", { method: "POST", team, body: {
          dataset: dataset.value, prompt: prompt.value,
          versions: versions.value.split(",").map(value => Number(value.trim())).filter(Boolean),
          models: modelBoxes.map(label => label.querySelector("input")).filter(box => box.checked).map(box => box.value) } });
        toast("Eval run started.");
        onStarted(run.run_id);
      } catch (error) { errorLine.textContent = error.message }
    });
  });
  return form;
}

export async function render({ params, navigate, refresh }) {
  const teams = await api("/api/admin/teams?window_minutes=43200");
  if (!teams.length) return empty("No teams yet");
  const team = (teams.find(candidate => candidate.id === params.get("team")) ?? teams[0]).id;
  const [prompts, datasets, runs, models] = await Promise.all([
    api("/api/prompts", { team }), api("/api/evals/datasets", { team }), api("/api/evals/runs", { team }), api("/api/admin/models"),
  ]);
  const teamPicker = h("select", { "aria-label": "Team" }, teams.map(item => h("option", { value: item.id, selected: item.id === team, text: item.name })));
  teamPicker.addEventListener("change", () => navigate("prompts", { team: teamPicker.value }));
  const selectedName = params.get("prompt") ?? prompts[0]?.name;
  const promptList = h("div", { class: "list" }, prompts.map(item => h("button", { type: "button", "aria-current": String(item.name === selectedName),
    onclick: () => navigate("prompts", { team, prompt: item.name }) }, h("strong", { text: item.name }), h("span", { class: "muted", text: `v${item.latest_version}` }),
    item.labels[PRODUCTION] ? chip(`live v${item.labels[PRODUCTION]}`, "ok") : null)));
  const detail = selectedName && prompts.some(item => item.name === selectedName)
    ? await promptPanel(team, selectedName, refresh)
    : empty("No prompts for this team", "Teams create prompts with POST /api/prompts/{name}/versions.");

  const runList = runs.length ? table([
    { label: "Started", render: run => fmt.ago(run.created_at) },
    { label: "Prompt", render: run => `${run.prompt} v${run.versions.join(", v")}` },
    { label: "Dataset", render: run => run.dataset },
    { label: "Models", render: run => run.models.join(", ") },
    { label: "Status", render: run => chip(run.status, RUN_TONE[run.status]) },
  ], runs, { onRow: run => openRun(team, run.run_id, prompts, refresh) }) : empty("No eval runs yet");

  return [
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Team" }), teamPicker)),
    h("div", { class: "split" }, h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Prompts" })), prompts.length ? promptList : empty("None yet")), detail),
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", { text: "Eval runs" })), runList),
    datasets.length && prompts.length
      ? newRunForm(team, prompts, datasets, models.map(model => ({ id: model.id })), runId => { refresh(); openRun(team, runId, prompts, refresh) })
      : h("section", { class: "card" }, empty("No datasets yet", "Create one with POST /api/evals/datasets, then run v1 against v2 here.")),
  ];
}
