import { api, closeModal, escHtml, getViewSession, humanSize, isSupportedGitHubAsset, isViewActive, openModal, openShell, runJob, state, switchView, toast } from "/web/app.js";
import { renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

const UNLINKED_KEY = "__unlinked__";

let scanData = null;
let viewMode = "repos"; // "repos" | "flat"
let statusFilter = "all"; // "all" | "update" | "needs_review" | "unlinked" | "disabled"
let queryText = "";
let includeLibs = false;
let isLoading = false;
let expandedRepos = new Set();
let hiddenRepos = new Set();
let repoFilterOpen = true;
let lastDowngradeNotice = null;
let pluginsFetchSeq = 0;
let pluginsSearchTimer = null;

function getRepoSrcBadge(src) {
  if (src === "user") return [t("plugins.src_user"), "b-cyan"];
  if (src === "embedded") return [t("plugins.src_embedded"), "b-kind"];
  if (src === "catalog") return [t("plugins.src_catalog"), "b-muted"];
  return null;
}

function normalizeEnabledFilename(name) {
  return String(name || "").replace(/\.disabled$/i, "").replace(/\.dl_$/i, ".dll");
}

function openUrlExternal(url) {
  openShell("open_url", url, (e) => toast(t("common.open_url_fail", { msg: e.message }), "err"));
}

function revealPath(fullPath) {
  openShell("reveal", fullPath, (e) => toast(t("common.reveal_fail", { msg: e.message }), "err"));
}

async function fetchLocalPlugins(container, { forceRender = true, epoch = null } = {}) {
  const targetEpoch = epoch ?? getViewSession().epoch;
  const seq = ++pluginsFetchSeq;
  isLoading = true;
  if (forceRender && isViewActive("plugins", targetEpoch)) renderPluginsBody(container);
  try {
    const fresh = await api(`/api/plugins?include_libs=${includeLibs ? "true" : "false"}`);
    if (seq === pluginsFetchSeq) scanData = fresh;
  } catch (e) {
    toast(t("plugins.scan_fail", { msg: e.message }), "err");
  } finally {
    if (seq === pluginsFetchSeq) isLoading = false;
    if (seq === pluginsFetchSeq && isViewActive("plugins", targetEpoch)) renderPluginsBody(container);
  }
}

async function runCheckUpdates(container, repoSlugs = null) {
  const { epoch } = getViewSession();
  try {
    const body = repoSlugs ? { repo_slugs: repoSlugs } : {};
    const { job_id } = await api("/api/plugins/check-updates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const res = await runJob(job_id);
    if (res?.scan) {
      if (includeLibs) {
        await fetchLocalPlugins(container, { forceRender: false, epoch });
      } else {
        scanData = res.scan;
      }
    } else {
      await fetchLocalPlugins(container, { forceRender: false, epoch });
    }
    const rl = res?.rate_limit;
    const rlNote = rl && rl.remaining != null ? t("plugins.check_rl", { rem: rl.remaining, lim: rl.limit }) : "";
    const nrNote = res?.needs_review_count ? t("plugins.check_nr", { count: res.needs_review_count }) : "";
    const errNote = res?.errors ? t("plugins.check_err", { count: res.errors }) : "";
    toast(
      t("plugins.check_done", {
        checked: res.checked_count,
        updates: res.updates_available,
        nr: nrNote,
        err: errNote,
        rl: rlNote,
      }),
      res?.errors ? "info" : "ok"
    );
    if (isViewActive("plugins", epoch)) renderPluginsBody(container);
  } catch (e) {
    toast(t("plugins.check_fail", { msg: e.message }), "err");
  }
}

async function handleAckRelease(container, repoSlug, tag) {
  const { epoch } = getViewSession();
  try {
    await api("/api/plugins/ack-release", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo_slug: repoSlug, tag: tag || "" }),
    });
    toast(tag ? t("plugins.ack_done", { slug: repoSlug, tag }) : t("plugins.ack_clear", { slug: repoSlug }), "ok");
    await fetchLocalPlugins(container, { forceRender: false, epoch });
  } catch (e) {
    toast(t("plugins.ack_fail", { msg: e.message }), "err");
  }
}

async function handleToggleDll(container, dll) {
  const { epoch } = getViewSession();
  const nextEnabled = !dll.enabled;
  try {
    await api("/api/plugins/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_path: dll.rel_path, enabled: nextEnabled }),
    });
    const name = dll.display_name || dll.name;
    toast(nextEnabled ? t("plugins.enabled_toast", { name }) : t("plugins.disabled_toast", { name }), "ok");
    await fetchLocalPlugins(container, { forceRender: false, epoch });
  } catch (e) {
    toast(t("plugins.toggle_fail", { msg: e.message }), "err");
  }
}

function openBindRepoModal(container, dll) {
  const canUnbind = dll.repo_source === "user";
  const normFilename = normalizeEnabledFilename(dll.name);
  const mTok = openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">
      <h3 style="margin:0;display:inline-flex;align-items:center;gap:8px">${icon("github", "ico-sm")} ${escHtml(t("plugins.bind_title"))}</h3>
      <button class="btn-ghost btn-sm" id="pl-bind-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
    </div>
    <div class="editorial-panel" style="padding:10px 12px;margin-bottom:12px">
      <div style="font-weight:700">${escHtml(dll.display_name || dll.name)}</div>
      <div class="item-sub mono-num">${escHtml(dll.rel_path)}</div>
      ${dll.embedded_repo_url ? `<div class="item-sub" style="margin-top:4px">${escHtml(t("plugins.bind_embedded", { url: dll.embedded_repo_url }))}</div>` : ""}
    </div>
    <div class="setting-row" style="margin-bottom:10px">
      <label class="setting-label" for="pl-bind-url">${escHtml(t("plugins.bind_url_label"))}</label>
      <input id="pl-bind-url" class="mono-num" style="width:100%" placeholder="${escHtml(t("plugins.bind_url_ph"))}" value="${escHtml(dll.repo_url || "")}" />
    </div>
    <div class="setting-row" style="margin-bottom:12px">
      <span class="setting-label">${escHtml(t("plugins.bind_scope_label"))}</span>
      <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer">
        <input type="radio" name="pl-bind-scope" value="rel_path" checked />
        <span>${escHtml(t("plugins.bind_scope_path", { path: dll.rel_path }))}</span>
      </label>
      <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer">
        <input type="radio" name="pl-bind-scope" value="filename" />
        <span>${escHtml(t("plugins.bind_scope_file", { file: normFilename }))}</span>
      </label>
    </div>
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:14px;padding-top:10px;border-top:1px solid var(--pe-rule)">
      <div>
        ${canUnbind ? `<button class="btn-ghost" id="pl-bind-remove" type="button">${icon("trash", "ico-sm")} ${escHtml(t("plugins.bind_remove"))}</button>` : ""}
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn-ghost" id="pl-bind-cancel" type="button">${escHtml(t("common.cancel"))}</button>
        <button class="btn-primary" id="pl-bind-save" type="button">${icon("check", "ico-sm")} ${escHtml(t("plugins.bind_save"))}</button>
      </div>
    </div>
  `);

  document.getElementById("pl-bind-close").onclick = closeModal;
  document.getElementById("pl-bind-cancel").onclick = closeModal;

  const getScope = () => document.querySelector("input[name='pl-bind-scope']:checked")?.value || "rel_path";
  const getKey = (scope) => (scope === "filename" ? normFilename : dll.rel_path);

  const rmBtn = document.getElementById("pl-bind-remove");
  if (rmBtn) {
    rmBtn.onclick = async () => {
      const { epoch } = getViewSession();
      try {
        await api("/api/plugins/link", {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: dll.rel_path, scope: "rel_path" }),
        });
        await api("/api/plugins/link", {
          method: "DELETE",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: normFilename, scope: "filename" }),
        });
        closeModal(mTok);
        toast(t("plugins.bind_removed_toast"), "ok");
        await fetchLocalPlugins(container, { forceRender: false, epoch });
      } catch (e) {
        toast(t("plugins.bind_remove_fail", { msg: e.message }), "err");
      }
    };
  }

  document.getElementById("pl-bind-save").onclick = async () => {
    const { epoch } = getViewSession();
    const repoUrl = document.getElementById("pl-bind-url").value.trim();
    if (!repoUrl) {
      toast(t("plugins.bind_enter_url"), "err");
      return;
    }
    const scope = getScope();
    try {
      const res = await api("/api/plugins/link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: getKey(scope), repo_url: repoUrl, scope }),
      });
      closeModal(mTok);
      toast(t("plugins.bind_saved_toast", { slug: res.repo_slug }), "ok");
      await fetchLocalPlugins(container, { forceRender: false, epoch });
    } catch (e) {
      toast(t("plugins.bind_save_fail", { msg: e.message }), "err");
    }
  };
}

function openUpdateModal(container, repo) {
  const assets = repo.assets || [];
  const supportedAssets = assets.filter(isSupportedGitHubAsset);
  const defaultAsset = supportedAssets.find((a) => a.recommended) || supportedAssets[0] || null;
  let pickedName = defaultAsset ? defaultAsset.name : "";
  let pickedUrl = defaultAsset ? defaultAsset.url : "";
  const noSupportedAssets = assets.length > 0 && supportedAssets.length === 0;

  const danger = state.config?.danger || {};
  const skipBackup = Boolean(danger.skip_pre_update_backup);
  const allowDowngrade = Boolean(danger.allow_plugin_downgrade);
  const skipProc = Boolean(danger.skip_game_process_check);

  openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">
      <h3 style="margin:0;display:inline-flex;align-items:center;gap:8px">${icon("download", "ico-sm")} ${escHtml(t("plugins.upd_title", { name: repo.repo_name }))}</h3>
      <button class="btn-ghost btn-sm" id="pl-upd-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
    </div>

    <div class="editorial-panel" style="padding:10px 12px;margin-bottom:12px">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <button type="button" class="repo-link-btn" id="pl-upd-open-rel">${icon("github", "ico-sm")} ${escHtml(repo.repo_slug)} ${icon("external", "ico-sm")}</button>
        <div style="display:flex;gap:6px;align-items:center">
          <span class="badge b-muted mono-num">${escHtml(t("plugins.local_ver", { ver: repo.local_version || t("common.unknown") }))}</span>
          <span class="item-sub">→</span>
          <span class="badge b-green mono-num">${escHtml(t("plugins.latest_ver", { ver: repo.latest_tag || repo.latest_version || t("plugins.auto_fetch") }))}</span>
        </div>
      </div>
      ${repo.release_name ? `<div class="item-sub" style="margin-top:4px">${escHtml(repo.release_name)}${repo.published_at ? escHtml(t("plugins.published_at", { date: repo.published_at.slice(0, 10) })) : ""}</div>` : ""}
      ${repo.match_note ? `<div class="item-sub" style="margin-top:4px">${escHtml(t("plugins.match_note", { note: repo.match_note }))}</div>` : ""}
    </div>

    ${repo.body ? `
      <div style="margin-bottom:12px">
        <div class="setting-label" style="margin-bottom:4px">${escHtml(t("plugins.release_notes"))}</div>
        <div class="plugin-release-notes">${escHtml(repo.body)}</div>
      </div>
    ` : ""}

    <div style="margin-bottom:12px">
      <div class="setting-label">${escHtml(t("plugins.pick_asset"))}</div>
      ${assets.length ? `
        <div class="modal-asset-list" id="pl-upd-assets">
          ${assets.map((a, i) => {
            const ok = isSupportedGitHubAsset(a);
            return `
            <label class="modal-asset-row ${pickedName === a.name ? "is-picked" : ""} ${ok ? "" : "is-disabled"}">
              <input type="radio" name="pl-upd-asset" value="${i}" ${pickedName === a.name ? "checked" : ""} ${ok ? "" : "disabled"} />
              <div style="min-width:0;flex:1">
                <span class="mono-num" style="font-weight:600;word-break:break-all">${escHtml(a.name)}</span>
                ${ok && a.recommended ? `<span class="badge b-green" style="margin-left:6px">${escHtml(t("import.gh_rec_kks"))}</span>` : ""}
                ${!ok ? `<span class="badge b-red" style="margin-left:6px">${escHtml(t("import.gh_unsupported_badge"))}</span>` : ""}
              </div>
              <span class="item-sub mono-num" style="white-space:nowrap">${humanSize(a.size)}</span>
            </label>
          `;
          }).join("")}
        </div>
        ${noSupportedAssets ? `
          <div class="editorial-callout is-amber" style="margin-top:8px">
            ${icon("warning", "ico-sm")} ${escHtml(t("plugins.unsupported_all_warn"))}
          </div>
        ` : ""}
      ` : `<div class="item-sub" style="margin-top:4px">${escHtml(t("plugins.no_cached_assets"))}</div>`}
    </div>

    <div class="editorial-callout ${skipBackup ? "is-danger" : ""}" style="margin-bottom:12px">
      <div style="font-weight:600;margin-bottom:4px">${icon(skipBackup ? "alert" : "shield", "ico-sm")} ${escHtml(t("plugins.policy_title"))}</div>
      <div class="item-sub" style="color:var(--pe-ink-soft)">
        • <b>${escHtml(t("plugins.policy_existing_only"))}</b><span id="pl-upd-new-policy">${escHtml(t("plugins.policy_existing_only_desc"))}</span><br/>
        • <b>${escHtml(t("plugins.policy_backup"))}</b>${skipBackup ? `<b style='color:var(--st-red)'>${escHtml(t("plugins.policy_backup_skip"))}</b>` : escHtml(t("plugins.policy_backup_on"))}<br/>
        • <b>${escHtml(t("plugins.policy_cfg"))}</b>${escHtml(t("plugins.policy_cfg_desc"))}<br/>
        • <b>${escHtml(t("plugins.policy_dg"))}</b>${allowDowngrade ? `<b style='color:var(--st-amber)'>${escHtml(t("plugins.policy_dg_off"))}</b>` : escHtml(t("plugins.policy_dg_on"))}<br/>
        • <b>${escHtml(t("plugins.policy_proc"))}</b>${skipProc ? `<b style='color:var(--st-amber)'>${escHtml(t("plugins.policy_proc_off"))}</b>` : escHtml(t("plugins.policy_proc_on"))}
      </div>
    </div>

    <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;margin-bottom:14px;cursor:pointer;color:var(--pe-ink-soft)">
      <input type="checkbox" id="pl-upd-allow-new" />
      <span>${escHtml(t("plugins.opt_install_new"))}</span>
    </label>

    <div style="display:flex;justify-content:flex-end;gap:8px">
      <button class="btn-ghost" id="pl-upd-cancel" type="button">${escHtml(t("common.cancel"))}</button>
      <button class="btn-primary" id="pl-upd-confirm" type="button" ${noSupportedAssets ? "disabled" : ""}>${icon("download", "ico-sm")} ${escHtml(skipBackup ? t("plugins.upd_go_direct") : t("plugins.upd_go_backup"))}</button>
    </div>
  `);

  document.getElementById("pl-upd-close").onclick = closeModal;
  document.getElementById("pl-upd-cancel").onclick = closeModal;
  document.getElementById("pl-upd-open-rel").onclick = () => openUrlExternal(repo.release_url || repo.repo_url);

  const allowNewChk = document.getElementById("pl-upd-allow-new");
  const newPolicySpan = document.getElementById("pl-upd-new-policy");
  if (allowNewChk && newPolicySpan) {
    allowNewChk.onchange = () => {
      newPolicySpan.textContent = allowNewChk.checked
        ? t("plugins.policy_allow_new_on")
        : t("plugins.policy_existing_only_desc");
      newPolicySpan.style.color = allowNewChk.checked ? "var(--st-amber)" : "";
    };
  }

  document.querySelectorAll("input[name='pl-upd-asset']").forEach((rad) => {
    rad.onchange = () => {
      const a = assets[Number(rad.value)];
      if (!a) return;
      pickedName = a.name;
      pickedUrl = a.url;
      document.querySelectorAll("#pl-upd-assets .modal-asset-row").forEach((row, idx) => {
        row.classList.toggle("is-picked", idx === Number(rad.value));
      });
    };
  });

  document.getElementById("pl-upd-confirm").onclick = async () => {
    const { epoch } = getViewSession();
    const installNewFiles = Boolean(document.getElementById("pl-upd-allow-new")?.checked);
    closeModal();
    try {
      const { job_id } = await api("/api/plugins/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          repo_slug: repo.repo_slug,
          asset_name: pickedName || null,
          asset_url: pickedUrl || null,
          install_new_files: installNewFiles,
        }),
      });
      const res = await runJob(job_id);
      const updCnt = res.updated_files?.length || 0;
      const addCnt = res.added_files?.length || 0;
      const skipNewCnt = res.skipped_new_files?.length || 0;
      const skipCnt = res.skipped_downgrades?.length || 0;
      const cfgCnt = res.preserved_configs?.length || 0;

      if (updCnt === 0 && addCnt === 0 && skipNewCnt > 0 && skipCnt === 0) {
        toast(t("plugins.upd_none_matched_toast", { name: repo.repo_name, count: skipNewCnt }), "info");
        if (isViewActive("plugins", epoch)) {
          openModal(`
            <h3>${icon("shield", "ico-sm")} ${escHtml(t("plugins.upd_none_modal_title"))}</h3>
            <p class="item-sub" style="margin-bottom:10px">${escHtml(t("plugins.upd_none_modal_desc", { count: skipNewCnt }))}</p>
            <div style="display:flex;flex-direction:column;gap:5px;max-height:240px;overflow:auto">
              ${(res.skipped_new_files || []).slice(0, 60).map((rel) => `
                <div class="editorial-panel mono-num" style="padding:6px 10px;font-size:12px">${escHtml(rel)}</div>
              `).join("")}
            </div>
            <div style="display:flex;justify-content:flex-end;margin-top:14px">
              <button class="btn-primary" id="pl-none-ok" type="button">${escHtml(t("common.got_it"))}</button>
            </div>
          `);
          document.getElementById("pl-none-ok").onclick = closeModal;
        }
      } else {
        toast(
          t("plugins.upd_done", {
            name: repo.repo_name,
            updated: updCnt,
            added: addCnt ? t("plugins.upd_added", { count: addCnt }) : "",
            skippedNew: skipNewCnt ? t("plugins.upd_skipped_new", { count: skipNewCnt }) : "",
            cfg: cfgCnt ? t("plugins.upd_cfg", { count: cfgCnt }) : "",
            dg: skipCnt ? t("plugins.upd_dg", { count: skipCnt }) : "",
          }),
          skipCnt ? "info" : "ok"
        );
      }

      if (skipCnt) {
        lastDowngradeNotice = {
          repo_name: repo.repo_name,
          items: res.skipped_downgrades,
        };
        if (isViewActive("plugins", epoch)) {
          openModal(`
            <h3>${icon("shield", "ico-sm")} ${escHtml(t("plugins.dg_modal_title"))}</h3>
            <p class="item-sub" style="margin-bottom:10px">${escHtml(t("plugins.dg_modal_desc"))}</p>
            <div style="display:flex;flex-direction:column;gap:6px;max-height:240px;overflow:auto">
              ${res.skipped_downgrades.map((s) => `
                <div class="editorial-panel" style="padding:8px 10px">
                  <div class="mono-num" style="font-weight:600">${escHtml(s.rel_path)}</div>
                  <div class="item-sub">${escHtml(t("plugins.dg_compare", { oldVer: s.existing_version, newVer: s.incoming_version }))}</div>
                </div>
              `).join("")}
            </div>
            <div style="display:flex;justify-content:flex-end;margin-top:14px">
              <button class="btn-primary" id="pl-dg-ok" type="button">${escHtml(t("common.got_it"))}</button>
            </div>
          `);
          document.getElementById("pl-dg-ok").onclick = closeModal;
        }
      }
      await fetchLocalPlugins(container, { forceRender: false, epoch });
    } catch (e) {
      toast(t("plugins.upd_fail", { msg: e.message }), "err");
    }
  };
}

function renderDllRow(dll, { showRepoChip = false } = {}) {
  const srcInfo = getRepoSrcBadge(dll.repo_source);
  const isCrcDiff = dll.has_update && (dll.diff_reason || "").includes("指纹");
  const updBadgeHtml = dll.has_update
    ? `<span class="badge b-pink" title="${escHtml(dll.diff_reason || "")}">${escHtml(isCrcDiff ? t("plugins.crc_changed") : t("plugins.has_update_ver", { ver: dll.latest_tag || dll.latest_version }))}</span>`
    : (showRepoChip && dll.update_status === "needs_review"
      ? `<span class="badge b-verify" title="${escHtml(dll.diff_reason || "")}">${escHtml(t("plugins.needs_review"))}</span>`
      : "");

  return `
    <div class="plugin-dll-row ${dll.enabled ? "" : "is-disabled"}">
      <div style="min-width:0">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <span style="font-weight:600;word-break:break-word">${escHtml(dll.display_name || dll.name)}</span>
          ${dll.category === "patcher" ? `<span class="badge b-amber">Patcher</span>` : ""}
          ${dll.is_library ? `<span class="badge b-muted">${escHtml(t("plugins.library_badge"))}</span>` : ""}
          ${!dll.enabled ? `<span class="badge b-muted">${escHtml(t("plugins.disabled_badge"))}</span>` : ""}
          ${updBadgeHtml}
        </div>
        <div class="item-sub mono-num" style="word-break:break-all">${escHtml(dll.rel_path)}</div>
        ${dll.has_update && dll.diff_reason ? `<div class="item-sub" style="color:var(--pe-brick)">${escHtml(dll.diff_reason)}</div>` : ""}
      </div>

      <div>
        <div class="mono-num" style="font-weight:600">${escHtml(dll.version || t("plugins.ver_unknown"))}</div>
        <div class="item-sub mono-num">${humanSize(dll.size)}</div>
      </div>

      <div style="min-width:0;display:flex;align-items:center;gap:6px;flex-wrap:wrap">
        ${showRepoChip ? (
          dll.repo_url
            ? `<span class="repo-link-chip">
                 <button type="button" class="repo-link-btn" data-open-url="${escHtml(dll.repo_url)}" title="${escHtml(t("plugins.open_gh_tip"))}">${icon("github", "ico-sm")} ${escHtml(dll.repo_slug)} ${icon("external", "ico-sm")}</button>
                 <button type="button" class="repo-edit-btn" data-bind-rel="${escHtml(dll.rel_path)}" title="${escHtml(t("plugins.edit_bind_tip"))}">${icon("edit", "ico-sm")}</button>
               </span>`
            : `<button type="button" class="btn-ghost btn-sm" data-bind-rel="${escHtml(dll.rel_path)}">${icon("github", "ico-sm")} ${escHtml(t("plugins.bind_gh_btn"))}</button>`
        ) : `
          ${srcInfo ? `<span class="badge ${srcInfo[1]}">${escHtml(srcInfo[0])}</span>` : `<span class="badge b-muted">${escHtml(t("plugins.unlinked_badge"))}</span>`}
          ${dll.company ? `<span class="item-sub">${escHtml(dll.company)}</span>` : ""}
          <button type="button" class="repo-edit-btn" data-bind-rel="${escHtml(dll.rel_path)}" title="${escHtml(t("plugins.edit_bind_tip"))}">${icon("edit", "ico-sm")}</button>
        `}
      </div>

      <div style="display:flex;align-items:center;gap:4px;justify-content:flex-end">
        <button type="button" class="btn-ghost btn-sm" data-toggle-rel="${escHtml(dll.rel_path)}" title="${escHtml(dll.enabled ? t("plugins.disable_tip") : t("plugins.enable_tip"))}">
          ${icon("power", "ico-sm")} ${escHtml(dll.enabled ? t("plugins.disable_btn") : t("plugins.enable_btn"))}
        </button>
        <button type="button" class="btn-ghost btn-sm" data-reveal-path="${escHtml(dll.full_path)}" title="${escHtml(t("plugins.reveal_tip"))}">
          ${icon("folder", "ico-sm")}
        </button>
      </div>
    </div>
  `;
}

function renderRepoStatusBadge(repo) {
  const latestLabel = repo.latest_tag || repo.latest_version;
  if (repo.update_status === "update" || repo.has_update) {
    const label = repo.match_method === "zip_crc32" && repo.changed_dlls?.length
      ? t("plugins.st_crc_diff", { changed: repo.changed_dlls.length, total: repo.dll_count, ver: latestLabel })
      : (repo.match_method === "per_asset" && repo.changed_dlls?.length
        ? t("plugins.st_per_asset", { count: repo.changed_dlls.length })
        : t("plugins.st_update_to", { ver: latestLabel }));
    return `<span class="badge b-pink mono-num" title="${escHtml(repo.match_note || "")}">${escHtml(label)}</span>`;
  }
  if (repo.update_status === "needs_review") {
    return `<span class="badge b-verify mono-num" title="${escHtml(repo.match_note || "")}">${escHtml(t("plugins.st_review_ver", { ver: latestLabel }))}</span>`;
  }
  if (repo.update_status === "up_to_date") {
    const label = repo.match_method === "ignored"
      ? t("plugins.st_acked", { ver: latestLabel })
      : (repo.match_method === "zip_crc32"
        ? t("plugins.st_crc_same", { ver: latestLabel })
        : t("plugins.st_latest", { ver: latestLabel }));
    return `<span class="badge b-green mono-num" title="${escHtml(repo.match_note || "")}">${escHtml(label)}</span>`;
  }
  if (repo.error) {
    return `<span class="badge b-red" title="${escHtml(repo.error)}">${escHtml(t("plugins.st_error"))}</span>`;
  }
  return `<span class="badge b-muted">${escHtml(t("plugins.st_unchecked"))}</span>`;
}

function renderPluginsBody(container, { listOnly = false } = {}) {
  if (!isViewActive("plugins")) return;

  const headerHtml = renderChapterHeader({
    num: "05",
    eyebrow: t("view.plugins.eyebrow"),
    title: t("view.plugins.title"),
    subtitle: t("view.plugins.sub"),
    actionsHtml: `
      <button class="btn-ghost" id="pl-btn-rescan" type="button" ${isLoading ? "disabled" : ""}>${icon("refresh", "ico-sm")} ${escHtml(t("plugins.rescan"))}</button>
      <button class="btn-primary" id="pl-btn-check-all" type="button" ${!scanData?.bepinex_exists || !scanData?.repos?.length ? "disabled" : ""}>${icon("github", "ico-sm")} ${escHtml(t("plugins.check_all"))}</button>
    `,
  });

  if (isLoading && !scanData) {
    container.innerHTML = `
      ${headerHtml}
      <div class="empty-state-panel">
        <div class="empty-state-title">${escHtml(t("plugins.scanning_title"))}</div>
        <div class="empty-state-desc">${escHtml(t("plugins.scanning_desc"))}</div>
      </div>
    `;
    return;
  }

  if (!scanData || !scanData.bepinex_exists) {
    container.innerHTML = `
      ${headerHtml}
      <div class="empty-state-panel">
        ${icon("puzzle", "ico-lg")}
        <div class="empty-state-title">${escHtml(t("plugins.not_found_title"))}</div>
        <div class="empty-state-desc">
          ${escHtml(t("plugins.not_found_desc", { path: scanData?.bepinex_root || t("common.unset") }))}
        </div>
        <button class="btn-primary" id="pl-go-settings" type="button">${icon("settings", "ico-sm")} ${escHtml(t("plugins.go_settings"))}</button>
      </div>
    `;
    document.getElementById("pl-btn-rescan").onclick = () => fetchLocalPlugins(container);
    document.getElementById("pl-go-settings").onclick = () => switchView("settings");
    return;
  }

  const s = scanData.summary || {};
  const rl = scanData.rate_limit;
  const allDlls = scanData.plugins || [];
  const allRepos = scanData.repos || [];
  const allUnlinkedCount = allDlls.filter((d) => !d.repo_slug).length;
  const ql = queryText.trim().toLowerCase();

  const validVisKeys = new Set(allRepos.map((r) => r.repo_slug));
  if (allUnlinkedCount > 0) validVisKeys.add(UNLINKED_KEY);
  for (const k of Array.from(hiddenRepos)) {
    if (!validVisKeys.has(k)) hiddenRepos.delete(k);
  }

  const matchesDll = (d) => {
    if (statusFilter === "update" && !d.has_update) return false;
    if (statusFilter === "needs_review" && d.update_status !== "needs_review") return false;
    if (statusFilter === "unlinked" && d.repo_slug) return false;
    if (statusFilter === "disabled" && d.enabled) return false;
    if (ql) {
      const hay = `${d.name} ${d.display_name} ${d.rel_path} ${d.repo_slug} ${d.company} ${d.version}`.toLowerCase();
      if (!hay.includes(ql)) return false;
    }
    return true;
  };

  const filteredDlls = allDlls.filter(matchesDll);
  const unlinkedDlls = filteredDlls.filter((d) => !d.repo_slug);

  const filteredRepos = allRepos.filter((r) => {
    if (statusFilter === "unlinked") return false;
    if (statusFilter === "update" && !r.has_update) return false;
    if (statusFilter === "needs_review" && r.update_status !== "needs_review") return false;
    if (statusFilter === "disabled" && !r.dlls.some((d) => !d.enabled)) return false;
    if (ql) {
      const repoHay = `${r.repo_slug} ${r.repo_name} ${r.repo_description} ${r.local_version} ${r.latest_version}`.toLowerCase();
      const dllHit = r.dlls.some((d) => `${d.name} ${d.display_name} ${d.rel_path} ${d.company}`.toLowerCase().includes(ql));
      if (!repoHay.includes(ql) && !dllHit) return false;
    }
    return true;
  });

  const visibleRepos = filteredRepos.filter((r) => !hiddenRepos.has(r.repo_slug));
  const showUnlinkedBlock = unlinkedDlls.length > 0 && !hiddenRepos.has(UNLINKED_KEY);
  const totalSelectorCount = allRepos.length + (allUnlinkedCount > 0 ? 1 : 0);
  const checkedSelectorCount = totalSelectorCount - hiddenRepos.size;

  const metricHtml = `
    <div class="metric-strip">
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("plugins.metric_dlls"))}</span>
        <span class="metric-val">${s.total_dlls || 0}</span>
        <span class="metric-sub">${escHtml(t("plugins.metric_dlls_sub", { en: s.enabled_dlls || 0, dis: s.disabled_dlls || 0 }))}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("plugins.metric_repos"))}</span>
        <span class="metric-val">${s.repo_count || 0}</span>
        <span class="metric-sub">${escHtml(t("plugins.metric_repos_sub", { linked: s.linked_dlls || 0, unlinked: s.unlinked_dlls || 0 }))}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("plugins.metric_updates"))}</span>
        <span class="metric-val ${(s.updates_available || 0) > 0 ? "is-accent" : ""}">${s.updates_available || 0}</span>
        <span class="metric-sub">${escHtml(s.needs_review_count ? t("plugins.metric_review_prefix", { count: s.needs_review_count }) : "")}${escHtml(s.last_checked_at ? t("plugins.metric_last_checked", { time: s.last_checked_at.replace("T", " ") }) : t("plugins.metric_never_checked"))}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("plugins.metric_rl"))}</span>
        <span class="metric-val">${rl && rl.remaining != null ? `${rl.remaining}/${rl.limit}` : escHtml(t("plugins.metric_offline"))}</span>
        <span class="metric-sub">${escHtml(rl && rl.reset_at ? t("plugins.metric_rl_reset", { time: rl.reset_at }) : t("plugins.metric_manual_only"))}</span>
      </div>
    </div>
  `;

  const downgradeNoticeHtml = lastDowngradeNotice ? `
    <div class="editorial-callout is-amber" style="margin-bottom:12px;display:flex;align-items:flex-start;justify-content:space-between;gap:12px">
      <div style="min-width:0">
        <div style="font-weight:700">${icon("shield", "ico-sm")} ${escHtml(t("plugins.dg_banner_title", { count: lastDowngradeNotice.items.length, name: lastDowngradeNotice.repo_name }))}</div>
        <div class="item-sub" style="margin-top:4px">
          ${lastDowngradeNotice.items.slice(0, 4).map((x) => `<code>${escHtml(x.rel_path)}</code> (${escHtml(t("plugins.dg_compare", { oldVer: x.existing_version, newVer: x.incoming_version }))})`).join("; ")}${lastDowngradeNotice.items.length > 4 ? escHtml(t("plugins.dg_banner_more")) : ""}
        </div>
      </div>
      <button class="btn-ghost btn-sm" id="pl-dg-banner-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.collapse"))}</button>
    </div>
  ` : "";

  const repoFilterPanelHtml = viewMode === "repos" && totalSelectorCount > 0 ? `
    <div class="editorial-panel plugin-repo-filter-panel">
      <div class="dd-action-bar" style="margin-bottom:${repoFilterOpen ? "8px" : "0"}">
        <button type="button" class="plugin-repo-toggle" id="pl-filter-panel-toggle" title="${escHtml(repoFilterOpen ? t("plugins.filter_panel_toggle_hide") : t("plugins.filter_panel_toggle_show"))}">
          ${icon(repoFilterOpen ? "chevron-down" : "chevron-right", "ico-sm")}
        </button>
        <span class="dd-group-label">${escHtml(t("plugins.repo_filter_label", { checked: checkedSelectorCount, total: totalSelectorCount }))}</span>
        <button class="btn-ghost btn-sm" id="pl-vis-all" type="button">${escHtml(t("common.select_all"))}</button>
        <button class="btn-ghost btn-sm" id="pl-vis-none" type="button">${escHtml(t("common.select_none"))}</button>
        <button class="btn-ghost btn-sm" id="pl-vis-upd" type="button" ${(s.updates_available || 0) === 0 ? "disabled" : ""}>${escHtml(t("plugins.vis_upd"))}</button>
        ${(s.needs_review_count || 0) > 0 ? `<button class="btn-ghost btn-sm" id="pl-vis-rev" type="button">${escHtml(t("plugins.vis_rev"))}</button>` : ""}
        ${hiddenRepos.size > 0 ? `<button class="btn-ghost btn-sm" id="pl-vis-reset" type="button">${escHtml(t("plugins.vis_reset"))}</button>` : ""}
        <span style="margin-left:auto"></span>
        <button class="btn-ghost btn-sm" id="pl-expand-all" type="button">${escHtml(t("plugins.expand_all"))}</button>
        <button class="btn-ghost btn-sm" id="pl-collapse-all" type="button">${escHtml(t("plugins.collapse_all"))}</button>
      </div>
      ${repoFilterOpen ? `
        <div class="plugin-repo-chips">
          ${allRepos.map((repo) => {
            const checked = !hiddenRepos.has(repo.repo_slug);
            const dotCls = repo.has_update ? "is-update" : (repo.update_status === "needs_review" ? "is-verify" : "");
            return `
              <label class="dir-chip ${checked ? "is-checked" : ""}" title="${escHtml(repo.repo_slug)}${repo.match_note ? ` — ${repo.match_note}` : ""}">
                <input type="checkbox" class="pl-repo-vis-chk" data-vis-repo="${escHtml(repo.repo_slug)}" ${checked ? "checked" : ""} />
                ${dotCls ? `<span class="plugin-repo-chip-dot ${dotCls}" aria-hidden="true"></span>` : ""}
                <span>${escHtml(repo.repo_name)} <span class="mono-num">(${repo.dll_count})</span></span>
              </label>
            `;
          }).join("")}
          ${allUnlinkedCount > 0 ? `
            <label class="dir-chip ${!hiddenRepos.has(UNLINKED_KEY) ? "is-checked" : ""}" title="${escHtml(t("plugins.unlinked_group_tip"))}">
              <input type="checkbox" class="pl-repo-vis-chk" data-vis-repo="${UNLINKED_KEY}" ${!hiddenRepos.has(UNLINKED_KEY) ? "checked" : ""} />
              <span>${escHtml(t("plugins.unlinked_group"))} <span class="mono-num">(${allUnlinkedCount})</span></span>
            </label>
          ` : ""}
        </div>
      ` : ""}
    </div>
  ` : "";

  let bodyHtml = "";
  if (!allDlls.length) {
    bodyHtml = `
      <div class="empty-state-panel">
        ${icon("puzzle", "ico-lg")}
        <div class="empty-state-title">${escHtml(t("plugins.empty_title"))}</div>
        <div class="empty-state-desc">
          ${escHtml(t("plugins.empty_desc", { path: scanData.bepinex_root }))}
        </div>
        <button class="btn-secondary" id="pl-go-import" type="button">${icon("import", "ico-sm")} ${escHtml(t("plugins.go_import"))}</button>
      </div>
    `;
  } else if (viewMode === "repos") {
    const repoCardsHtml = visibleRepos.map((repo) => {
      const dllSearchHit = Boolean(
        ql && repo.dlls.some((d) => `${d.name} ${d.display_name} ${d.rel_path} ${d.company}`.toLowerCase().includes(ql))
      );
      const isExpanded = expandedRepos.has(repo.repo_slug) || dllSearchHit;
      const shownDlls = ql || statusFilter === "disabled"
        ? repo.dlls.filter((d) => {
            if (statusFilter === "disabled" && d.enabled) return false;
            if (ql && !`${repo.repo_slug} ${repo.repo_name}`.toLowerCase().includes(ql)) {
              return `${d.name} ${d.display_name} ${d.rel_path} ${d.company}`.toLowerCase().includes(ql);
            }
            return true;
          })
        : repo.dlls;

      const latestTag = repo.latest_tag || repo.latest_version;
      const canAck = Boolean(latestTag && (repo.update_status === "needs_review" || repo.has_update));
      const isIgnored = repo.match_method === "ignored";
      const showMatchNote = Boolean(
        repo.match_note && (repo.update_status === "needs_review" || repo.match_method === "zip_crc32" || repo.match_method === "per_asset" || isIgnored || repo.match_method === "receipt")
      );

      return `
        <section class="plugin-repo-card ${repo.has_update ? "has-update" : ""} ${repo.update_status === "needs_review" ? "needs-review" : ""} ${isExpanded ? "" : "is-collapsed"}" data-repo-card="${escHtml(repo.repo_slug)}">
          <div class="plugin-repo-head is-clickable" data-expand-head="${escHtml(repo.repo_slug)}">
            <div class="plugin-repo-title">
              <button type="button" class="plugin-repo-toggle" data-toggle-expand="${escHtml(repo.repo_slug)}" aria-expanded="${isExpanded ? "true" : "false"}" title="${escHtml(isExpanded ? t("plugins.collapse_repo_tip") : t("plugins.expand_repo_tip"))}">
                ${icon(isExpanded ? "chevron-down" : "chevron-right", "ico-sm")}
              </button>
              <span style="font-family:var(--font-serif);font-weight:700;font-size:15px">${escHtml(repo.repo_name)}</span>
              <span class="badge b-muted mono-num">${repo.dll_count} DLL</span>
              <span class="repo-link-chip">
                <button type="button" class="repo-link-btn" data-open-url="${escHtml(repo.repo_url)}" title="${escHtml(t("plugins.open_gh_tip"))}">${icon("github", "ico-sm")} ${escHtml(repo.repo_slug)} ${icon("external", "ico-sm")}</button>
              </span>
              <span class="badge b-kind mono-num">${escHtml(t("plugins.local_ver", { ver: repo.local_version || t("common.unknown") }))}</span>
              ${renderRepoStatusBadge(repo)}
            </div>
            <div class="plugin-repo-actions">
              ${canAck ? `<button type="button" class="btn-ghost btn-sm" data-ack-repo="${escHtml(repo.repo_slug)}" data-ack-tag="${escHtml(latestTag)}" title="${escHtml(t("plugins.ack_tip"))}">${icon("check", "ico-sm")} ${escHtml(t("plugins.ack_btn"))}</button>` : ""}
              ${isIgnored ? `<button type="button" class="btn-ghost btn-sm" data-ack-repo="${escHtml(repo.repo_slug)}" data-ack-tag="" title="${escHtml(t("plugins.unack_tip"))}">${escHtml(t("plugins.unack_btn"))}</button>` : ""}
              <button type="button" class="btn-ghost btn-sm" data-check-repo="${escHtml(repo.repo_slug)}">${icon("refresh", "ico-sm")} ${escHtml(t("plugins.check_one"))}</button>
              <button type="button" class="${repo.has_update ? "btn-primary" : "btn-secondary"} btn-sm" data-update-repo="${escHtml(repo.repo_slug)}">
                ${icon("download", "ico-sm")} ${escHtml(repo.has_update ? t("plugins.update_btn") : t("plugins.reinstall_btn"))}
              </button>
            </div>
          </div>
          ${isExpanded ? `
            ${repo.error ? `<div class="item-sub" style="padding:8px 14px;color:var(--st-red);border-bottom:1px solid var(--pe-rule)">${icon("warning", "ico-sm")} ${escHtml(repo.error)}</div>` : ""}
            ${showMatchNote ? `<div class="plugin-match-note ${repo.update_status === "needs_review" ? "is-verify" : ""}">${escHtml(repo.match_note)}</div>` : ""}
            <div class="plugin-dll-table">
              ${shownDlls.map((d) => renderDllRow(d, { showRepoChip: false })).join("")}
            </div>
          ` : ""}
        </section>
      `;
    }).join("");

    const unlinkedExpanded = expandedRepos.has(UNLINKED_KEY) || Boolean(ql && unlinkedDlls.length);
    const unlinkedHtml = showUnlinkedBlock ? `
      <section class="plugin-repo-card ${unlinkedExpanded ? "" : "is-collapsed"}" data-repo-card="${UNLINKED_KEY}">
        <div class="plugin-repo-head is-clickable" data-expand-head="${UNLINKED_KEY}">
          <div class="plugin-repo-title">
            <button type="button" class="plugin-repo-toggle" data-toggle-expand="${UNLINKED_KEY}" aria-expanded="${unlinkedExpanded ? "true" : "false"}" title="${escHtml(unlinkedExpanded ? t("common.collapse") : t("common.expand"))}">
              ${icon(unlinkedExpanded ? "chevron-down" : "chevron-right", "ico-sm")}
            </button>
            <span style="font-family:var(--font-serif);font-weight:700;font-size:15px">${escHtml(t("plugins.unlinked_section_title"))}</span>
            <span class="badge b-muted mono-num">${escHtml(t("plugins.unlinked_dll_count", { count: unlinkedDlls.length }))}</span>
          </div>
          <span class="item-sub">${escHtml(t("plugins.unlinked_section_hint"))}</span>
        </div>
        ${unlinkedExpanded ? `
          <div class="plugin-dll-table">
            ${unlinkedDlls.map((d) => renderDllRow(d, { showRepoChip: true })).join("")}
          </div>
        ` : ""}
      </section>
    ` : "";

    bodyHtml = (repoCardsHtml || unlinkedHtml)
      ? `${repoCardsHtml}${unlinkedHtml}`
      : `<div class="empty-state-panel"><div class="empty-state-title">${escHtml(t("plugins.no_visible_repos"))}</div></div>`;
  } else {
    bodyHtml = filteredDlls.length
      ? `<section class="plugin-repo-card"><div class="plugin-dll-table">${filteredDlls.map((d) => renderDllRow(d, { showRepoChip: true })).join("")}</div></section>`
      : `<div class="empty-state-panel"><div class="empty-state-title">${escHtml(t("plugins.no_match_dlls"))}</div></div>`;
  }

  const existingRegion = listOnly ? container.querySelector("#pl-list-region") : null;
  if (existingRegion) {
    existingRegion.innerHTML = `${repoFilterPanelHtml}${bodyHtml}`;
  } else {
    container.innerHTML = `
      ${headerHtml}
      ${metricHtml}
      ${downgradeNoticeHtml}
      <div class="sticky-toolbar">
        <div class="ed-tabs" style="margin-bottom:10px">
          <button class="ed-tab ${viewMode === "repos" ? "active" : ""}" data-vm="repos" type="button">${escHtml(t("plugins.tab_repos", { count: allRepos.length }))}</button>
          <button class="ed-tab ${viewMode === "flat" ? "active" : ""}" data-vm="flat" type="button">${escHtml(t("plugins.tab_flat", { count: allDlls.length }))}</button>
          <span style="margin-left:auto"></span>
          <button class="pill ${statusFilter === "all" ? "active" : ""}" data-sf="all" type="button">${escHtml(t("common.all"))}</button>
          <button class="pill ${statusFilter === "update" ? "active" : ""}" data-sf="update" type="button">${escHtml(t("plugins.pill_update", { count: s.updates_available || 0 }))}</button>
          ${(s.needs_review_count || 0) > 0 ? `<button class="pill ${statusFilter === "needs_review" ? "active" : ""}" data-sf="needs_review" type="button">${escHtml(t("plugins.pill_review", { count: s.needs_review_count }))}</button>` : ""}
          <button class="pill ${statusFilter === "unlinked" ? "active" : ""}" data-sf="unlinked" type="button">${escHtml(t("plugins.pill_unlinked", { count: s.unlinked_dlls || 0 }))}</button>
          <button class="pill ${statusFilter === "disabled" ? "active" : ""}" data-sf="disabled" type="button">${escHtml(t("plugins.pill_disabled", { count: s.disabled_dlls || 0 }))}</button>
        </div>
        <div class="toolbar">
          <input id="pl-search" data-global-search placeholder="${escHtml(t("plugins.search_placeholder"))}" value="${escHtml(queryText)}" style="width:300px" />
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer;margin-left:auto">
            <input type="checkbox" id="pl-inc-libs" ${includeLibs ? "checked" : ""} />
            <span>${escHtml(t("plugins.show_libs", { count: s.library_dlls || 0 }))}</span>
          </label>
        </div>
      </div>
      <div id="pl-list-region">${repoFilterPanelHtml}${bodyHtml}</div>
    `;

    document.getElementById("pl-btn-rescan").onclick = () => fetchLocalPlugins(container);
    const checkAllBtn = document.getElementById("pl-btn-check-all");
    if (checkAllBtn) checkAllBtn.onclick = () => runCheckUpdates(container, null);
    const dgBannerClose = document.getElementById("pl-dg-banner-close");
    if (dgBannerClose) {
      dgBannerClose.onclick = () => {
        lastDowngradeNotice = null;
        renderPluginsBody(container);
      };
    }

    container.querySelectorAll("[data-vm]").forEach((b) => {
      b.onclick = () => { viewMode = b.dataset.vm; renderPluginsBody(container); };
    });
    container.querySelectorAll("[data-sf]").forEach((b) => {
      b.onclick = () => { statusFilter = b.dataset.sf; renderPluginsBody(container); };
    });
    const searchInp = document.getElementById("pl-search");
    if (searchInp) {
      searchInp.oninput = (e) => {
        queryText = e.target.value;
        if (pluginsSearchTimer) window.clearTimeout(pluginsSearchTimer);
        pluginsSearchTimer = window.setTimeout(() => {
          renderPluginsBody(container, { listOnly: true });
        }, 140);
      };
    }
    const incLibsChk = document.getElementById("pl-inc-libs");
    if (incLibsChk) {
      incLibsChk.onchange = () => {
        includeLibs = incLibsChk.checked;
        fetchLocalPlugins(container);
      };
    }
  }

  const listRegion = container.querySelector("#pl-list-region");
  if (!listRegion) return;

  const dllMap = new Map(allDlls.map((d) => [d.rel_path, d]));
  const repoMap = new Map(allRepos.map((r) => [r.repo_slug, r]));
  const toggleExpandRepo = (key) => {
    if (expandedRepos.has(key)) expandedRepos.delete(key);
    else expandedRepos.add(key);
    renderPluginsBody(container, { listOnly: true });
  };

  listRegion.onchange = (e) => {
    const chk = e.target.closest(".pl-repo-vis-chk");
    if (!chk) return;
    const key = chk.dataset.visRepo;
    if (chk.checked) hiddenRepos.delete(key);
    else hiddenRepos.add(key);
    renderPluginsBody(container, { listOnly: true });
  };

  listRegion.onclick = (e) => {
    const idTarget = e.target.closest("#pl-go-import, #pl-filter-panel-toggle, #pl-vis-all, #pl-vis-none, #pl-vis-upd, #pl-vis-rev, #pl-vis-reset, #pl-expand-all, #pl-collapse-all");
    if (idTarget) {
      const id = idTarget.id;
      if (id === "pl-go-import") { switchView("import"); return; }
      if (id === "pl-filter-panel-toggle") { repoFilterOpen = !repoFilterOpen; renderPluginsBody(container, { listOnly: true }); return; }
      if (id === "pl-vis-all" || id === "pl-vis-reset") { hiddenRepos.clear(); renderPluginsBody(container, { listOnly: true }); return; }
      if (id === "pl-vis-none") { hiddenRepos = new Set(validVisKeys); renderPluginsBody(container, { listOnly: true }); return; }
      if (id === "pl-vis-upd") {
        hiddenRepos = new Set(validVisKeys);
        allRepos.forEach((r) => { if (r.has_update) hiddenRepos.delete(r.repo_slug); });
        renderPluginsBody(container, { listOnly: true });
        return;
      }
      if (id === "pl-vis-rev") {
        hiddenRepos = new Set(validVisKeys);
        allRepos.forEach((r) => { if (r.update_status === "needs_review") hiddenRepos.delete(r.repo_slug); });
        renderPluginsBody(container, { listOnly: true });
        return;
      }
      if (id === "pl-expand-all") {
        visibleRepos.forEach((r) => expandedRepos.add(r.repo_slug));
        if (showUnlinkedBlock) expandedRepos.add(UNLINKED_KEY);
        renderPluginsBody(container, { listOnly: true });
        return;
      }
      if (id === "pl-collapse-all") { expandedRepos.clear(); renderPluginsBody(container, { listOnly: true }); return; }
    }

    const urlBtn = e.target.closest("[data-open-url]");
    if (urlBtn) { e.stopPropagation(); openUrlExternal(urlBtn.dataset.openUrl); return; }
    const revBtn = e.target.closest("[data-reveal-path]");
    if (revBtn) { revealPath(revBtn.dataset.revealPath); return; }
    const bindBtn = e.target.closest("[data-bind-rel]");
    if (bindBtn) { const dll = dllMap.get(bindBtn.dataset.bindRel); if (dll) openBindRepoModal(container, dll); return; }
    const togBtn = e.target.closest("[data-toggle-rel]");
    if (togBtn) { const dll = dllMap.get(togBtn.dataset.toggleRel); if (dll) handleToggleDll(container, dll); return; }
    const chkBtn = e.target.closest("[data-check-repo]");
    if (chkBtn) { e.stopPropagation(); runCheckUpdates(container, [chkBtn.dataset.checkRepo]); return; }
    const ackBtn = e.target.closest("[data-ack-repo]");
    if (ackBtn) { e.stopPropagation(); handleAckRelease(container, ackBtn.dataset.ackRepo, ackBtn.dataset.ackTag); return; }
    const updBtn = e.target.closest("[data-update-repo]");
    if (updBtn) { e.stopPropagation(); const repo = repoMap.get(updBtn.dataset.updateRepo); if (repo) openUpdateModal(container, repo); return; }
    const expBtn = e.target.closest("[data-toggle-expand]");
    if (expBtn) { e.stopPropagation(); toggleExpandRepo(expBtn.dataset.toggleExpand); return; }
    const expHead = e.target.closest("[data-expand-head]");
    if (expHead && !e.target.closest("button, a, input, label")) {
      toggleExpandRepo(expHead.dataset.expandHead);
    }
  };
}

export function renderPluginsView(container) {
  const { epoch } = getViewSession();
  if (scanData) {
    renderPluginsBody(container);
    fetchLocalPlugins(container, { forceRender: false, epoch });
  } else {
    fetchLocalPlugins(container, { forceRender: true, epoch });
  }
}
