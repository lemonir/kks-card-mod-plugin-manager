import { api, applyDebugSettings, closeModal, downloadBlob, escHtml, getViewSession, humanSize, isViewActive, openModal, openShell, setLanguage, setTheme, state, toast } from "/web/app.js";
import { copyText, renderChapterHeader } from "/web/editorial.js";
import { getLanguageNativeName, getSystemLanguage, LANGUAGE_OPTIONS, t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

let activeTab = "paths"; // "paths" | "plugins" | "backups" | "general" | "debug" | "danger"
let draft = null;
let savedSnapshot = "";
let pathStatus = {};
let showToken = false;
let aliasError = "";
let debugLogsData = null;
let debugLogsLoading = false;
let debugLogLevel = "ALL";
let debugLogLogger = "";
let debugLogQuery = "";
let debugLogLimit = 200;
let debugFetchSeq = 0;
let settingsFetchSeq = 0;
let langSaveSeq = 0;
let pathValidateSeq = 0;
let pathValidateTimer = null;

function getPathFields() {
  return [
    ["game_root", t("settings.path_game_root"), t("settings.path_game_root_hint")],
    ["chara_female_dir", t("settings.path_chara_f"), ""],
    ["chara_male_dir", t("settings.path_chara_m"), ""],
    ["coordinate_dir", t("settings.path_coord"), ""],
    ["scene_dir", t("settings.path_scene"), ""],
    ["mods_root", t("settings.path_mods_root"), ""],
    ["mods_import_target", t("settings.path_mods_target"), t("settings.path_mods_target_hint")],
    ["bepinex_root", t("settings.path_bep"), ""],
    ["backup_root", t("settings.path_backup"), t("settings.path_backup_hint")],
  ];
}

function getDangerItems() {
  return [
    {
      key: "permanent_delete_backups",
      title: t("settings.dg_perm_title"),
      desc: t("settings.dg_perm_desc"),
      risk: t("settings.dg_perm_risk"),
    },
    {
      key: "allow_plugin_downgrade",
      title: t("settings.dg_downgrade_title"),
      desc: t("settings.dg_downgrade_desc"),
      risk: t("settings.dg_downgrade_risk"),
    },
    {
      key: "skip_game_process_check",
      title: t("settings.dg_proc_title"),
      desc: t("settings.dg_proc_desc"),
      risk: t("settings.dg_proc_risk"),
    },
    {
      key: "skip_pre_update_backup",
      title: t("settings.dg_backup_title"),
      desc: t("settings.dg_backup_desc"),
      risk: t("settings.dg_backup_risk"),
    },
    {
      key: "allow_clean_external_backups",
      title: t("settings.dg_ext_title"),
      desc: t("settings.dg_ext_desc"),
      risk: t("settings.dg_ext_risk"),
    },
  ];
}

function isDirty() {
  if (!draft) return false;
  return JSON.stringify(draft) !== savedSnapshot;
}

function updateStickyStatus(container) {
  const dirty = isDirty();
  const statusEl = container.querySelector("#set-dirty-status");
  const saveBtn = container.querySelector("#set-btn-save");
  const discardBtn = container.querySelector("#set-btn-discard");
  if (statusEl) {
    statusEl.innerHTML = aliasError
      ? `<span class="badge b-red">${icon("error", "ico-sm")} ${escHtml(t("settings.status_json_err"))}</span>`
      : dirty
        ? `<span class="badge b-amber">${escHtml(t("settings.status_dirty"))}</span>`
        : `<span class="badge b-green">${icon("check", "ico-sm")} ${escHtml(t("settings.status_synced"))}</span>`;
  }
  if (saveBtn) saveBtn.disabled = Boolean(aliasError) || !dirty;
  if (discardBtn) discardBtn.disabled = !dirty;
}

function renderPathDot(key) {
  const info = pathStatus[key];
  const rawVal = (draft?.paths?.[key] || "").trim();
  if (!rawVal) {
    if (key === "bepinex_root") {
      const gr = (draft?.paths?.game_root || "").trim();
      if (!gr) {
        return `<span class="path-status-dot is-unset">${escHtml(t("settings.path_unset"))}</span>`;
      }
      if (!info || !info.derived || (pathStatus?.game_root?.path || "").trim() !== gr) {
        return `<span class="path-status-dot is-unset">${escHtml(t("settings.path_pending"))}</span>`;
      }
    } else {
      return `<span class="path-status-dot is-unset">${escHtml(t("settings.path_unset"))}</span>`;
    }
  } else if (!info || info.derived || (info.path || "").trim() !== rawVal) {
    return `<span class="path-status-dot is-unset">${escHtml(t("settings.path_pending"))}</span>`;
  }
  if (info.is_dir) {
    return `<span class="path-status-dot is-ok">${icon("check", "ico-sm")} ${escHtml(info.derived ? t("settings.path_derived_ok") : t("settings.path_ok"))}</span>`;
  }
  return `<span class="path-status-dot is-miss">${icon("warning", "ico-sm")} ${escHtml(info.derived ? t("settings.path_derived_miss") : t("settings.path_miss"))}</span>`;
}

function patchPathDots(container) {
  container.querySelectorAll("[data-path-dot]").forEach((el) => {
    const k = el.dataset.pathDot;
    el.innerHTML = renderPathDot(k);
  });
}

async function validateDraftPaths(container, { showToast = false } = {}) {
  if (pathValidateTimer) {
    clearTimeout(pathValidateTimer);
    pathValidateTimer = null;
  }
  if (!draft) return;
  const seq = ++pathValidateSeq;
  try {
    const res = await api("/api/settings/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths: draft.paths || {} }),
    });
    if (seq !== pathValidateSeq || !draft) return;
    pathStatus = res.path_status || {};
    patchPathDots(container);
    if (showToast) toast(t("settings.path_validated_toast"), "ok");
  } catch (e) {
    if (seq !== pathValidateSeq || !draft) return;
    if (showToast) toast(t("settings.path_validate_fail", { msg: e.message }), "err");
  }
}

function scheduleDraftPathValidation(container, delayMs = 260) {
  if (pathValidateTimer) {
    clearTimeout(pathValidateTimer);
    pathValidateTimer = null;
  }
  pathValidateSeq += 1;
  patchPathDots(container);
  pathValidateTimer = setTimeout(() => {
    pathValidateTimer = null;
    validateDraftPaths(container);
  }, delayMs);
}

function renderTagEditor(idPrefix, label, items, placeholder, hint = "") {
  const list = Array.isArray(items) ? items : [];
  return `
    <div class="setting-row">
      <div class="setting-label">${escHtml(label)}</div>
      ${hint ? `<div class="item-sub">${escHtml(hint)}</div>` : ""}
      <div class="tag-list" data-tag-list="${idPrefix}">
        ${list.length
          ? list.map((val, i) => `
              <span class="tag-chip">
                <span>${escHtml(val)}</span>
                <button type="button" class="tag-chip-rm" data-tag-rm="${idPrefix}" data-tag-idx="${i}" title="${escHtml(t("settings.remove_tag_tip", { val }))}">×</button>
              </span>
            `).join("")
          : `<span class="item-sub">${escHtml(t("common.empty"))}</span>`}
      </div>
      <div class="tag-input-row">
        <input id="tag-inp-${idPrefix}" class="mono-num" placeholder="${escHtml(placeholder)}" />
        <button type="button" class="btn-secondary btn-sm" data-tag-add="${idPrefix}">${icon("plus", "ico-sm")} ${escHtml(t("common.add"))}</button>
      </div>
    </div>
  `;
}

function bindTagEditor(container, idPrefix, getArr, setArr) {
  container.querySelectorAll(`[data-tag-rm="${idPrefix}"]`).forEach((btn) => {
    btn.onclick = () => {
      const idx = Number(btn.dataset.tagIdx);
      const next = [...(getArr() || [])];
      next.splice(idx, 1);
      setArr(next);
      renderSettingsBody(container);
    };
  });
  const addBtn = container.querySelector(`[data-tag-add="${idPrefix}"]`);
  const inp = container.querySelector(`#tag-inp-${idPrefix}`);
  const doAdd = () => {
    const val = (inp?.value || "").trim();
    if (!val) return;
    const cur = [...(getArr() || [])];
    if (!cur.includes(val)) {
      cur.push(val);
      setArr(cur);
    }
    renderSettingsBody(container);
  };
  if (addBtn) addBtn.onclick = doAdd;
  if (inp) inp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); doAdd(); } };
}

function openDangerConfirmModal(container, item) {
  openModal(`
    <h3 style="display:inline-flex;align-items:center;gap:8px;color:var(--st-red)">${icon("alert", "ico-sm")} ${escHtml(t("settings.dg_modal_title"))}</h3>
    <div class="danger-banner" style="margin-bottom:12px">
      <div class="danger-banner-ico">${icon("warning", "ico-lg")}</div>
      <div>
        <div style="font-weight:700;margin-bottom:4px">${escHtml(item.title)}</div>
        <div class="item-sub" style="color:var(--pe-ink-soft)">${escHtml(item.risk)}</div>
      </div>
    </div>
    <p class="item-sub" style="margin-bottom:14px">${escHtml(t("settings.dg_modal_hint"))}</p>
    <div style="display:flex;justify-content:flex-end;gap:8px">
      <button class="btn-ghost" id="dg-cancel" type="button">${escHtml(t("settings.dg_modal_cancel"))}</button>
      <button class="btn-danger" id="dg-confirm" type="button">${icon("alert", "ico-sm")} ${escHtml(t("settings.dg_modal_ok"))}</button>
    </div>
  `);
  document.getElementById("dg-cancel").onclick = closeModal;
  document.getElementById("dg-confirm").onclick = () => {
    draft.danger[item.key] = true;
    closeModal();
    renderSettingsBody(container);
    toast(t("settings.dg_enabled_toast", { title: item.title }), "info");
  };
}

function openResetModal(container) {
  const tabLabel = {
    paths: t("settings.tab_paths"),
    plugins: t("settings.tab_plugins"),
    backups: t("settings.tab_backups"),
    general: t("settings.tab_general"),
    debug: t("settings.tab_debug"),
    danger: t("settings.tab_danger"),
  }[activeTab] || t("common.all");

  openModal(`
    <h3>${escHtml(t("settings.reset_title"))}</h3>
    <p class="item-sub" style="margin-bottom:12px">${escHtml(t("settings.reset_desc"))}</p>
    <div style="display:flex;flex-direction:column;gap:8px;margin-bottom:14px">
      ${activeTab !== "paths" && activeTab !== "general" ? `
        <button class="btn-secondary" id="rst-cur" type="button">${escHtml(t("settings.reset_cur", { tab: tabLabel }))}</button>
      ` : ""}
      <button class="btn-secondary" id="rst-all-keep" type="button">${escHtml(t("settings.reset_keep_paths"))}</button>
      <button class="btn-danger" id="rst-all-full" type="button">${icon("alert", "ico-sm")} ${escHtml(t("settings.reset_all"))}</button>
    </div>
    <div style="display:flex;justify-content:flex-end">
      <button class="btn-ghost" id="rst-cancel" type="button">${escHtml(t("common.cancel"))}</button>
    </div>
  `);
  document.getElementById("rst-cancel").onclick = closeModal;

  async function doReset(section, includePaths = false) {
    closeModal();
    try {
      const saved = await api("/api/settings/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ section, include_paths: includePaths }),
      });
      state.config = saved;
      applyDebugSettings(saved);
      draft = structuredClone(saved);
      savedSnapshot = JSON.stringify(saved);
      aliasError = "";
      setTheme(saved.ui?.theme || "light", false);
      setLanguage(saved.ui?.language || "auto", false, false);
      const v = await api("/api/settings/validate");
      pathStatus = v.path_status || {};
      toast(t("settings.reset_done"), "ok");
      renderSettingsBody(container);
    } catch (e) {
      toast(t("settings.reset_fail", { msg: e.message }), "err");
    }
  }

  const curBtn = document.getElementById("rst-cur");
  if (curBtn) curBtn.onclick = () => doReset(activeTab, false);
  document.getElementById("rst-all-keep").onclick = () => doReset("all", false);
  document.getElementById("rst-all-full").onclick = () => doReset("all", true);
}

function ensureDebugDraft() {
  if (!draft) return {};
  if (!draft.debug || typeof draft.debug !== "object") {
    draft.debug = {
      enabled: false,
      log_level: "INFO",
      log_http_requests: true,
      log_frontend_events: true,
      capture_console: false,
      max_file_mb: 5,
      backup_count: 5,
      sanitize_exports: true,
    };
  }
  return draft.debug;
}

function renderDebugEntriesHtml(entries) {
  if (debugLogsLoading && !entries.length) {
    return `<div class="item-sub" style="padding:18px 0;text-align:center">${escHtml(t("settings.dbg_loading"))}</div>`;
  }
  if (!entries.length) {
    return `<div class="item-sub" style="padding:18px 0;text-align:center">${escHtml(t("settings.dbg_empty"))}</div>`;
  }
  return `
    <div class="log-viewer-list">
      ${entries.map((e) => {
        const hasDetail = Boolean(e.exc || (e.extra && Object.keys(e.extra).length));
        const lvlCls = (e.level === "ERROR" || e.level === "CRITICAL") ? "is-error" : (e.level === "WARNING" ? "is-warn" : "");
        return `
          <div class="log-entry ${lvlCls}">
            <div class="log-entry-head">
              <span class="mono-num log-ts">${escHtml((e.ts || "").replace("T", " "))}</span>
              ${renderLogLevelBadge(e.level)}
              <span class="mono-num log-logger">${escHtml(e.logger || "")}</span>
              ${e.req_id ? `<span class="log-meta-tag mono-num">req=${escHtml(e.req_id)}</span>` : ""}
              ${e.job_id ? `<span class="log-meta-tag mono-num">job=${escHtml(e.job_id)}</span>` : ""}
            </div>
            <div class="log-entry-msg">${escHtml(e.msg || "")}</div>
            ${hasDetail ? `
              <details class="log-entry-details">
                <summary>${escHtml(e.exc ? t("settings.dbg_expand_exc") : t("settings.dbg_expand_ctx"))}</summary>
                ${e.extra ? `<pre class="log-detail-pre">${escHtml(JSON.stringify(e.extra, null, 2))}</pre>` : ""}
                ${e.exc ? `<pre class="log-detail-pre is-exc">${escHtml(e.exc)}</pre>` : ""}
              </details>
            ` : ""}
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function patchDebugLogRegion(container) {
  const region = container?.querySelector("#dbg-log-region");
  if (!region) return false;
  const entries = debugLogsData?.entries || [];
  region.innerHTML = renderDebugEntriesHtml(entries);
  const titleEl = container.querySelector("#dbg-viewer-title");
  if (titleEl) titleEl.textContent = t("settings.dbg_viewer_title", { count: entries.length });
  const refBtn = container.querySelector("#dbg-btn-refresh");
  if (refBtn) refBtn.disabled = debugLogsLoading;
  container.querySelectorAll("[data-dbg-lvl]").forEach((b) => {
    b.classList.toggle("active", b.dataset.dbgLvl === debugLogLevel);
  });
  return true;
}

async function fetchDebugLogs(container, { forceRender = true, epoch = null } = {}) {
  const targetEpoch = epoch ?? getViewSession().epoch;
  const seq = ++debugFetchSeq;
  debugLogsLoading = true;
  if (forceRender && isViewActive("settings", targetEpoch) && activeTab === "debug") {
    if (!patchDebugLogRegion(container)) renderSettingsBody(container);
  }
  try {
    const qs = new URLSearchParams({
      level: debugLogLevel === "ALL" ? "" : debugLogLevel,
      logger: debugLogLogger.trim(),
      q: debugLogQuery.trim(),
      limit: String(debugLogLimit),
    });
    const res = await api(`/api/debug/logs?${qs.toString()}`);
    if (seq === debugFetchSeq) debugLogsData = res;
  } catch (e) {
    toast(t("settings.dbg_read_fail", { msg: e.message }), "err");
  } finally {
    if (seq === debugFetchSeq) debugLogsLoading = false;
    if (seq === debugFetchSeq && isViewActive("settings", targetEpoch) && activeTab === "debug") {
      if (!patchDebugLogRegion(container)) renderSettingsBody(container);
    }
  }
}

function renderLogLevelBadge(lvl) {
  const u = String(lvl || "INFO").toUpperCase();
  if (u === "ERROR" || u === "CRITICAL") return `<span class="badge b-red mono-num">${escHtml(u)}</span>`;
  if (u === "WARNING") return `<span class="badge b-verify mono-num">WARN</span>`;
  if (u === "DEBUG") return `<span class="badge b-cyan mono-num">DEBUG</span>`;
  return `<span class="badge b-muted mono-num">${escHtml(u)}</span>`;
}

function openClearLogsModal(container) {
  const mTok = openModal(`
    <h3 style="display:inline-flex;align-items:center;gap:8px">${icon("trash", "ico-sm")} ${escHtml(t("settings.dbg_clear_title"))}</h3>
    <p class="item-sub" style="margin-bottom:14px">${escHtml(t("settings.dbg_clear_desc"))}</p>
    <div style="display:flex;justify-content:flex-end;gap:8px">
      <button class="btn-ghost" id="dbg-clr-cancel" type="button">${escHtml(t("common.cancel"))}</button>
      <button class="btn-danger" id="dbg-clr-ok" type="button">${icon("trash", "ico-sm")} ${escHtml(t("settings.dbg_clear_ok"))}</button>
    </div>
  `);
  document.getElementById("dbg-clr-cancel").onclick = closeModal;
  document.getElementById("dbg-clr-ok").onclick = async () => {
    const { epoch } = getViewSession();
    closeModal(mTok);
    try {
      const res = await api("/api/debug/clear-logs", { method: "POST" });
      toast(t("settings.dbg_cleared", { count: res.removed_files || 0 }), "ok");
      await fetchDebugLogs(container, { forceRender: true, epoch });
    } catch (e) {
      toast(t("settings.dbg_clear_fail", { msg: e.message }), "err");
    }
  };
}

function openBugMarkdownModal(md) {
  openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">
      <h3 style="margin:0;display:inline-flex;align-items:center;gap:8px">${icon("copy", "ico-sm")} ${escHtml(t("settings.dbg_md_title"))}</h3>
      <button class="btn-ghost btn-sm" id="dbg-md-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
    </div>
    <p class="item-sub" style="margin-bottom:8px">${escHtml(t("settings.dbg_md_desc"))}</p>
    <textarea id="dbg-md-text" class="mono-num" rows="14" style="width:100%;font-size:12px" readonly>${escHtml(md)}</textarea>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
      <button class="btn-primary" id="dbg-md-copy" type="button">${icon("copy", "ico-sm")} ${escHtml(t("settings.dbg_md_copy"))}</button>
    </div>
  `);
  document.getElementById("dbg-md-close").onclick = closeModal;
  document.getElementById("dbg-md-copy").onclick = async () => {
    const ok = await copyText(md);
    if (ok) toast(t("settings.dbg_md_copied"), "ok");
  };
}

function renderTabContent() {
  if (activeTab === "paths") {
    const pathFields = getPathFields();
    return `
      <div class="setting-layout">
        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.path_quick_title"))}</div>
          <div class="item-sub" style="margin-bottom:10px">${escHtml(t("settings.path_quick_desc"))}</div>
          <div class="setting-path-row">
            <input id="set-path-game_root" class="mono-num" value="${escHtml(draft.paths.game_root || "")}" placeholder="${escHtml(t("settings.path_game_ph"))}" />
            <span data-path-dot="game_root">${renderPathDot("game_root")}</span>
            <button class="btn-ghost btn-sm" data-pick-path="game_root" type="button">${icon("folder", "ico-sm")} ${escHtml(t("common.browse"))}</button>
            <button class="btn-primary btn-sm" id="set-btn-derive" type="button">${icon("sparkles", "ico-sm")} ${escHtml(t("settings.path_derive_btn"))}</button>
          </div>
        </div>

        <div class="setting-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px">
            <div class="settings-sec-title" style="margin:0">${escHtml(t("settings.path_all_title"))}</div>
            <button class="btn-ghost btn-sm" id="set-btn-validate" type="button">${icon("refresh", "ico-sm")} ${escHtml(t("settings.path_revalidate"))}</button>
          </div>
          <div style="display:flex;flex-direction:column;gap:11px">
            ${pathFields.filter(([k]) => k !== "game_root").map(([k, label, hint]) => `
              <div class="setting-row">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
                  <span class="setting-label">${escHtml(label)}</span>
                  <span data-path-dot="${k}">${renderPathDot(k)}</span>
                </div>
                <div class="setting-path-row">
                  <input id="set-path-${k}" data-path-key="${k}" class="mono-num" value="${escHtml(draft.paths[k] || "")}" />
                  <button class="btn-ghost btn-sm" data-pick-path="${k}" type="button">${icon("folder", "ico-sm")} ${escHtml(t("common.browse"))}</button>
                  <button class="btn-ghost btn-sm" data-open-path="${k}" type="button">${icon("external", "ico-sm")} ${escHtml(t("common.open"))}</button>
                </div>
                ${hint ? `<div class="item-sub">${escHtml(hint)}</div>` : ""}
              </div>
            `).join("")}
          </div>
        </div>
      </div>
    `;
  }

  if (activeTab === "plugins") {
    const p = draft.plugins;
    return `
      <div class="setting-layout">
        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.pl_net_title"))}</div>
          <div class="editorial-callout" style="margin-bottom:12px">
            ${icon("shield", "ico-sm")} ${escHtml(t("settings.pl_net_callout"))}
          </div>
          <div class="setting-grid">
            <div class="setting-row">
              <label class="setting-label" for="set-gh-token">${escHtml(t("settings.pl_token_label"))}</label>
              <div style="display:flex;gap:6px">
                <input id="set-gh-token" class="mono-num" type="${showToken ? "text" : "password"}" style="flex:1" placeholder="${escHtml(t("settings.pl_token_ph"))}" value="${escHtml(p.github_token || "")}" autocomplete="off" />
                <button class="btn-ghost btn-sm" id="set-toggle-token" type="button" title="${escHtml(showToken ? t("settings.pl_token_hide") : t("settings.pl_token_show"))}">${icon(showToken ? "eye-off" : "eye", "ico-sm")}</button>
              </div>
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-gh-proxy">${escHtml(t("settings.pl_proxy_label"))}</label>
              <input id="set-gh-proxy" class="mono-num" placeholder="${escHtml(t("settings.pl_proxy_ph"))}" value="${escHtml(p.http_proxy || "")}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-pl-req-to">${escHtml(t("settings.pl_req_to"))}</label>
              <input id="set-pl-req-to" class="mono-num" type="number" min="5" value="${p.request_timeout || 20}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-pl-dl-to">${escHtml(t("settings.pl_dl_to"))}</label>
              <input id="set-pl-dl-to" class="mono-num" type="number" min="15" value="${p.download_timeout || 180}" />
            </div>
          </div>
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;margin-top:12px;cursor:pointer">
            <input type="checkbox" id="set-pl-pre" ${p.include_prerelease ? "checked" : ""} />
            <span>${escHtml(t("settings.pl_prerelease"))}</span>
          </label>
        </div>

        <div class="setting-card" style="display:flex;flex-direction:column;gap:16px">
          <div class="settings-sec-title" style="margin:0">${escHtml(t("settings.pl_rules_title"))}</div>
          ${renderTagEditor("pref-kw", t("settings.pl_pref_kw"), p.preferred_asset_keywords, t("settings.pl_pref_kw_ph"))}
          ${renderTagEditor("excl-kw", t("settings.pl_excl_kw"), p.exclude_asset_keywords, t("settings.pl_excl_kw_ph"))}
          ${renderTagEditor("bep-excl", t("settings.pl_bep_excl"), p.bepinex_backup_excludes, t("settings.pl_bep_excl_ph"), t("settings.pl_bep_excl_hint"))}
          ${renderTagEditor("game-proc", t("settings.pl_game_proc"), p.game_processes, t("settings.pl_game_proc_ph"))}
        </div>
      </div>
    `;
  }

  if (activeTab === "backups") {
    const b = draft.backups;
    const presets = [7, 14, 30, 90, 0];
    return `
      <div class="setting-layout">
        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.bk_title"))}</div>
          <div class="editorial-callout" style="margin-bottom:14px">
            ${icon("shield", "ico-sm")} ${escHtml(t("settings.bk_callout"))}
          </div>
          <div style="display:flex;flex-direction:column;gap:10px;margin-bottom:14px">
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer">
              <input type="checkbox" id="set-bk-auto" ${b.auto_cleanup_enabled ? "checked" : ""} />
              <span>${escHtml(t("settings.bk_auto"))}</span>
            </label>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer">
              <input type="checkbox" id="set-bk-startup" ${b.auto_cleanup_on_startup ? "checked" : ""} />
              <span>${escHtml(t("settings.bk_startup"))}</span>
            </label>
          </div>
          <div class="setting-row">
            <label class="setting-label" for="set-bk-days">${escHtml(t("settings.bk_days_label"))}</label>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <input id="set-bk-days" class="mono-num" type="number" min="0" style="width:120px" value="${b.retention_days ?? 30}" />
              ${presets.map((d) => `
                <button type="button" class="pill ${Number(b.retention_days) === d ? "active" : ""}" data-ret-preset="${d}">
                  ${escHtml(d === 0 ? t("settings.bk_days_0") : d === 30 ? t("settings.bk_days_30") : t("settings.bk_days_n", { d }))}
                </button>
              `).join("")}
            </div>
          </div>
        </div>
      </div>
    `;
  }

  if (activeTab === "general") {
    const dl = draft.download;
    const au = draft.authors;
    const ui = draft.ui;
    const curLang = ui.language || "auto";
    const osLangName = getLanguageNativeName(getSystemLanguage());
    const sources = Array.isArray(draft.sources) ? draft.sources : [];
    const maxMb = Math.round((dl.max_bytes || 209715200) / (1024 * 1024));
    return `
      <div class="setting-layout">
        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.ui_title"))}</div>

          <div class="setting-row" style="margin-bottom:14px">
            <label class="setting-label" for="set-ui-lang">${escHtml(t("settings.ui_lang_label"))}</label>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <select id="set-ui-lang" style="min-width:260px">
                ${LANGUAGE_OPTIONS.map((opt) => {
                  const lbl = opt.code === "auto"
                    ? t("settings.ui_lang_auto", { osLang: osLangName })
                    : opt.nativeName;
                  return `<option value="${opt.code}" ${curLang === opt.code ? "selected" : ""}>${escHtml(lbl)}</option>`;
                }).join("")}
              </select>
            </div>
            <div class="item-sub" style="margin-top:4px">${escHtml(t("settings.ui_lang_hint"))}</div>
          </div>

          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px">
            <span class="setting-label" style="margin-right:6px">${escHtml(t("settings.ui_theme_label"))}</span>
            <button type="button" class="pill ${ui.theme !== "dark" ? "active" : ""}" data-set-theme="light">${icon("sun", "ico-sm")} ${escHtml(t("settings.ui_theme_light"))}</button>
            <button type="button" class="pill ${ui.theme === "dark" ? "active" : ""}" data-set-theme="dark">${icon("moon", "ico-sm")} ${escHtml(t("settings.ui_theme_dark"))}</button>
          </div>
          <div style="display:flex;gap:18px;flex-wrap:wrap">
            <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer">
              <input type="checkbox" id="set-ui-gal-sc" ${ui.include_scenes_in_gallery ? "checked" : ""} />
              <span>${escHtml(t("settings.ui_gal_scenes"))}</span>
            </label>
            <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer">
              <input type="checkbox" id="set-ui-miss-sc" ${ui.include_scenes_in_missing ? "checked" : ""} />
              <span>${escHtml(t("settings.ui_miss_scenes"))}</span>
            </label>
          </div>
        </div>

        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.dl_title"))}</div>
          <div class="setting-grid" style="margin-bottom:14px">
            <div class="setting-row">
              <label class="setting-label" for="set-dl-deadline">${escHtml(t("settings.dl_deadline"))}</label>
              <input id="set-dl-deadline" class="mono-num" type="number" min="15" value="${dl.deadline || 120}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-dl-timeout">${escHtml(t("settings.dl_timeout"))}</label>
              <input id="set-dl-timeout" class="mono-num" type="number" min="5" value="${dl.timeout || 20}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-dl-maxmb">${escHtml(t("settings.dl_maxmb"))}</label>
              <input id="set-dl-maxmb" class="mono-num" type="number" min="10" value="${maxMb}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-dl-workers">${escHtml(t("settings.dl_workers"))}</label>
              <input id="set-dl-workers" class="mono-num" type="number" min="1" max="12" value="${dl.workers || 4}" />
            </div>
          </div>
          <div style="display:flex;flex-direction:column;gap:10px">
            ${sources.map((src, idx) => `
              <div class="editorial-panel" style="padding:10px 12px">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">
                  <label style="display:inline-flex;align-items:center;gap:6px;font-weight:700;cursor:pointer">
                    <input type="checkbox" data-src-en="${idx}" ${src.enabled ? "checked" : ""} />
                    <span>${escHtml(src.name)}</span>
                    <span class="badge b-muted mono-num">${escHtml(src.type)}</span>
                  </label>
                  <span class="item-sub mono-num">${escHtml(t("settings.dl_src_meta", { ttl: src.cache_ttl_hours || 24, to: src.timeout || 15 }))}</span>
                </div>
                <input class="mono-num" style="width:100%;font-size:12px" data-src-url="${idx}" value="${escHtml(src.base_url || src.index_url || "")}" />
              </div>
            `).join("")}
          </div>
        </div>

        <div class="setting-card" style="display:flex;flex-direction:column;gap:14px">
          <div class="settings-sec-title" style="margin:0">${escHtml(t("settings.au_title"))}</div>
          <div class="setting-grid">
            <div class="setting-row">
              <label class="setting-label" for="set-au-fb">${escHtml(t("settings.au_fb"))}</label>
              <input id="set-au-fb" value="${escHtml(au.fallback_dir || "_未分类")}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-au-len">${escHtml(t("settings.au_len"))}</label>
              <input id="set-au-len" class="mono-num" type="number" min="16" max="180" value="${au.max_author_len || 80}" />
            </div>
          </div>
          ${renderTagEditor("au-inv", t("settings.au_inv"), au.invalid_values, t("settings.au_inv_ph"))}
          <div class="setting-row">
            <label class="setting-label" for="set-au-aliases">${escHtml(t("settings.au_aliases"))}</label>
            <textarea id="set-au-aliases" class="mono-num" rows="5" style="width:100%;font-size:12px">${escHtml(JSON.stringify(au.aliases || {}, null, 2))}</textarea>
            <div id="set-au-aliases-err" class="item-sub ${aliasError ? "" : "hidden"}" style="color:var(--st-red)">${escHtml(aliasError)}</div>
          </div>
        </div>

        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.lock_title"))}</div>
          <div style="display:flex;flex-direction:column;gap:6px;font-size:12.5px;color:var(--pe-ink-soft)">
            <div>${icon("lock", "ico-sm")} ${escHtml(t("settings.lock_overwrite"))}</div>
            <div>${icon("lock", "ico-sm")} ${escHtml(t("settings.lock_move"))}</div>
          </div>
        </div>
      </div>
    `;
  }

  if (activeTab === "debug") {
    const d = ensureDebugDraft();
    const st = debugLogsData?.status || {};
    const counts = debugLogsData?.counts || {};
    const entries = debugLogsData?.entries || [];
    const liveOn = Boolean(state.config?.debug?.enabled);
    const unsavedDebugDiff = JSON.stringify(d) !== JSON.stringify(state.config?.debug || {});

    return `
      <div class="setting-layout">
        <div class="setting-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px">
            <div class="settings-sec-title" style="margin:0">${escHtml(t("settings.dbg_title"))}</div>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              ${liveOn ? `<span class="badge b-cyan mono-num">${escHtml(t("settings.dbg_running"))}</span>` : `<span class="badge b-muted mono-num">${escHtml(t("settings.dbg_cur_lvl", { lvl: st.effective_level || d.log_level || "INFO" }))}</span>`}
              ${st.session_id ? `<span class="badge b-muted mono-num">Session ${escHtml(st.session_id)}</span>` : ""}
              ${st.total_log_bytes != null ? `<span class="badge b-muted mono-num">${escHtml(t("settings.dbg_size", { size: humanSize(st.total_log_bytes) }))}</span>` : ""}
              ${(counts.errors_in_current_file || 0) > 0 ? `<span class="badge b-red mono-num">${escHtml(t("settings.dbg_errs", { count: counts.errors_in_current_file }))}</span>` : ""}
            </div>
          </div>

          <div class="editorial-callout ${d.enabled ? "is-amber" : ""}" style="margin-bottom:14px">
            ${icon("terminal", "ico-sm")} ${escHtml(t("settings.dbg_callout"))}
          </div>

          ${unsavedDebugDiff ? `
            <div class="editorial-callout is-amber" style="margin-bottom:12px">
              ${icon("warning", "ico-sm")} ${escHtml(t("settings.dbg_unsaved"))}
            </div>
          ` : ""}

          <div style="display:flex;flex-direction:column;gap:10px;margin-bottom:14px">
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:13.5px;font-weight:700;cursor:pointer">
              <input type="checkbox" id="set-dbg-enabled" ${d.enabled ? "checked" : ""} />
              <span>${escHtml(t("settings.dbg_enable"))}</span>
            </label>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer">
              <input type="checkbox" id="set-dbg-http" ${d.log_http_requests !== false ? "checked" : ""} />
              <span>${escHtml(t("settings.dbg_http"))}</span>
            </label>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer">
              <input type="checkbox" id="set-dbg-fe" ${d.log_frontend_events !== false ? "checked" : ""} />
              <span>${escHtml(t("settings.dbg_fe"))}</span>
            </label>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer">
              <input type="checkbox" id="set-dbg-console" ${d.capture_console ? "checked" : ""} />
              <span>${escHtml(t("settings.dbg_console"))}</span>
            </label>
            <label style="display:inline-flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer">
              <input type="checkbox" id="set-dbg-san" ${d.sanitize_exports !== false ? "checked" : ""} />
              <span>${escHtml(t("settings.dbg_sanitize"))}</span>
            </label>
          </div>

          <div class="setting-grid">
            <div class="setting-row">
              <label class="setting-label" for="set-dbg-level">${escHtml(t("settings.dbg_level"))}</label>
              <select id="set-dbg-level" class="mono-num" ${d.enabled ? "disabled" : ""}>
                ${["DEBUG", "INFO", "WARNING", "ERROR"].map((lv) => `<option value="${lv}" ${(d.log_level || "INFO") === lv ? "selected" : ""}>${lv}</option>`).join("")}
              </select>
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-dbg-maxmb">${escHtml(t("settings.dbg_maxmb"))}</label>
              <input id="set-dbg-maxmb" class="mono-num" type="number" min="1" max="50" value="${d.max_file_mb ?? 5}" />
            </div>
            <div class="setting-row">
              <label class="setting-label" for="set-dbg-bkcnt">${escHtml(t("settings.dbg_bkcnt"))}</label>
              <input id="set-dbg-bkcnt" class="mono-num" type="number" min="1" max="20" value="${d.backup_count ?? 5}" />
            </div>
          </div>
        </div>

        <div class="setting-card">
          <div class="settings-sec-title">${escHtml(t("settings.dbg_tools_title"))}</div>
          <div class="item-sub" style="margin-bottom:10px">${escHtml(t("settings.dbg_tools_desc"))}</div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <button class="btn-primary btn-sm" id="dbg-btn-bundle" type="button">${icon("download", "ico-sm")} ${escHtml(t("settings.dbg_btn_bundle"))}</button>
            <button class="btn-secondary btn-sm" id="dbg-btn-md" type="button">${icon("copy", "ico-sm")} ${escHtml(t("settings.dbg_btn_md"))}</button>
            <button class="btn-ghost btn-sm" id="dbg-btn-open-dir" type="button">${icon("folder", "ico-sm")} ${escHtml(t("settings.dbg_btn_open"))}</button>
            <button class="btn-ghost btn-sm" id="dbg-btn-clear" type="button">${icon("trash", "ico-sm")} ${escHtml(t("settings.dbg_btn_clear"))}</button>
          </div>
          ${st.logs_dir ? `<div class="item-sub mono-num" style="margin-top:8px">${escHtml(t("settings.dbg_logs_dir"))}<code>${escHtml(st.logs_dir)}</code></div>` : ""}
        </div>

        <div class="setting-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px">
            <div class="settings-sec-title" id="dbg-viewer-title" style="margin:0">${escHtml(t("settings.dbg_viewer_title", { count: entries.length }))}</div>
            <button class="btn-ghost btn-sm" id="dbg-btn-refresh" type="button" ${debugLogsLoading ? "disabled" : ""}>${icon("refresh", "ico-sm")} ${escHtml(t("settings.dbg_refresh"))}</button>
          </div>

          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:10px">
            ${[["ALL", t("settings.dbg_lvl_all")], ["ERROR", t("settings.dbg_lvl_err")], ["WARNING", t("settings.dbg_lvl_warn")], ["INFO", t("settings.dbg_lvl_info")], ["DEBUG", t("settings.dbg_lvl_dbg")]].map(([lv, lb]) => `
              <button type="button" class="pill ${debugLogLevel === lv ? "active" : ""}" data-dbg-lvl="${lv}">${escHtml(lb)}</button>
            `).join("")}
            <input id="dbg-flt-logger" class="mono-num" style="width:150px" placeholder="${escHtml(t("settings.dbg_logger_ph"))}" value="${escHtml(debugLogLogger)}" />
            <input id="dbg-flt-q" style="flex:1;min-width:160px" placeholder="${escHtml(t("settings.dbg_q_ph"))}" value="${escHtml(debugLogQuery)}" />
            <select id="dbg-flt-limit" class="mono-num" style="width:92px">
              ${[100, 200, 500].map((n) => `<option value="${n}" ${debugLogLimit === n ? "selected" : ""}>${escHtml(t("settings.dbg_limit_n", { n }))}</option>`).join("")}
            </select>
            <button class="btn-secondary btn-sm" id="dbg-btn-search" type="button">${icon("search", "ico-sm")} ${escHtml(t("common.search"))}</button>
          </div>

          <div id="dbg-log-region">${renderDebugEntriesHtml(entries)}</div>
        </div>
      </div>
    `;
  }

  const dangerItems = getDangerItems();
  return `
    <div class="danger-zone">
      <div class="danger-banner">
        <div class="danger-banner-ico">${icon("alert", "ico-lg")}</div>
        <div>
          <div style="font-weight:700;font-size:14px;margin-bottom:4px">${escHtml(t("settings.dg_banner_title"))}</div>
          <div class="item-sub" style="color:var(--pe-ink-soft)">${escHtml(t("settings.dg_banner_desc"))}</div>
        </div>
      </div>
      <div class="danger-list">
        ${dangerItems.map((item) => {
          const enabled = Boolean(draft.danger?.[item.key]);
          return `
            <div class="danger-item ${enabled ? "is-enabled" : ""}">
              <div style="min-width:0">
                <div class="danger-item-title">
                  <span>${escHtml(item.title)}</span>
                  ${enabled ? `<span class="badge b-red">${escHtml(t("settings.dg_on_badge"))}</span>` : `<span class="badge b-green">${escHtml(t("settings.dg_off_badge"))}</span>`}
                </div>
                <div class="danger-item-desc">${escHtml(item.desc)}</div>
              </div>
              <button type="button" class="${enabled ? "btn-secondary" : "btn-danger"} btn-sm" data-danger-toggle="${item.key}" style="flex-shrink:0">
                ${enabled ? escHtml(t("settings.dg_turn_off")) : `${icon("alert", "ico-sm")} ${escHtml(t("settings.dg_turn_on"))}`}
              </button>
            </div>
          `;
        }).join("")}
      </div>
    </div>
  `;
}

function renderSettingsBody(container) {
  const headerHtml = renderChapterHeader({
    num: "08",
    eyebrow: t("view.settings.eyebrow"),
    title: t("view.settings.title"),
    subtitle: t("view.settings.sub"),
  });

  if (!draft) {
    container.innerHTML = `${headerHtml}<div class="empty-state-panel"><div class="empty-state-title">${escHtml(t("settings.loading"))}</div></div>`;
    return;
  }

  const dangerItems = getDangerItems();
  const dangerOnCount = dangerItems.filter((it) => draft.danger?.[it.key]).length;

  container.innerHTML = `
    ${headerHtml}
    <div class="sticky-toolbar">
      <div class="ed-tabs">
        <button class="ed-tab ${activeTab === "paths" ? "active" : ""}" data-stab="paths" type="button">${icon("folder", "ico-sm")} ${escHtml(t("settings.tab_paths"))}</button>
        <button class="ed-tab ${activeTab === "plugins" ? "active" : ""}" data-stab="plugins" type="button">${icon("puzzle", "ico-sm")} ${escHtml(t("settings.tab_plugins"))}</button>
        <button class="ed-tab ${activeTab === "backups" ? "active" : ""}" data-stab="backups" type="button">${icon("history", "ico-sm")} ${escHtml(t("settings.tab_backups"))}</button>
        <button class="ed-tab ${activeTab === "general" ? "active" : ""}" data-stab="general" type="button">${icon("sliders", "ico-sm")} ${escHtml(t("settings.tab_general"))}</button>
        <button class="ed-tab ${activeTab === "debug" ? "active" : ""}" data-stab="debug" type="button">${icon("terminal", "ico-sm")} ${escHtml(t("settings.tab_debug"))}${draft.debug?.enabled ? " (DEBUG)" : ""}</button>
        <button class="ed-tab is-danger-tab ${activeTab === "danger" ? "active" : ""}" data-stab="danger" type="button">${icon("alert", "ico-sm")} ${escHtml(t("settings.tab_danger"))}${dangerOnCount ? ` (${dangerOnCount})` : ""}</button>
      </div>
    </div>

    <div id="set-tab-panel">${renderTabContent()}</div>

    <div class="sticky-bar">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <span id="set-dirty-status"></span>
        <button class="btn-ghost btn-sm" id="set-btn-reset" type="button">${escHtml(t("settings.reset_btn"))}</button>
        <button class="btn-ghost btn-sm" id="set-btn-export" type="button">${escHtml(t("settings.export_btn"))}</button>
        <button class="btn-ghost btn-sm" id="set-btn-import" type="button">${escHtml(t("settings.import_btn"))}</button>
        <input type="file" id="set-file-import" accept=".json,application/json" class="hidden" />
      </div>
      <div style="display:flex;align-items:center;gap:8px">
        <button class="btn-ghost" id="set-btn-discard" type="button">${escHtml(t("settings.discard_btn"))}</button>
        <button class="btn-primary" id="set-btn-save" type="button">${icon("check", "ico-sm")} ${escHtml(t("settings.save_btn"))}</button>
      </div>
    </div>
  `;

  updateStickyStatus(container);

  container.querySelectorAll("[data-stab]").forEach((b) => {
    b.onclick = () => {
      activeTab = b.dataset.stab;
      renderSettingsBody(container);
      if (activeTab === "debug") {
        fetchDebugLogs(container, { forceRender: true });
      }
    };
  });

  if (activeTab === "paths") {
    const grInp = document.getElementById("set-path-game_root");
    if (grInp) {
      grInp.oninput = () => {
        draft.paths.game_root = grInp.value.trim();
        updateStickyStatus(container);
        scheduleDraftPathValidation(container);
      };
    }
    container.querySelectorAll("[data-path-key]").forEach((inp) => {
      inp.oninput = () => {
        draft.paths[inp.dataset.pathKey] = inp.value.trim();
        updateStickyStatus(container);
        scheduleDraftPathValidation(container);
      };
    });
    container.querySelectorAll("[data-pick-path]").forEach((btn) => {
      btn.onclick = async () => {
        const k = btn.dataset.pickPath;
        btn.disabled = true;
        try {
          const res = await api("/api/dialog/pick", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kind: "folder", initial_dir: draft.paths[k] || draft.paths.game_root || "" }),
          });
          if (res.busy) { toast(t("common.file_dialog_busy"), "info"); return; }
          if (res.paths?.[0]) {
            draft.paths[k] = res.paths[0];
            renderSettingsBody(container);
            await validateDraftPaths(container);
          }
        } catch (e) {
          toast(t("settings.browse_fail", { msg: e.message }), "err");
        } finally {
          btn.disabled = false;
        }
      };
    });
    container.querySelectorAll("[data-open-path]").forEach((btn) => {
      btn.onclick = () => {
        const k = btn.dataset.openPath;
        const target = draft.paths[k] || pathStatus[k]?.effective_path || "";
        if (!target) { toast(t("settings.path_empty_toast"), "info"); return; }
        api("/api/shell/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "open_dir", target }),
        }).catch((e) => toast(t("common.open_dir_fail", { msg: e.message }), "err"));
      };
    });
    document.getElementById("set-btn-derive").onclick = async () => {
      const gr = (draft.paths.game_root || "").trim();
      if (!gr) { toast(t("settings.path_pick_root_first"), "info"); return; }
      try {
        const res = await api("/api/settings/derive-paths", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ game_root: gr }),
        });
        Object.assign(draft.paths, res.paths || {});
        renderSettingsBody(container);
        await validateDraftPaths(container);
        toast(t("settings.path_derived_toast"), "ok");
      } catch (e) {
        toast(t("settings.path_derive_fail", { msg: e.message }), "err");
      }
    };
    document.getElementById("set-btn-validate").onclick = async () => {
      await validateDraftPaths(container, { showToast: true });
    };
  } else if (activeTab === "plugins") {
    document.getElementById("set-gh-token").oninput = (e) => { draft.plugins.github_token = e.target.value.trim(); updateStickyStatus(container); };
    document.getElementById("set-toggle-token").onclick = () => { showToken = !showToken; renderSettingsBody(container); };
    document.getElementById("set-gh-proxy").oninput = (e) => { draft.plugins.http_proxy = e.target.value.trim(); updateStickyStatus(container); };
    document.getElementById("set-pl-req-to").oninput = (e) => { draft.plugins.request_timeout = Math.max(5, parseInt(e.target.value || "20", 10)); updateStickyStatus(container); };
    document.getElementById("set-pl-dl-to").oninput = (e) => { draft.plugins.download_timeout = Math.max(15, parseInt(e.target.value || "180", 10)); updateStickyStatus(container); };
    document.getElementById("set-pl-pre").onchange = (e) => { draft.plugins.include_prerelease = e.target.checked; updateStickyStatus(container); };

    bindTagEditor(container, "pref-kw", () => draft.plugins.preferred_asset_keywords, (v) => { draft.plugins.preferred_asset_keywords = v; });
    bindTagEditor(container, "excl-kw", () => draft.plugins.exclude_asset_keywords, (v) => { draft.plugins.exclude_asset_keywords = v; });
    bindTagEditor(container, "bep-excl", () => draft.plugins.bepinex_backup_excludes, (v) => { draft.plugins.bepinex_backup_excludes = v; });
    bindTagEditor(container, "game-proc", () => draft.plugins.game_processes, (v) => { draft.plugins.game_processes = v; });
  } else if (activeTab === "backups") {
    document.getElementById("set-bk-auto").onchange = (e) => { draft.backups.auto_cleanup_enabled = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-bk-startup").onchange = (e) => { draft.backups.auto_cleanup_on_startup = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-bk-days").oninput = (e) => { draft.backups.retention_days = Math.max(0, parseInt(e.target.value || "0", 10)); updateStickyStatus(container); };
    container.querySelectorAll("[data-ret-preset]").forEach((b) => {
      b.onclick = () => {
        draft.backups.retention_days = Number(b.dataset.retPreset);
        renderSettingsBody(container);
      };
    });
  } else if (activeTab === "general") {
    const langSel = document.getElementById("set-ui-lang");
    if (langSel) {
      langSel.onchange = async () => {
        const { epoch } = getViewSession();
        const seq = ++langSaveSeq;
        const nextLang = langSel.value || "auto";
        draft.ui.language = nextLang;
        setLanguage(nextLang, false, false);
        renderSettingsBody(container);
        try {
          const base = structuredClone(state.config || JSON.parse(savedSnapshot || "{}"));
          base.ui = { ...(base.ui || {}), language: nextLang };
          const saved = await api("/api/settings", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(base),
          });
          if (seq !== langSaveSeq) return;
          state.config = saved;
          const prevSnap = JSON.parse(savedSnapshot || "{}");
          prevSnap.ui = { ...(prevSnap.ui || {}), language: saved.ui?.language || nextLang };
          savedSnapshot = JSON.stringify(prevSnap);
          if (isViewActive("settings", epoch)) updateStickyStatus(container);
        } catch {
          // 保存失败则保留在草稿中，由底部「保存设置」按钮重试
        }
      };
    }
    container.querySelectorAll("[data-set-theme]").forEach((b) => {
      b.onclick = () => {
        draft.ui.theme = b.dataset.setTheme;
        setTheme(draft.ui.theme, false);
        renderSettingsBody(container);
      };
    });
    document.getElementById("set-ui-gal-sc").onchange = (e) => { draft.ui.include_scenes_in_gallery = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-ui-miss-sc").onchange = (e) => { draft.ui.include_scenes_in_missing = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-dl-deadline").oninput = (e) => { draft.download.deadline = Math.max(15, parseInt(e.target.value || "120", 10)); updateStickyStatus(container); };
    document.getElementById("set-dl-timeout").oninput = (e) => { draft.download.timeout = Math.max(5, parseInt(e.target.value || "20", 10)); updateStickyStatus(container); };
    document.getElementById("set-dl-maxmb").oninput = (e) => { draft.download.max_bytes = Math.max(10, parseInt(e.target.value || "200", 10)) * 1024 * 1024; updateStickyStatus(container); };
    document.getElementById("set-dl-workers").oninput = (e) => { draft.download.workers = Math.min(12, Math.max(1, parseInt(e.target.value || "4", 10))); updateStickyStatus(container); };
    container.querySelectorAll("[data-src-en]").forEach((chk) => {
      chk.onchange = () => {
        const s = draft.sources[Number(chk.dataset.srcEn)];
        if (s) s.enabled = chk.checked;
        updateStickyStatus(container);
      };
    });
    container.querySelectorAll("[data-src-url]").forEach((inp) => {
      inp.oninput = () => {
        const s = draft.sources[Number(inp.dataset.srcUrl)];
        if (!s) return;
        if ("base_url" in s) s.base_url = inp.value.trim();
        else s.index_url = inp.value.trim();
        updateStickyStatus(container);
      };
    });
    document.getElementById("set-au-fb").oninput = (e) => { draft.authors.fallback_dir = e.target.value.trim() || "_未分类"; updateStickyStatus(container); };
    document.getElementById("set-au-len").oninput = (e) => { draft.authors.max_author_len = Math.min(180, Math.max(16, parseInt(e.target.value || "80", 10))); updateStickyStatus(container); };
    bindTagEditor(container, "au-inv", () => draft.authors.invalid_values, (v) => { draft.authors.invalid_values = v; });

    const aliasInp = document.getElementById("set-au-aliases");
    const aliasErrEl = document.getElementById("set-au-aliases-err");
    aliasInp.oninput = () => {
      try {
        const parsed = JSON.parse(aliasInp.value || "{}");
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error(t("settings.au_aliases_obj_err"));
        }
        draft.authors.aliases = parsed;
        aliasError = "";
        aliasErrEl.classList.add("hidden");
        aliasInp.style.borderColor = "";
      } catch (err) {
        aliasError = t("settings.au_aliases_syntax_err", { msg: err.message });
        aliasErrEl.textContent = aliasError;
        aliasErrEl.classList.remove("hidden");
        aliasInp.style.borderColor = "var(--st-red)";
      }
      updateStickyStatus(container);
    };
  } else if (activeTab === "debug") {
    const d = ensureDebugDraft();
    document.getElementById("set-dbg-enabled").onchange = (e) => {
      d.enabled = e.target.checked;
      renderSettingsBody(container);
    };
    document.getElementById("set-dbg-http").onchange = (e) => { d.log_http_requests = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-dbg-fe").onchange = (e) => { d.log_frontend_events = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-dbg-console").onchange = (e) => { d.capture_console = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-dbg-san").onchange = (e) => { d.sanitize_exports = e.target.checked; updateStickyStatus(container); };
    document.getElementById("set-dbg-level").onchange = (e) => { d.log_level = e.target.value; updateStickyStatus(container); };
    document.getElementById("set-dbg-maxmb").oninput = (e) => { d.max_file_mb = Math.min(50, Math.max(1, parseInt(e.target.value || "5", 10))); updateStickyStatus(container); };
    document.getElementById("set-dbg-bkcnt").oninput = (e) => { d.backup_count = Math.min(20, Math.max(1, parseInt(e.target.value || "5", 10))); updateStickyStatus(container); };

    document.getElementById("dbg-btn-refresh").onclick = () => fetchDebugLogs(container, { forceRender: true });
    document.getElementById("dbg-btn-clear").onclick = () => openClearLogsModal(container);
    document.getElementById("dbg-btn-open-dir").onclick = () => {
      const target = debugLogsData?.status?.logs_dir || "";
      if (!target) { toast(t("settings.dbg_no_dir"), "info"); return; }
      openShell("open_dir", target, (e) => toast(t("settings.dbg_open_fail", { msg: e.message }), "err"));
    };
    document.getElementById("dbg-btn-md").onclick = async () => {
      try {
        const res = await api("/api/debug/report-md");
        openBugMarkdownModal(res.markdown || "");
      } catch (e) {
        toast(t("settings.dbg_md_fail", { msg: e.message }), "err");
      }
    };
    document.getElementById("dbg-btn-bundle").onclick = async () => {
      const btn = document.getElementById("dbg-btn-bundle");
      if (btn) btn.disabled = true;
      try {
        const res = await api("/api/debug/bundle-save", { method: "POST" });
        toast(t("settings.dbg_bundle_ok", { name: res.filename, size: humanSize(res.size_bytes) }), "ok");
        if (res.saved_path) openShell("reveal", res.saved_path);
      } catch (e) {
        toast(t("settings.dbg_bundle_fail", { msg: e.message }), "err");
      } finally {
        if (btn && btn.isConnected) btn.disabled = false;
      }
    };

    container.querySelectorAll("[data-dbg-lvl]").forEach((b) => {
      b.onclick = () => {
        debugLogLevel = b.dataset.dbgLvl;
        fetchDebugLogs(container, { forceRender: true });
      };
    });
    const doLogFilter = () => {
      debugLogLogger = document.getElementById("dbg-flt-logger")?.value || "";
      debugLogQuery = document.getElementById("dbg-flt-q")?.value || "";
      debugLogLimit = Number(document.getElementById("dbg-flt-limit")?.value || 200);
      fetchDebugLogs(container, { forceRender: true });
    };
    document.getElementById("dbg-btn-search").onclick = doLogFilter;
    document.getElementById("dbg-flt-limit").onchange = doLogFilter;
    document.getElementById("dbg-flt-logger").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); doLogFilter(); } };
    document.getElementById("dbg-flt-q").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); doLogFilter(); } };
  } else if (activeTab === "danger") {
    container.querySelectorAll("[data-danger-toggle]").forEach((btn) => {
      btn.onclick = () => {
        const key = btn.dataset.dangerToggle;
        const item = dangerItems.find((x) => x.key === key);
        if (!item) return;
        if (draft.danger[key]) {
          draft.danger[key] = false;
          renderSettingsBody(container);
          toast(t("settings.dg_disabled_toast", { title: item.title }), "ok");
        } else {
          openDangerConfirmModal(container, item);
        }
      };
    });
  }

  document.getElementById("set-btn-reset").onclick = () => openResetModal(container);
  document.getElementById("set-btn-export").onclick = () => {
    const exp = structuredClone(draft);
    if (exp.plugins?.github_token) exp.plugins.github_token = "";
    const blob = new Blob([JSON.stringify(exp, null, 2)], { type: "application/json;charset=utf-8" });
    downloadBlob(blob, "kks_studio_desk_config.json");
    toast(t("settings.export_toast"), "ok");
  };
  const fileInp = document.getElementById("set-file-import");
  document.getElementById("set-btn-import").onclick = () => fileInp.click();
  fileInp.onchange = async () => {
    const f = fileInp.files?.[0];
    fileInp.value = "";
    if (!f) return;
    try {
      const parsed = JSON.parse(await f.text());
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error(t("settings.import_obj_err"));
      }
      draft = {
        ...draft,
        ...parsed,
        paths: { ...draft.paths, ...(parsed.paths || {}) },
        plugins: { ...draft.plugins, ...(parsed.plugins || {}) },
        backups: { ...draft.backups, ...(parsed.backups || {}) },
        danger: { ...draft.danger, ...(parsed.danger || {}) },
        authors: { ...draft.authors, ...(parsed.authors || {}) },
        download: { ...draft.download, ...(parsed.download || {}) },
        ui: { ...draft.ui, ...(parsed.ui || {}) },
        debug: { ...ensureDebugDraft(), ...(parsed.debug || {}) },
      };
      aliasError = "";
      renderSettingsBody(container);
      validateDraftPaths(container);
      toast(t("settings.import_loaded"), "info");
    } catch (e) {
      toast(t("settings.import_fail", { msg: e.message }), "err");
    }
  };
  document.getElementById("set-btn-discard").onclick = () => {
    draft = JSON.parse(savedSnapshot);
    aliasError = "";
    setTheme(draft.ui?.theme || "light", false);
    setLanguage(draft.ui?.language || "auto", false, false);
    renderSettingsBody(container);
    validateDraftPaths(container);
    toast(t("settings.discard_toast"), "info");
  };
  document.getElementById("set-btn-save").onclick = async () => {
    if (aliasError) return;
    try {
      const saved = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(draft),
      });
      state.config = saved;
      applyDebugSettings(saved);
      draft = structuredClone(saved);
      savedSnapshot = JSON.stringify(saved);
      setTheme(saved.ui?.theme || "light", false);
      setLanguage(saved.ui?.language || "auto", false, false);
      const v = await api("/api/settings/validate");
      pathStatus = v.path_status || {};
      if (activeTab === "debug") {
        await fetchDebugLogs(container, { forceRender: false });
      }
      renderSettingsBody(container);
      toast(t("settings.saved_toast"), "ok");
    } catch (e) {
      toast(t("common.save_failed", { msg: e.message }), "err");
    }
  };
}

export async function renderSettingsView(container) {
  const { epoch } = getViewSession();
  const seq = ++settingsFetchSeq;
  if (pathValidateTimer) {
    clearTimeout(pathValidateTimer);
    pathValidateTimer = null;
  }
  pathValidateSeq += 1;
  if (state.pendingSettingsTab) {
    activeTab = state.pendingSettingsTab;
    state.pendingSettingsTab = null;
  }
  draft = null;
  aliasError = "";
  renderSettingsBody(container);
  try {
    const [cfg, valRes] = await Promise.all([
      api("/api/settings"),
      api("/api/settings/validate"),
    ]);
    if (seq !== settingsFetchSeq) return;
    state.config = cfg;
    applyDebugSettings(cfg);
    draft = structuredClone(cfg);
    savedSnapshot = JSON.stringify(cfg);
    pathStatus = valRes?.path_status || {};
    if (isViewActive("settings", epoch)) {
      renderSettingsBody(container);
      if (activeTab === "debug") {
        fetchDebugLogs(container, { forceRender: true, epoch });
      }
    }
  } catch (e) {
    toast(t("settings.load_fail", { msg: e.message }), "err");
  }
}
