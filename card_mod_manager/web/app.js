import { icon } from "/web/icons.js";
import { createFocusTrap, initEditorialScroll } from "/web/editorial.js";
import { initI18n, setActiveLanguagePref, t, translateShellDom } from "/web/i18n/index.js";
import { renderImportView, handleImportDrop } from "/web/views/import.js";
import { renderGalleryView } from "/web/views/gallery.js";
import { renderOrganizeView } from "/web/views/organize.js";
import { renderMissingView } from "/web/views/missing.js";
import { renderPluginsView } from "/web/views/plugins.js";
import { renderConvertView } from "/web/views/convert.js";
import { renderBackupsView } from "/web/views/backups.js";
import { renderSettingsView } from "/web/views/settings.js";

const VIEW_DEF = {
  import: { num: "01", render: renderImportView },
  gallery: { num: "02", render: renderGalleryView },
  organize: { num: "03", render: renderOrganizeView },
  missing: { num: "04", render: renderMissingView },
  plugins: { num: "05", render: renderPluginsView },
  convert: { num: "06", render: renderConvertView },
  backups: { num: "07", render: renderBackupsView },
  settings: { num: "08", render: renderSettingsView },
};

function getViewMeta(name) {
  const def = VIEW_DEF[name];
  if (!def) return null;
  return {
    num: def.num,
    eyebrow: t(`view.${name}.eyebrow`),
    title: t(`view.${name}.title`),
    sub: t(`view.${name}.sub`),
    render: def.render,
  };
}

const VIEW_ORDER = ["import", "gallery", "organize", "missing", "plugins", "convert", "backups"];

export const state = {
  view: "import",
  config: null,
  stats: null,
  systemLanguage: "en",
  pendingMissingQuery: null,
  pendingSettingsTab: null,
  pendingOrganizeTab: null,
  pendingDedupStrategy: null,
  pendingOrganizeAutoScan: false,
};

let editorialScroll = null;
let drawerTrap = null;
let modalTrap = null;
let drawerKeyHandler = null;
let viewEpoch = 0;
let modalToken = 0;
let drawerToken = 0;

// -------------------- 前端诊断日志采集 --------------------

const clientLogQueue = [];
let clientLogTimer = null;
let clientLogFlushing = false;
let consoleHooked = false;
const origConsoleWarn = console.warn.bind(console);
const origConsoleError = console.error.bind(console);

function isFrontendLogEnabled() {
  return state.config?.debug?.log_frontend_events !== false;
}

export function isDebugEnabled() {
  return Boolean(state.config?.debug?.enabled);
}

async function flushClientLogs() {
  if (clientLogFlushing || clientLogQueue.length === 0) return;
  clientLogFlushing = true;
  const batch = clientLogQueue.splice(0, 40);
  try {
    await fetch("/api/debug/client-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ events: batch }),
    });
  } catch {
    // 绝不因日志上报失败触发递归或打扰用户
  } finally {
    clientLogFlushing = false;
    if (clientLogQueue.length > 0) {
      clientLogTimer = window.setTimeout(flushClientLogs, 1500);
    }
  }
}

export function reportClientLog(level, message, extra = {}) {
  if (!isFrontendLogEnabled()) return;
  const lvl = String(level || "info").toLowerCase();
  if (!isDebugEnabled() && lvl !== "error" && lvl !== "warn" && lvl !== "warning") {
    return;
  }
  const msg = String(message || "").trim();
  if (!msg) return;
  if (clientLogQueue.length >= 120) {
    clientLogQueue.shift();
  }
  clientLogQueue.push({
    level: lvl,
    message: msg.slice(0, 1500),
    view: state.view,
    client_ts: new Date().toISOString(),
    ...extra,
  });
  if (lvl === "error" || clientLogQueue.length >= 15) {
    if (clientLogTimer) { clearTimeout(clientLogTimer); clientLogTimer = null; }
    flushClientLogs();
  } else if (!clientLogTimer) {
    clientLogTimer = window.setTimeout(() => {
      clientLogTimer = null;
      flushClientLogs();
    }, 1200);
  }
}

export function applyDebugSettings(cfg) {
  const d = cfg?.debug || {};
  const enabled = Boolean(d.enabled);
  const pill = document.getElementById("debug-pill");
  if (pill) pill.classList.toggle("hidden", !enabled);

  const wantConsole = enabled && Boolean(d.capture_console);
  if (wantConsole && !consoleHooked) {
    consoleHooked = true;
    console.warn = (...args) => {
      origConsoleWarn(...args);
      const text = args.map((a) => (typeof a === "string" ? a : (() => { try { return JSON.stringify(a); } catch { return String(a); } })())).join(" ");
      reportClientLog("warn", `[console.warn] ${text}`, { kind: "console" });
    };
    console.error = (...args) => {
      origConsoleError(...args);
      const text = args.map((a) => (typeof a === "string" ? a : (() => { try { return JSON.stringify(a); } catch { return String(a); } })())).join(" ");
      reportClientLog("error", `[console.error] ${text}`, { kind: "console" });
    };
  } else if (!wantConsole && consoleHooked) {
    consoleHooked = false;
    console.warn = origConsoleWarn;
    console.error = origConsoleError;
  }
}

function bindGlobalErrorTelemetry() {
  window.addEventListener("error", (ev) => {
    reportClientLog("error", ev.message || "未捕获前端错误", {
      kind: "window_error",
      source: ev.filename || "",
      line: ev.lineno || "",
      col: ev.colno || "",
      stack: ev.error?.stack || "",
    });
  });
  window.addEventListener("unhandledrejection", (ev) => {
    const r = ev.reason;
    const msg = r instanceof Error ? r.message : String(r || "Unhandled Promise Rejection");
    reportClientLog("error", msg, {
      kind: "unhandled_rejection",
      stack: r instanceof Error ? (r.stack || "") : "",
    });
  });
}

export function getViewSession() {
  return { view: state.view, epoch: viewEpoch };
}

export function isViewActive(viewName, epoch = null) {
  if (state.view !== viewName) return false;
  if (epoch !== null && epoch !== undefined && viewEpoch !== epoch) return false;
  return true;
}

export function isModalActive(token) {
  const bd = document.getElementById("modal-backdrop");
  return Boolean(token && token === modalToken && bd && !bd.classList.contains("hidden"));
}

export function isDrawerActive(token) {
  const dr = document.getElementById("drawer");
  return Boolean(token && token === drawerToken && dr && !dr.classList.contains("hidden"));
}

export async function api(url, opts = {}) {
  let res;
  try {
    res = await fetch(url, opts);
  } catch (netErr) {
    if (!String(url).startsWith("/api/debug/client-log")) {
      reportClientLog("error", `网络请求失败：${opts.method || "GET"} ${url} (${netErr.message})`, {
        kind: "api_network_error",
        url: String(url),
      });
    }
    throw netErr;
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch { data = { message: text }; }
  if (!res.ok) {
    const reqId = res.headers.get("X-Request-ID") || data?.request_id || "";
    const msg = data?.message || data?.detail || `HTTP ${res.status}`;
    if (!String(url).startsWith("/api/debug/client-log")) {
      reportClientLog("error", `API 失败 ${res.status} ${opts.method || "GET"} ${url}: ${msg}`, {
        kind: "api_error",
        url: String(url),
        status: String(res.status),
        detail: { code: data?.code || "", request_id: reqId },
      });
    }
    const err = new Error(msg);
    err.status = res.status;
    err.code = data?.code || "";
    err.requestId = reqId;
    throw err;
  }
  return data;
}

export function escHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function toast(msg, kind = "info") {
  const stack = document.getElementById("toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

export function humanSize(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let v = bytes;
  for (const u of units) {
    if (v < 1024 || u === "GB") return u === "B" ? `${v} B` : `${v.toFixed(1)} ${u}`;
    v /= 1024;
  }
  return `${bytes} B`;
}

const activeJobs = new Map();
const jobRowNodes = new Map();

function createJobRow() {
  const rowEl = document.createElement("div");
  rowEl.className = "job-row";

  const textEl = document.createElement("div");
  textEl.className = "progress-text";

  const dotEl = document.createElement("span");
  dotEl.className = "job-dot";
  dotEl.setAttribute("aria-hidden", "true");

  const labelEl = document.createElement("span");
  labelEl.className = "progress-label";

  const pctEl = document.createElement("span");
  pctEl.className = "progress-pct mono-num";

  textEl.append(dotEl, labelEl, pctEl);

  const railEl = document.createElement("div");
  railEl.className = "job-row-rail";

  const fillEl = document.createElement("div");
  fillEl.className = "job-row-fill";
  railEl.appendChild(fillEl);

  rowEl.append(textEl, railEl);
  return {
    rowEl,
    labelEl,
    pctEl,
    fillEl,
    lastLabel: "",
    lastPct: -1,
    lastScale: "",
  };
}

function renderActiveJobs() {
  const box = document.getElementById("global-progress");
  const listEl = document.getElementById("job-list");
  const railFill = document.getElementById("reading-progress-fill");
  if (!box || !listEl) return;

  if (activeJobs.size === 0) {
    box.classList.add("hidden");
    for (const node of jobRowNodes.values()) {
      node.rowEl.remove();
    }
    jobRowNodes.clear();
    if (railFill) {
      delete railFill.dataset.jobActive;
      editorialScroll?.refresh(false);
    }
    return;
  }

  box.classList.remove("hidden");
  const entries = Array.from(activeJobs.entries());
  const avgRatio = entries.reduce((acc, [, j]) => acc + j.ratio, 0) / entries.length;
  if (railFill) {
    railFill.dataset.jobActive = "1";
    railFill.style.transform = `scaleX(${Math.max(0.03, Math.min(1, avgRatio)).toFixed(4)})`;
  }

  for (const [jobId, node] of jobRowNodes.entries()) {
    if (!activeJobs.has(jobId)) {
      node.rowEl.remove();
      jobRowNodes.delete(jobId);
    }
  }

  for (const [jobId, j] of entries) {
    let node = jobRowNodes.get(jobId);
    if (!node) {
      node = createJobRow();
      jobRowNodes.set(jobId, node);
      listEl.appendChild(node.rowEl);
    }
    if (node.lastLabel !== j.label) {
      node.lastLabel = j.label;
      node.labelEl.textContent = j.label;
      node.labelEl.title = j.label;
    }
    if (node.lastPct !== j.pct) {
      node.lastPct = j.pct;
      node.pctEl.textContent = `${j.pct}%`;
    }
    const scale = Math.max(0.02, Math.min(1, j.ratio)).toFixed(4);
    if (node.lastScale !== scale) {
      node.lastScale = scale;
      node.fillEl.style.transform = `scaleX(${scale})`;
    }
  }
}

export function runJob(jobId, onDone) {
  activeJobs.set(jobId, { label: t("shell.preparing"), pct: 0, ratio: 0 });
  renderActiveJobs();

  function updateUI(j) {
    const cur = j.current || 0;
    const tot = Math.max(j.total || 1, 1);
    const ratio = Math.min(1, Math.max(0, cur / tot));
    const pct = Math.min(100, Math.round(ratio * 100));
    activeJobs.set(jobId, {
      label: j.message || j.title || t("shell.processing"),
      pct,
      ratio,
    });
    renderActiveJobs();
  }

  function removeJob() {
    activeJobs.delete(jobId);
    renderActiveJobs();
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    const es = new EventSource(`/api/jobs/${jobId}/events`);

    async function finishDone() {
      if (settled) return;
      settled = true;
      es.close();
      try {
        const resData = await api(`/api/jobs/${jobId}/result`);
        setTimeout(removeJob, 320);
        if (resData.result?.stats) updateStatsUI(resData.result.stats);
        if (onDone) onDone(resData.result);
        resolve(resData.result);
      } catch (err) {
        removeJob();
        toast(err.message || t("shell.job_result_fail"), "err");
        reject(err);
      }
    }

    function finishErr(msg) {
      if (settled) return;
      settled = true;
      es.close();
      removeJob();
      toast(msg, "err");
      reject(new Error(msg));
    }

    async function pollLoop() {
      while (!settled) {
        try {
          const j = await api(`/api/jobs/${jobId}`);
          updateUI(j);
          if (j.status === "done") {
            await finishDone();
            return;
          }
          if (j.status === "error") {
            finishErr(j.error?.message || j.message || t("shell.job_exec_fail"));
            return;
          }
        } catch (err) {
          finishErr(err.message || t("shell.job_poll_fail"));
          return;
        }
        await new Promise((r) => setTimeout(r, 400));
      }
    }

    es.onmessage = (ev) => {
      const j = JSON.parse(ev.data);
      updateUI(j);
      if (j.status === "done") finishDone();
      else if (j.status === "error") finishErr(j.error?.message || j.message || t("shell.job_exec_fail"));
    };

    es.onerror = () => {
      es.close();
      if (!settled) pollLoop();
    };
  });
}

export function updateStatsUI(stats) {
  if (!stats) return;
  state.stats = stats;
  const el = document.getElementById("index-stats");
  if (!el) return;
  el.textContent = t("shell.index_stats", {
    mods: stats.mods_total,
    chara: stats.chara_f + stats.chara_m,
    coord: stats.coordinate,
  });
}

export async function openShell(action, target, onError = null) {
  if (!target) return false;
  try {
    await api("/api/shell/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, target }),
    });
    return true;
  } catch (e) {
    if (typeof onError === "function") onError(e);
    return false;
  }
}

export async function runApiJob(url, payload = undefined) {
  const opts = { method: "POST" };
  if (payload !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(payload);
  }
  const { job_id } = await api(url, opts);
  return runJob(job_id);
}

export function isSupportedGitHubAsset(asset) {
  if (!asset) return false;
  if (asset.supported === false) return false;
  return /\.(zip|7z|rar|dll)$/i.test(String(asset.name || ""));
}

export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function syncIndex(includeScenes = false) {
  const { epoch } = getViewSession();
  try {
    const res = await runApiJob("/api/index/sync", { include_scenes: includeScenes });
    toast(t("shell.index_done", { mods: res.mods.total, cards: res.cards.total }), "ok");
    const drawerOpen = !document.getElementById("drawer")?.classList.contains("hidden");
    const modalOpen = !document.getElementById("modal-backdrop")?.classList.contains("hidden");
    if (isViewActive("gallery", epoch) && !drawerOpen && !modalOpen) switchView("gallery");
  } catch (e) {
    toast(t("shell.index_fail", { msg: e.message }), "err");
  }
}

export function switchView(name) {
  const meta = getViewMeta(name);
  if (!meta) return;
  const prev = state.view;
  viewEpoch += 1;
  state.view = name;
  reportClientLog("debug", `switchView: ${prev} -> ${name}`, { kind: "nav", detail: { from: prev, to: name, epoch: viewEpoch } });
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  const settingsBtn = document.getElementById("btn-open-settings");
  if (settingsBtn) settingsBtn.classList.toggle("active", name === "settings");
  const container = document.getElementById("view-container");
  container.innerHTML = "";
  meta.render(container, meta);
  editorialScroll?.refresh(true);
}

export function navigateToMissing(guid) {
  state.pendingMissingQuery = guid || "";
  switchView("missing");
}

export function openDrawer(html, opts = {}) {
  const { wide = false, onKeydown = null } = opts;
  const bd = document.getElementById("drawer-backdrop");
  const dr = document.getElementById("drawer");
  if (drawerTrap) { drawerTrap.deactivate(); drawerTrap = null; }
  drawerToken += 1;
  dr.classList.toggle("drawer-wide", Boolean(wide));
  dr.innerHTML = html;
  bd.classList.remove("hidden");
  dr.classList.remove("hidden");
  bd.onclick = () => closeDrawer();
  drawerKeyHandler = onKeydown;
  drawerTrap = createFocusTrap(dr);
  drawerTrap.activate();
  return drawerToken;
}

export function closeDrawer(expectedToken = null) {
  if (typeof expectedToken === "number" && expectedToken !== drawerToken) return;
  const bd = document.getElementById("drawer-backdrop");
  const dr = document.getElementById("drawer");
  if (dr.classList.contains("hidden")) return;
  drawerToken += 1;
  bd.classList.add("hidden");
  dr.classList.add("hidden");
  drawerKeyHandler = null;
  if (drawerTrap) { drawerTrap.deactivate(); drawerTrap = null; }
}

export function openModal(html) {
  const bd = document.getElementById("modal-backdrop");
  const mc = document.getElementById("modal-card");
  if (modalTrap) { modalTrap.deactivate(); modalTrap = null; }
  modalToken += 1;
  mc.innerHTML = html;
  bd.classList.remove("hidden");
  bd.onclick = (e) => { if (e.target === bd) closeModal(); };
  modalTrap = createFocusTrap(mc);
  modalTrap.activate();
  reportClientLog("debug", `打开模态窗 (token=${modalToken})`, { kind: "modal_open" });
  return modalToken;
}

export function closeModal(expectedToken = null) {
  if (typeof expectedToken === "number" && expectedToken !== modalToken) return;
  const bd = document.getElementById("modal-backdrop");
  if (bd.classList.contains("hidden")) return;
  const closedTok = modalToken;
  modalToken += 1;
  bd.classList.add("hidden");
  if (modalTrap) { modalTrap.deactivate(); modalTrap = null; }
  reportClientLog("debug", `关闭模态窗 (token=${closedTok})`, { kind: "modal_close" });
}

export function refreshShellTexts() {
  translateShellDom();
  const curTheme = document.documentElement.getAttribute("data-theme") || "light";
  const lblEl = document.getElementById("theme-label");
  if (lblEl) lblEl.textContent = curTheme === "dark" ? t("shell.theme_light") : t("shell.theme_dark");
  if (state.stats) updateStatsUI(state.stats);
}

export function setLanguage(pref, persistBackend = false, rerenderCurrent = true) {
  setActiveLanguagePref(pref);
  refreshShellTexts();
  if (persistBackend && state.config) {
    state.config = {
      ...state.config,
      ui: { ...(state.config.ui || {}), language: pref },
    };
    api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.config),
    }).catch(() => {});
  }
  if (rerenderCurrent && state.view) {
    switchView(state.view);
  }
}

export function setTheme(theme, persistBackend = false) {
  const normalized = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", normalized);
  const icoEl = document.getElementById("theme-ico");
  const lblEl = document.getElementById("theme-label");
  if (icoEl) icoEl.innerHTML = icon(normalized === "dark" ? "sun" : "moon");
  if (lblEl) lblEl.textContent = normalized === "dark" ? t("shell.theme_light") : t("shell.theme_dark");
  localStorage.setItem("cmm_theme_v2", normalized);

  if (persistBackend && state.config) {
    state.config = {
      ...state.config,
      ui: { ...(state.config.ui || {}), theme: normalized },
    };
    api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.config),
    }).catch(() => {});
  }
}

function hydrateShellIcons() {
  document.querySelectorAll("[data-ico]").forEach((el) => {
    el.innerHTML = icon(el.dataset.ico);
  });
}

function bindGlobalShortcuts() {
  document.addEventListener("keydown", (e) => {
    const modalOpen = !document.getElementById("modal-backdrop").classList.contains("hidden");
    const drawerOpen = !document.getElementById("drawer").classList.contains("hidden");

    if (e.key === "Escape") {
      if (modalOpen) { e.preventDefault(); closeModal(); return; }
      if (drawerOpen) { e.preventDefault(); closeDrawer(); return; }
    }

    if (drawerOpen && !modalOpen && typeof drawerKeyHandler === "function") {
      drawerKeyHandler(e);
    }

    if (modalOpen) return;

    const target = e.target;
    const isTyping = target instanceof HTMLElement && (
      target.tagName === "INPUT" ||
      target.tagName === "TEXTAREA" ||
      target.tagName === "SELECT" ||
      target.isContentEditable
    );
    if (isTyping || e.ctrlKey || e.metaKey || e.altKey) return;

    if (e.key === "/") {
      const searchEl = document.querySelector("#view-container [data-global-search]");
      if (searchEl instanceof HTMLElement) {
        e.preventDefault();
        e.stopPropagation();
        window.setTimeout(() => searchEl.focus(), 20);
      }
      return;
    }

    const idx = Number(e.key);
    if (idx >= 1 && idx <= VIEW_ORDER.length) {
      e.preventDefault();
      if (drawerOpen) closeDrawer();
      switchView(VIEW_ORDER[idx - 1]);
    }
  });
}

window.__handleNativeDrop = (paths) => {
  if (state.view !== "import") switchView("import");
  handleImportDrop(paths);
};

async function init() {
  bindGlobalErrorTelemetry();
  hydrateShellIcons();
  editorialScroll = initEditorialScroll(
    document.getElementById("view-container"),
    document.getElementById("reading-progress-fill")
  );
  bindGlobalShortcuts();

  const params = new URLSearchParams(window.location.search);
  const qLang = params.get("lang");
  const qTheme = params.get("theme");
  const qView = params.get("view");
  const qTab = params.get("tab");
  const qStrategy = params.get("strategy");
  const qAutoScan = params.get("autoscan") === "1";

  const savedTheme = localStorage.getItem("cmm_theme_v2");
  const boot = await api("/api/bootstrap");
  state.config = boot.config;
  state.systemLanguage = boot.system_language || "en";
  const langPref = ["zh-CN", "zh-TW", "en", "ja"].includes(qLang) ? qLang : (boot.config?.ui?.language || "auto");
  initI18n(langPref, state.systemLanguage);
  refreshShellTexts();
  applyDebugSettings(boot.config);
  updateStatsUI(boot.stats);
  const themePref = (qTheme === "light" || qTheme === "dark") ? qTheme : (savedTheme || boot.config?.ui?.theme || "light");
  if (qTheme === "light" || qTheme === "dark") {
    document.documentElement.setAttribute("data-theme", qTheme);
  }
  setTheme(themePref, false);

  document.querySelectorAll(".nav-item").forEach((b) => {
    b.onclick = () => switchView(b.dataset.view);
  });
  document.getElementById("index-pill").onclick = () => syncIndex(false);
  document.getElementById("btn-open-settings").onclick = () => switchView("settings");
  const debugPill = document.getElementById("debug-pill");
  if (debugPill) {
    debugPill.onclick = () => {
      state.pendingSettingsTab = "debug";
      switchView("settings");
    };
  }
  document.getElementById("btn-theme").onclick = () => {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    setTheme(cur === "dark" ? "light" : "dark", true);
  };

  if (boot.startup_cleanup?.deleted?.length) {
    toast(
      t("shell.startup_cleanup", {
        count: boot.startup_cleanup.deleted.length,
        size: humanSize(boot.startup_cleanup.freed_bytes || 0),
      }),
      "info"
    );
  }

  if (qView === "organize" && ["organize", "dedup", "rename"].includes(qTab)) {
    state.pendingOrganizeTab = qTab;
  }
  if (["content_hash", "guid_conflict", "shader_conflict"].includes(qStrategy)) {
    state.pendingDedupStrategy = qStrategy;
  }
  if (qAutoScan) {
    state.pendingOrganizeAutoScan = true;
  }
  const initialView = (qView && VIEW_DEF[qView]) ? qView : "import";
  switchView(initialView);
  if ((boot.stats?.mods_total || 0) === 0 && (boot.stats?.chara_f || 0) === 0 && !qView) {
    syncIndex(false);
  }
}

init().catch((e) => toast(t("shell.init_fail", { msg: e.message }), "err"));
