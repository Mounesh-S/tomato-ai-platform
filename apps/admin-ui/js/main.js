import { api } from "./api.js";
import { empty, h, icon, segmented, skeleton, toast } from "./ui.js";

// A new page = one entry here and one module in pages/.
const PAGES = {
  dashboard: { title: "Dashboard", icon: "dashboard", load: () => import("./pages/dashboard.js"), refreshEveryMs: 30_000 },
  teams: { title: "Teams & keys", icon: "teams", load: () => import("./pages/teams.js") },
  routes: { title: "Routes & policies", icon: "routes", load: () => import("./pages/routes.js") },
  prompts: { title: "Prompts & evals", icon: "prompts", load: () => import("./pages/prompts.js") },
  traces: { title: "Traces", icon: "traces", load: () => import("./pages/traces.js") },
};
const WINDOWS = [[60, "1 h"], [1440, "24 h"], [10_080, "7 d"], [43_200, "30 d"]];
const WINDOW_KEY = "tomato-admin-window";

const state = { windowMinutes: Number(localStorage.getItem(WINDOW_KEY)) || 1440, renderCount: 0, refreshTimer: 0 };
const pageRoot = document.getElementById("page");

function route() {
  const [name, search] = location.hash.replace(/^#\/?/, "").split("?");
  return { name: PAGES[name] ? name : "dashboard", params: new URLSearchParams(search || "") };
}

export function navigate(name, params = {}) {
  const search = new URLSearchParams(Object.entries(params).filter(([, value]) => value)).toString();
  location.hash = `#/${name}${search ? `?${search}` : ""}`;
}

async function render({ quiet = false } = {}) {
  clearTimeout(state.refreshTimer);
  const { name, params } = route();
  const page = PAGES[name];
  const renderId = ++state.renderCount;
  document.getElementById("page-title").textContent = page.title;
  document.title = `${page.title} · Tomato admin`;
  for (const link of document.querySelectorAll("#nav-links a")) {
    if (link.dataset.page === name) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (!quiet) pageRoot.replaceChildren(...skeleton(3));
  try {
    const module = await page.load();
    const content = await module.render({ windowMinutes: state.windowMinutes, params, navigate, refresh: render });
    // A slower earlier render must not overwrite the page the user has since moved to.
    if (renderId !== state.renderCount) return;
    pageRoot.replaceChildren(...[content].flat());
    if (page.refreshEveryMs) state.refreshTimer = setTimeout(refreshQuietly, page.refreshEveryMs, page.refreshEveryMs);
  } catch (error) {
    // A failed background refresh keeps the numbers already on screen.
    if (renderId === state.renderCount && error.status !== 401 && !quiet) {
      pageRoot.replaceChildren(empty("Couldn't load this page", error.message));
    }
  }
}

function refreshQuietly(everyMs) {
  // A hidden tab or the sign-in screen skips the fetch but keeps the schedule.
  if (document.hidden || document.getElementById("app").hidden) state.refreshTimer = setTimeout(refreshQuietly, everyMs, everyMs);
  else render({ quiet: true });
}

function buildChrome() {
  document.getElementById("nav-links").replaceChildren(...Object.entries(PAGES).map(([name, page]) =>
    h("a", { href: `#/${name}`, dataset: { page: name } }, icon(page.icon), page.title)));
  document.getElementById("window-picker").replaceChildren(segmented(WINDOWS, state.windowMinutes, value => {
    state.windowMinutes = value;
    localStorage.setItem(WINDOW_KEY, String(value));
    render();
  }));
  const refresh = document.getElementById("refresh");
  refresh.replaceChildren(icon("refresh", 16));
  refresh.addEventListener("click", render);
  document.getElementById("sign-out").addEventListener("click", async event => {
    event.preventDefault();
    await api("/api/admin/logout", { method: "POST" }).catch(() => null);
    showLogin();
  });
}

function showLogin() {
  document.getElementById("app").hidden = true;
  document.getElementById("login").hidden = false;
  document.getElementById("password").focus();
}

function showApp() {
  document.getElementById("login").hidden = true;
  document.getElementById("app").hidden = false;
  render();
}

document.getElementById("login-form").addEventListener("submit", async event => {
  event.preventDefault();
  const password = document.getElementById("password");
  const button = document.getElementById("login-button");
  const errorLine = document.getElementById("login-error");
  button.disabled = true;
  errorLine.textContent = "";
  try {
    await api("/api/admin/login", { method: "POST", body: { password: password.value } });
    password.value = "";
    showApp();
  } catch (error) {
    errorLine.textContent = error.status === 404 ? "The admin console is off: set ADMIN_PASSWORD in .env." : error.message;
  } finally {
    button.disabled = false;
  }
});

window.addEventListener("admin:signed-out", () => {
  // Only a session that ends while the console is open deserves a note; the first check at load is silent.
  if (document.getElementById("app").hidden) return;
  showLogin();
  toast("Your session ended. Please sign in again.");
});
window.addEventListener("hashchange", render);
buildChrome();
api("/api/admin/session").then(showApp, showLogin);
