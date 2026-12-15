import { icon } from "/web/icons.js";
import { createFocusTrap, initEditorialScroll } from "/web/editorial.js";
import { renderImportView, handleImportDrop } from "/web/views/import.js";
import { renderGalleryView } from "/web/views/gallery.js";
import { renderOrganizeView } from "/web/views/organize.js";
import { renderMissingView } from "/web/views/missing.js";
import { renderConvertView } from "/web/views/convert.js";
import { openSettingsModal } from "/web/views/settings.js";

const VIEW_META = {
  import: {
    num: "01",
    eyebrow: "SMART INGESTION",
    title: "一键智能导入",
    sub: "拖入压缩包、文件夹或散落角色卡 / 服装卡 / zipmod，自动识别归属并查重入库。",
    render: renderImportView,
  },
  gallery: {
    num: "02",
    eyebrow: "ARCHIVE GALLERY",
    title: "卡片画廊",
    sub: "无遮挡画册装帧浏览角色卡、服装卡与场景卡，点击打开双栏依赖诊断。",
    render: renderGalleryView,
  },
  organize: {
    num: "03",
    eyebrow: "CURATION & DEDUP",
    title: "整理与去重",
    sub: "按作者安全归档（zipmod 同库强制 move）及重复 / GUID 冲突安全隔离。",
    render: renderOrganizeView,
  },
  missing: {
    num: "04",
    eyebrow: "DEPENDENCY AUDIT",
    title: "缺失 Mod 诊断",
    sub: "离线秒扫全库依赖状态，支持纯 KK 兼容修复、自定义来源与按需联网补齐。",
    render: renderMissingView,
  },
  convert: {
    num: "05",
    eyebrow: "COMPATIBILITY LAB",
    title: "KK ↔ KKS 兼容与转换",
    sub: "纯 KK zipmod 一键补齐 KKS 兼容标签（先备份），以及角色卡头结构转换。",
    render: renderConvertView,
  },
};

const VIEW_ORDER = ["import", "gallery", "organize", "missing", "convert"];

export const state = {
  view: "import",
  config: null,
  stats: null,
  pendingMissingQuery: null,
};

let editorialScroll = null;
let drawerTrap = null;
let modalTrap = null;
let drawerKeyHandler = null;

export async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch { data = { message: text }; }
  if (!res.ok) {
    throw new Error(data?.message || data?.detail || `HTTP ${res.status}`);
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
  activeJobs.set(jobId, { label: "正在准备…", pct: 0, ratio: 0 });
  renderActiveJobs();

  function updateUI(j) {
    const cur = j.current || 0;
    const tot = Math.max(j.total || 1, 1);
    const ratio = Math.min(1, Math.max(0, cur / tot));
    const pct = Math.min(100, Math.round(ratio * 100));
    activeJobs.set(jobId, {
      label: j.message || j.title || "处理中…",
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
        toast(err.message || "拉取任务结果失败", "err");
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
            finishErr(j.error?.message || j.message || "任务执行失败");
            return;
          }
        } catch (err) {
          finishErr(err.message || "进度查询失败");
          return;
        }
        await new Promise((r) => setTimeout(r, 400));
      }
    }

    es.onmessage = (ev) => {
      const j = JSON.parse(ev.data);
      updateUI(j);
      if (j.status === "done") finishDone();
      else if (j.status === "error") finishErr(j.error?.message || j.message || "任务执行失败");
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
  el.textContent = `${stats.mods_total} Mod · ${stats.chara_f + stats.chara_m} 人 · ${stats.coordinate} 服装`;
}

export async function syncIndex(includeScenes = false) {
  try {
    const { job_id } = await api("/api/index/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ include_scenes: includeScenes }),
    });
    const res = await runJob(job_id);
    toast(`索引同步完成：Mod ${res.mods.total}，卡片 ${res.cards.total}`, "ok");
    if (state.view === "gallery") switchView("gallery");
  } catch (e) {
    toast(`索引同步失败：${e.message}`, "err");
  }
}

export function switchView(name) {
  if (!VIEW_META[name]) return;
  state.view = name;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  const meta = VIEW_META[name];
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
  dr.classList.toggle("drawer-wide", Boolean(wide));
  dr.innerHTML = html;
  bd.classList.remove("hidden");
  dr.classList.remove("hidden");
  bd.onclick = closeDrawer;
  drawerKeyHandler = onKeydown;
  drawerTrap = createFocusTrap(dr);
  drawerTrap.activate();
}

export function closeDrawer() {
  const bd = document.getElementById("drawer-backdrop");
  const dr = document.getElementById("drawer");
  if (dr.classList.contains("hidden")) return;
  bd.classList.add("hidden");
  dr.classList.add("hidden");
  drawerKeyHandler = null;
  if (drawerTrap) { drawerTrap.deactivate(); drawerTrap = null; }
}

export function openModal(html) {
  const bd = document.getElementById("modal-backdrop");
  const mc = document.getElementById("modal-card");
  if (modalTrap) { modalTrap.deactivate(); modalTrap = null; }
  mc.innerHTML = html;
  bd.classList.remove("hidden");
  bd.onclick = (e) => { if (e.target === bd) closeModal(); };
  modalTrap = createFocusTrap(mc);
  modalTrap.activate();
}

export function closeModal() {
  const bd = document.getElementById("modal-backdrop");
  if (bd.classList.contains("hidden")) return;
  bd.classList.add("hidden");
  if (modalTrap) { modalTrap.deactivate(); modalTrap = null; }
}

function setTheme(theme, persistBackend = false) {
  const normalized = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", normalized);
  const icoEl = document.getElementById("theme-ico");
  const lblEl = document.getElementById("theme-label");
  if (icoEl) icoEl.innerHTML = icon(normalized === "dark" ? "sun" : "moon");
  if (lblEl) lblEl.textContent = normalized === "dark" ? "暖纸" : "暗房";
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
  hydrateShellIcons();
  editorialScroll = initEditorialScroll(
    document.getElementById("view-container"),
    document.getElementById("reading-progress-fill")
  );
  bindGlobalShortcuts();

  const savedTheme = localStorage.getItem("cmm_theme_v2");
  const boot = await api("/api/bootstrap");
  state.config = boot.config;
  updateStatsUI(boot.stats);
  setTheme(savedTheme || boot.config?.ui?.theme || "light", false);

  document.querySelectorAll(".nav-item").forEach((b) => {
    b.onclick = () => switchView(b.dataset.view);
  });
  document.getElementById("index-pill").onclick = () => syncIndex(false);
  document.getElementById("btn-open-settings").onclick = () => openSettingsModal();
  document.getElementById("btn-theme").onclick = () => {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    setTheme(cur === "dark" ? "light" : "dark", true);
  };

  switchView("import");
  if ((boot.stats?.mods_total || 0) === 0 && (boot.stats?.chara_f || 0) === 0) {
    syncIndex(false);
  }
}

init().catch((e) => toast(`初始化失败：${e.message}`, "err"));
