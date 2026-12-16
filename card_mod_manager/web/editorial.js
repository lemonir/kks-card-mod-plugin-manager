import { t } from "/web/i18n/index.js";

/**
 * 视差杂志排版引擎：单 rAF 滚动视差、阅读进度轨、章节卷首、焦点锁定与公共助手。
 */

export function initEditorialScroll(scrollEl, progressBarEl) {
  let nodes = [];
  let rafId = 0;
  let cachedMaxScroll = 0;
  let metricsDirty = true;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  function update() {
    rafId = 0;
    if (metricsDirty) {
      cachedMaxScroll = Math.max(0, scrollEl.scrollHeight - scrollEl.clientHeight);
      metricsDirty = false;
    }
    const top = scrollEl.scrollTop;
    const ratio = cachedMaxScroll > 0 ? Math.min(1, Math.max(0, top / cachedMaxScroll)) : 0;

    if (progressBarEl && progressBarEl.dataset.jobActive !== "1") {
      progressBarEl.style.transform = `scaleX(${ratio.toFixed(4)})`;
    }

    if (!nodes.length) return;
    const disableParallax = reducedMotion.matches || window.innerWidth < 900;
    for (const el of nodes) {
      if (disableParallax) {
        if (el.style.transform !== "none") el.style.transform = "none";
        continue;
      }
      const rate = parseFloat(el.dataset.parallax || "0.15");
      // 限制最大位移范围，保持卷首水印和封面舞台克制优雅
      const offset = Math.max(-72, Math.min(72, top * rate));
      el.style.transform = `translate3d(0, ${offset.toFixed(1)}px, 0)`;
    }
  }

  function schedule() {
    if (rafId) return;
    rafId = window.requestAnimationFrame(update);
  }

  function onResize() {
    metricsDirty = true;
    schedule();
  }

  scrollEl.addEventListener("scroll", schedule, { passive: true });
  window.addEventListener("resize", onResize, { passive: true });

  return {
    refresh(resetTop = true) {
      if (resetTop) scrollEl.scrollTop = 0;
      nodes = Array.from(scrollEl.querySelectorAll("[data-parallax]")).slice(0, 3);
      metricsDirty = true;
      update();
    },
  };
}

export function renderChapterHeader({ num, eyebrow, title, subtitle, actionsHtml = "" }) {
  return `
    <header class="chapter-header">
      <div class="chapter-watermark" data-parallax="0.16" aria-hidden="true">${num}</div>
      <div class="chapter-bar">
        <span class="chapter-num">${num}</span>
        <span class="chapter-sep" aria-hidden="true">/</span>
        <span class="chapter-eyebrow">${eyebrow}</span>
      </div>
      <div class="chapter-main">
        <div class="chapter-titles">
          <h1 class="chapter-title">${title}</h1>
          <p class="chapter-sub">${subtitle}</p>
        </div>
        ${actionsHtml ? `<div class="chapter-actions">${actionsHtml}</div>` : ""}
      </div>
    </header>
  `;
}

export function getBackupRoot(state) {
  return state?.config?.paths?.backup_root || t("common.backup_root");
}

export async function copyText(text, label = "", toastFn = null) {
  const val = String(text ?? "");
  if (!val) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(val);
    } else {
      throw new Error("clipboard_unavailable");
    }
  } catch {
    const ta = document.createElement("textarea");
    ta.value = val;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  if (toastFn) toastFn(t("common.copied", { label: label || t("common.content") }), "ok");
  return true;
}

const FOCUSABLE_SEL = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(",");

export function createFocusTrap(containerEl) {
  let previousFocus = null;

  function getFocusable() {
    return Array.from(containerEl.querySelectorAll(FOCUSABLE_SEL)).filter(
      (el) => el.offsetParent !== null || el === document.activeElement
    );
  }

  function onKeyDown(e) {
    if (e.key !== "Tab") return;
    const list = getFocusable();
    if (!list.length) {
      e.preventDefault();
      return;
    }
    const first = list[0];
    const last = list[list.length - 1];
    if (e.shiftKey) {
      if (document.activeElement === first || !containerEl.contains(document.activeElement)) {
        e.preventDefault();
        last.focus();
      }
    } else if (document.activeElement === last || !containerEl.contains(document.activeElement)) {
      e.preventDefault();
      first.focus();
    }
  }

  return {
    activate() {
      previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      containerEl.addEventListener("keydown", onKeyDown);
      window.requestAnimationFrame(() => {
        const list = getFocusable();
        if (list.length) list[0].focus();
        else containerEl.focus();
      });
    },
    deactivate() {
      containerEl.removeEventListener("keydown", onKeyDown);
      if (previousFocus && typeof previousFocus.focus === "function" && document.contains(previousFocus)) {
        previousFocus.focus();
      }
      previousFocus = null;
    },
  };
}

let comboMenuEl = null;
let comboActiveInput = null;
let comboActiveItems = [];
let comboActiveIdx = -1;
let comboGlobalsBound = false;

function _escapeComboHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function _highlightMatch(text, query) {
  const safe = _escapeComboHtml(text);
  if (!query) return safe;
  const idx = text.toLowerCase().indexOf(query.toLowerCase());
  if (idx < 0) return safe;
  return (
    _escapeComboHtml(text.slice(0, idx)) +
    `<mark class="ed-combo-hl">${_escapeComboHtml(text.slice(idx, idx + query.length))}</mark>` +
    _escapeComboHtml(text.slice(idx + query.length))
  );
}

function _ensureComboMenu() {
  if (!comboMenuEl) {
    comboMenuEl = document.createElement("div");
    comboMenuEl.className = "ed-combo-menu hidden";
    comboMenuEl.setAttribute("role", "listbox");
    document.body.appendChild(comboMenuEl);
    comboMenuEl.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const opt = e.target.closest(".ed-combo-opt");
      if (!opt || !comboActiveInput) return;
      const idx = Number(opt.dataset.idx);
      const val = comboActiveItems[idx];
      if (typeof val === "string") {
        _applyComboValue(comboActiveInput, val);
      }
    });
  }
  if (!comboGlobalsBound) {
    comboGlobalsBound = true;
    document.addEventListener("mousedown", (e) => {
      if (!comboActiveInput || !comboMenuEl || comboMenuEl.classList.contains("hidden")) return;
      if (e.target === comboActiveInput || comboMenuEl.contains(e.target)) return;
      closeEditorialCombobox();
    });
    window.addEventListener("resize", () => closeEditorialCombobox(), { passive: true });
    window.addEventListener(
      "scroll",
      (e) => {
        if (!comboMenuEl || comboMenuEl.classList.contains("hidden")) return;
        if (e.target === comboMenuEl || comboMenuEl.contains(e.target)) return;
        closeEditorialCombobox();
      },
      { capture: true, passive: true }
    );
  }
  return comboMenuEl;
}

function _applyComboValue(inputEl, val) {
  inputEl.value = val;
  inputEl.dispatchEvent(new Event("input", { bubbles: true }));
  inputEl.dispatchEvent(new Event("change", { bubbles: true }));
  closeEditorialCombobox();
}

export function closeEditorialCombobox() {
  if (comboMenuEl) {
    comboMenuEl.classList.add("hidden");
    comboMenuEl.innerHTML = "";
  }
  comboActiveInput = null;
  comboActiveItems = [];
  comboActiveIdx = -1;
}

function _positionComboMenu(inputEl, menu) {
  // 先完成全部几何读取，再统一写入样式，避免强制同步回流
  const rect = inputEl.getBoundingClientRect();
  const winW = window.innerWidth;
  const winH = window.innerHeight;
  const estNaturalH = Math.min(menu.scrollHeight || 220, 248);

  const width = Math.min(Math.max(rect.width, 200), winW - 16);
  const left = Math.max(8, Math.min(rect.left, winW - width - 8));
  const spaceBelow = winH - rect.bottom - 8;
  const spaceAbove = rect.top - 8;

  let maxH;
  let top;
  if (spaceBelow < 180 && spaceAbove > spaceBelow) {
    maxH = Math.max(120, Math.min(248, spaceAbove - 4));
    const actualH = Math.min(estNaturalH, maxH);
    top = Math.max(8, Math.round(rect.top - actualH - 3));
  } else {
    maxH = Math.max(120, Math.min(248, spaceBelow - 4));
    top = Math.round(rect.bottom + 3);
  }

  menu.style.width = `${Math.round(width)}px`;
  menu.style.left = `${Math.round(left)}px`;
  menu.style.maxHeight = `${maxH}px`;
  menu.style.top = `${top}px`;
}

function _syncComboActiveRow(menu) {
  const opts = menu.querySelectorAll(".ed-combo-opt");
  opts.forEach((el, i) => {
    const isAct = i === comboActiveIdx;
    el.classList.toggle("active", isAct);
    el.setAttribute("aria-selected", isAct ? "true" : "false");
    if (isAct) el.scrollIntoView({ block: "nearest" });
  });
}

function _openComboFor(inputEl, optionsOrFn) {
  const raw = typeof optionsOrFn === "function" ? optionsOrFn() : optionsOrFn;
  const allOpts = Array.from(
    new Set((raw || []).map((x) => String(x || "").trim()).filter(Boolean))
  );
  if (!allOpts.length) {
    closeEditorialCombobox();
    return;
  }

  const query = inputEl.value.trim();
  const ql = query.toLowerCase();
  const prefixMatches = [];
  const subMatches = [];
  for (const opt of allOpts) {
    const ol = opt.toLowerCase();
    if (!ql) {
      prefixMatches.push(opt);
    } else if (ol.startsWith(ql)) {
      prefixMatches.push(opt);
    } else if (ol.includes(ql)) {
      subMatches.push(opt);
    }
  }
  const ranked = [...prefixMatches, ...subMatches];
  const shown = ranked.slice(0, 60);

  const menu = _ensureComboMenu();
  comboActiveInput = inputEl;
  comboActiveItems = shown;
  comboActiveIdx = shown.length ? 0 : -1;

  const headText = ql
    ? `${t("combo.matched", { matched: ranked.length, total: allOpts.length })}${ranked.length > 60 ? t("combo.top60") : ""}`
    : `${t("combo.candidates", { total: allOpts.length })}${allOpts.length > 60 ? t("combo.top60") : ""}`;

  menu.innerHTML = `
    <div class="ed-combo-head">${headText}</div>
    ${
      shown.length
        ? shown
            .map(
              (opt, idx) =>
                `<div class="ed-combo-opt${idx === comboActiveIdx ? " active" : ""}" role="option" aria-selected="${idx === comboActiveIdx ? "true" : "false"}" data-idx="${idx}">${_highlightMatch(opt, query)}</div>`
            )
            .join("")
        : `<div class="ed-combo-empty">${_escapeComboHtml(t("combo.empty_use", { query }))}</div>`
    }
  `;
  menu.classList.remove("hidden");
  _positionComboMenu(inputEl, menu);
}

export function attachEditorialCombobox(inputEl, optionsOrFn) {
  if (!inputEl) return;
  inputEl._edComboOptions = optionsOrFn;
  inputEl.classList.add("ed-combo-input");
  inputEl.setAttribute("autocomplete", "off");
  inputEl.removeAttribute("list");

  if (inputEl.dataset.edComboBound === "1") return;
  inputEl.dataset.edComboBound = "1";

  inputEl.addEventListener("focus", () => _openComboFor(inputEl, inputEl._edComboOptions));
  inputEl.addEventListener("click", () => _openComboFor(inputEl, inputEl._edComboOptions));
  inputEl.addEventListener("input", () => _openComboFor(inputEl, inputEl._edComboOptions));
  inputEl.addEventListener("blur", () => {
    window.setTimeout(() => {
      if (comboActiveInput === inputEl && document.activeElement !== inputEl) {
        closeEditorialCombobox();
      }
    }, 80);
  });
  inputEl.addEventListener("keydown", (e) => {
    const isOpen = comboActiveInput === inputEl && comboMenuEl && !comboMenuEl.classList.contains("hidden");
    if (e.key === "ArrowDown") {
      e.preventDefault();
      e.stopPropagation();
      if (!isOpen) {
        _openComboFor(inputEl, inputEl._edComboOptions);
        return;
      }
      if (comboActiveItems.length) {
        comboActiveIdx = (comboActiveIdx + 1) % comboActiveItems.length;
        _syncComboActiveRow(comboMenuEl);
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      e.stopPropagation();
      if (!isOpen) {
        _openComboFor(inputEl, inputEl._edComboOptions);
        return;
      }
      if (comboActiveItems.length) {
        comboActiveIdx = (comboActiveIdx - 1 + comboActiveItems.length) % comboActiveItems.length;
        _syncComboActiveRow(comboMenuEl);
      }
    } else if (e.key === "Enter" && isOpen && comboActiveIdx >= 0 && comboActiveItems[comboActiveIdx] !== undefined) {
      e.preventDefault();
      e.stopPropagation();
      _applyComboValue(inputEl, comboActiveItems[comboActiveIdx]);
    } else if (e.key === "Escape" && isOpen) {
      e.preventDefault();
      e.stopPropagation();
      closeEditorialCombobox();
    } else if (e.key === "Tab") {
      closeEditorialCombobox();
    }
  });
}
