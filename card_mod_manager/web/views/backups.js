import { api, closeDrawer, closeModal, escHtml, getViewSession, humanSize, isDrawerActive, isModalActive, isViewActive, openDrawer, openModal, openShell, runJob, state, switchView, toast } from "/web/app.js";
import { renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

let backupData = null;
let scopeTab = "all"; // "all" | "managed" | "external" | "pinned" | "expired"
let queryText = "";
let isLoading = false;
let backupsFetchSeq = 0;
let backupsSearchTimer = null;

function getKindMeta(kind) {
  if (kind === "bepinex_snapshot") return [t("backups.kind_bep"), "b-cyan"];
  if (kind === "quarantine_files") return [t("backups.kind_quarantine"), "b-kind"];
  if (kind === "external") return [t("backups.kind_external"), "b-muted"];
  return [kind, "b-muted"];
}

function openDir(target) {
  openShell("open_dir", target, (e) => toast(t("common.open_dir_fail", { msg: e.message }), "err"));
}

async function loadBackups(container, { showLoader = true, epoch = null } = {}) {
  const targetEpoch = epoch ?? getViewSession().epoch;
  const seq = ++backupsFetchSeq;
  isLoading = true;
  if (showLoader && isViewActive("backups", targetEpoch)) renderBackupsBody(container);
  try {
    const fresh = await api("/api/backups");
    if (seq === backupsFetchSeq) backupData = fresh;
  } catch (e) {
    toast(t("backups.load_fail", { msg: e.message }), "err");
  } finally {
    if (seq === backupsFetchSeq) isLoading = false;
    if (seq === backupsFetchSeq && isViewActive("backups", targetEpoch)) renderBackupsBody(container);
  }
}

async function togglePin(container, item) {
  const { epoch } = getViewSession();
  const nextPinned = !item.pinned;
  try {
    await api(`/api/backups/${encodeURIComponent(item.name)}/pin`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pinned: nextPinned }),
    });
    toast(nextPinned ? t("backups.pinned_toast", { name: item.name }) : t("backups.unpinned_toast", { name: item.name }), "ok");
    await loadBackups(container, { showLoader: false, epoch });
  } catch (e) {
    toast(t("common.op_failed", { msg: e.message }), "err");
  }
}

function openDeleteModal(container, item) {
  const permanent = Boolean(state.config?.danger?.permanent_delete_backups);
  openModal(`
    <h3 style="display:inline-flex;align-items:center;gap:8px">${icon("trash", "ico-sm")} ${escHtml(permanent ? t("backups.del_perm_title") : t("backups.del_trash_title"))}</h3>
    <p class="item-sub" style="margin-bottom:10px">
      ${escHtml(t("backups.del_target", { name: item.name, size: humanSize(item.total_bytes), count: item.file_count }))}
    </p>
    <div class="editorial-callout ${permanent ? "is-danger" : ""}" style="margin-bottom:14px">
      ${permanent
        ? `${icon("alert", "ico-sm")} ${escHtml(t("backups.del_perm_warn"))}`
        : `${icon("shield", "ico-sm")} ${escHtml(t("backups.del_trash_info"))}`}
    </div>
    <div style="display:flex;justify-content:flex-end;gap:8px">
      <button class="btn-ghost" id="bk-del-cancel" type="button">${escHtml(t("common.cancel"))}</button>
      <button class="${permanent ? "btn-danger" : "btn-primary"}" id="bk-del-ok" type="button">${icon("trash", "ico-sm")} ${escHtml(permanent ? t("backups.del_perm_btn") : t("backups.del_trash_btn"))}</button>
    </div>
  `);
  document.getElementById("bk-del-cancel").onclick = closeModal;
  document.getElementById("bk-del-ok").onclick = async () => {
    const { epoch } = getViewSession();
    closeModal();
    try {
      const res = await api(`/api/backups/${encodeURIComponent(item.name)}`, { method: "DELETE" });
      toast(
        res.mode === "permanent"
          ? t("backups.del_done_perm", { name: item.name, size: humanSize(res.freed_bytes || 0) })
          : t("backups.del_done_trash", { name: item.name, size: humanSize(res.freed_bytes || 0) }),
        "ok"
      );
      if (isViewActive("backups", epoch)) {
        closeDrawer();
      }
      await loadBackups(container, { showLoader: false, epoch });
    } catch (e) {
      toast(t("backups.del_fail", { msg: e.message }), "err");
    }
  };
}

function openRestoreModal(container, item) {
  const isBep = item.restorable_kind === "bepinex_snapshot";
  const skipProc = Boolean(state.config?.danger?.skip_game_process_check);
  openModal(`
    <h3 style="display:inline-flex;align-items:center;gap:8px">${icon("restore", "ico-sm")} ${escHtml(t("backups.restore_title"))}</h3>
    <div class="editorial-panel" style="padding:10px 12px;margin-bottom:12px">
      <div style="font-weight:700;word-break:break-all">${escHtml(item.name)}</div>
      <div class="item-sub">${escHtml(item.summary || (isBep ? t("backups.restore_bep_sub") : t("backups.restore_q_sub")))} · ${humanSize(item.total_bytes)}</div>
    </div>
    <div class="editorial-callout" style="margin-bottom:14px">
      ${isBep
        ? `${icon("shield", "ico-sm")} ${escHtml(t("backups.restore_bep_desc", { proc: skipProc ? "" : t("backups.restore_proc_hint") }))}`
        : `${icon("shield", "ico-sm")} ${escHtml(t("backups.restore_q_desc"))}`}
    </div>
    <div style="display:flex;justify-content:flex-end;gap:8px">
      <button class="btn-ghost" id="bk-res-cancel" type="button">${escHtml(t("common.cancel"))}</button>
      <button class="btn-primary" id="bk-res-ok" type="button">${icon("restore", "ico-sm")} ${escHtml(t("backups.restore_ok"))}</button>
    </div>
  `);
  document.getElementById("bk-res-cancel").onclick = closeModal;
  document.getElementById("bk-res-ok").onclick = async () => {
    const { epoch } = getViewSession();
    closeModal();
    try {
      const { job_id } = await api(`/api/backups/${encodeURIComponent(item.name)}/restore`, { method: "POST" });
      const res = await runJob(job_id);
      const okCnt = res.restored_files?.length || 0;
      const skipCnt = res.skipped_existing?.length || 0;
      const failCnt = res.failed_files?.length || 0;
      toast(
        t("backups.restore_done", {
          ok: okCnt,
          skip: skipCnt ? t("backups.restore_skip", { count: skipCnt }) : "",
          fail: failCnt ? t("backups.restore_fail_cnt", { count: failCnt }) : "",
        }),
        failCnt ? "info" : "ok"
      );
      if (isViewActive("backups", epoch)) {
        closeDrawer();
      }
      await loadBackups(container, { showLoader: false, epoch });
    } catch (e) {
      toast(t("backups.restore_fail", { msg: e.message }), "err");
    }
  };
}

async function openCleanupModal(container) {
  const allowExternalFlag = Boolean(state.config?.danger?.allow_clean_external_backups);
  let includeExternal = false;

  async function renderPreview() {
    const { epoch } = getViewSession();
    const loadTok = openModal(`
      <h3 style="display:inline-flex;align-items:center;gap:8px">${icon("trash", "ico-sm")} ${escHtml(t("backups.cleanup_title"))}</h3>
      <div class="item-sub">${escHtml(t("backups.cleanup_calc"))}</div>
    `);
    try {
      const preview = await api("/api/backups/cleanup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ include_external: includeExternal, dry_run: true }),
      });
      if (!isViewActive("backups", epoch) || !isModalActive(loadTok)) {
        closeModal(loadTok);
        return;
      }
      const isPerm = preview.mode === "permanent";
      const cands = preview.candidates || [];
      const retDaysText = backupData?.retention_days > 0
        ? t("backups.days_n", { days: backupData.retention_days })
        : t("backups.days_off");
      openModal(`
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">
          <h3 style="margin:0;display:inline-flex;align-items:center;gap:8px">${icon("trash", "ico-sm")} ${escHtml(t("backups.cleanup_title"))}</h3>
          <button class="btn-ghost btn-sm" id="bk-cln-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
        </div>
        <div class="editorial-callout ${isPerm ? "is-danger" : ""}" style="margin-bottom:12px">
          <div>
            <b>${escHtml(t("backups.cleanup_mode"))}</b>${isPerm
              ? `<span style='color:var(--st-red);font-weight:700'>${escHtml(t("backups.cleanup_mode_perm"))}</span>`
              : escHtml(t("backups.cleanup_mode_trash"))}
          </div>
          <div class="item-sub" style="margin-top:4px">
            ${escHtml(t("backups.cleanup_retention", { days: retDaysText }))}
          </div>
        </div>
        ${allowExternalFlag ? `
          <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;margin-bottom:10px;cursor:pointer;color:var(--st-red)">
            <input type="checkbox" id="bk-cln-inc-ext" ${includeExternal ? "checked" : ""} />
            <span>${escHtml(t("backups.cleanup_inc_ext"))}</span>
          </label>
        ` : ""}
        ${cands.length ? `
          <div class="item-sub" style="margin-bottom:6px">
            ${escHtml(t("backups.cleanup_cands", { count: cands.length, size: humanSize(preview.freed_bytes || 0) }))}
          </div>
          <div style="max-height:240px;overflow-y:auto;display:flex;flex-direction:column;gap:6px">
            ${cands.map((c) => `
              <div class="editorial-panel" style="padding:8px 10px;display:flex;justify-content:space-between;gap:8px;align-items:center">
                <div style="min-width:0">
                  <div class="mono-num" style="font-size:12px;font-weight:600;word-break:break-all">${escHtml(c.name)}</div>
                  <div class="item-sub">${escHtml(c.is_managed ? t("backups.managed_tag") : t("backups.external_tag"))} · ${escHtml(t("backups.age_days", { days: c.age_days }))} · ${escHtml(t("backups.files_cnt", { count: c.file_count }))}</div>
                </div>
                <span class="mono-num" style="font-size:12px;white-space:nowrap">${humanSize(c.total_bytes)}</span>
              </div>
            `).join("")}
          </div>
        ` : `
          <div class="empty-state-panel" style="padding:22px 16px">
            <div class="empty-state-title">${escHtml(t("backups.cleanup_empty_title"))}</div>
            <div class="empty-state-desc">${escHtml(t("backups.cleanup_empty_desc", { days: backupData?.retention_days || 30 }))}</div>
          </div>
        `}
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px;padding-top:10px;border-top:1px solid var(--pe-rule)">
          <button class="btn-ghost" id="bk-cln-cancel" type="button">${escHtml(t("common.cancel"))}</button>
          <button class="${isPerm ? "btn-danger" : "btn-primary"}" id="bk-cln-exec" type="button" ${cands.length === 0 ? "disabled" : ""}>
            ${icon("trash", "ico-sm")} ${escHtml(isPerm ? t("backups.cleanup_exec_perm", { count: cands.length }) : t("backups.cleanup_exec_trash", { count: cands.length }))}
          </button>
        </div>
      `);
      document.getElementById("bk-cln-close").onclick = closeModal;
      document.getElementById("bk-cln-cancel").onclick = closeModal;
      const extChk = document.getElementById("bk-cln-inc-ext");
      if (extChk) {
        extChk.onchange = () => {
          includeExternal = extChk.checked;
          renderPreview();
        };
      }
      document.getElementById("bk-cln-exec").onclick = async () => {
        const { epoch } = getViewSession();
        closeModal();
        try {
          const res = await api("/api/backups/cleanup", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ include_external: includeExternal, dry_run: false }),
          });
          toast(
            res.mode === "permanent"
              ? t("backups.cleanup_done_perm", { count: res.count, size: humanSize(res.freed_bytes || 0) })
              : t("backups.cleanup_done_trash", { count: res.count, size: humanSize(res.freed_bytes || 0) }),
            res.failed?.length ? "info" : "ok"
          );
          await loadBackups(container, { showLoader: false, epoch });
        } catch (e) {
          toast(t("backups.cleanup_fail", { msg: e.message }), "err");
        }
      };
    } catch (e) {
      closeModal(loadTok);
      toast(t("backups.cleanup_preview_fail", { msg: e.message }), "err");
    }
  }

  renderPreview();
}

async function openBackupDetailDrawer(container, name) {
  const { epoch } = getViewSession();
  const loadDrTok = openDrawer(`
    <div class="drawer-head">
      <div class="drawer-head-title">${escHtml(name)}</div>
      <button class="btn-ghost btn-sm" id="bk-dr-close" type="button">${icon("close", "ico-sm")}</button>
    </div>
    <div class="drawer-body"><div class="item-sub">${escHtml(t("backups.detail_loading"))}</div></div>
  `, { wide: true });
  document.getElementById("bk-dr-close").onclick = () => closeDrawer(loadDrTok);

  try {
    const det = await api(`/api/backups/${encodeURIComponent(name)}`);
    if (!isViewActive("backups", epoch) || !isDrawerActive(loadDrTok)) {
      closeDrawer(loadDrTok);
      return;
    }
    const [kLabel, kCls] = getKindMeta(det.kind);
    const bstats = det.backup_stats;
    const detDrTok = openDrawer(`
      <div class="drawer-head">
        <div class="drawer-head-title" title="${escHtml(det.name)}">${escHtml(det.name)}</div>
        <div class="drawer-head-actions">
          <button class="btn-ghost btn-sm" id="bk-dr-open" type="button">${icon("folder", "ico-sm")} ${escHtml(t("common.open"))}</button>
          <button class="btn-ghost btn-sm" id="bk-dr-pin" type="button">${icon(det.pinned ? "unlock" : "lock", "ico-sm")} ${escHtml(det.pinned ? t("backups.unlock_btn") : t("backups.lock_btn"))}</button>
          ${det.restorable_kind !== "none" ? `<button class="btn-primary btn-sm" id="bk-dr-restore" type="button">${icon("restore", "ico-sm")} ${escHtml(t("backups.restore_btn"))}</button>` : ""}
          <button class="btn-ghost btn-sm" id="bk-dr-close" type="button">${icon("close", "ico-sm")}</button>
        </div>
      </div>
      <div class="drawer-body" style="display:flex;flex-direction:column;gap:16px">
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <span class="badge ${det.is_managed ? "b-kind" : "b-muted"}">${escHtml(det.is_managed ? t("backups.badge_managed") : t("backups.badge_external"))}</span>
          <span class="badge ${kCls}">${escHtml(kLabel)}</span>
          ${det.pinned ? `<span class="badge b-green">${icon("lock", "ico-sm")} ${escHtml(t("backups.badge_pinned"))}</span>` : ""}
          ${det.expired ? `<span class="badge b-amber">${escHtml(t("backups.badge_expired"))}</span>` : ""}
        </div>

        <div class="editorial-panel" style="padding:12px 14px">
          <div class="meta-kv-grid">
            <span class="meta-k">${escHtml(t("backups.meta_path"))}</span><span class="meta-v mono-num">${escHtml(det.path)}</span>
            <span class="meta-k">${escHtml(t("backups.meta_time"))}</span><span class="meta-v mono-num">${escHtml((det.created_at || "").replace("T", " "))} (${escHtml(t("backups.age_days", { days: det.age_days }))})</span>
            <span class="meta-k">${escHtml(t("backups.meta_scale"))}</span><span class="meta-v mono-num">${escHtml(t("backups.files_cnt", { count: det.file_count }))} · ${humanSize(det.total_bytes)}</span>
            ${det.repo_slug ? `<span class="meta-k">${escHtml(t("backups.meta_repo"))}</span><span class="meta-v mono-num">${escHtml(det.repo_slug)}</span>` : ""}
            ${det.summary ? `<span class="meta-k">${escHtml(t("backups.meta_summary"))}</span><span class="meta-v">${escHtml(det.summary)}</span>` : ""}
          </div>
        </div>

        ${bstats ? `
          <div class="editorial-panel" style="padding:12px 14px">
            <div class="settings-sec-title" style="margin-bottom:8px">${escHtml(t("backups.stats_title"))}</div>
            <div class="meta-kv-grid">
              <span class="meta-k">${escHtml(t("backups.stats_copied"))}</span><span class="meta-v mono-num">${escHtml(t("backups.files_cnt", { count: bstats.copied_files || 0 }))} · ${humanSize(bstats.copied_bytes || 0)}</span>
              <span class="meta-k">${escHtml(t("backups.stats_excluded"))}</span><span class="meta-v mono-num">${escHtml(t("backups.files_cnt", { count: bstats.excluded_files || 0 }))} · ${escHtml(t("backups.stats_saved", { size: humanSize(bstats.excluded_bytes || 0) }))}</span>
            </div>
          </div>
        ` : ""}

        ${det.reports?.length ? `
          <div>
            <div class="settings-sec-title">${escHtml(t("backups.reports_title", { count: det.reports.length }))}</div>
            <div style="display:flex;flex-direction:column;gap:8px">
              ${det.reports.map((r) => `
                <details class="editorial-panel" style="padding:8px 12px">
                  <summary style="cursor:pointer;font-weight:600" class="mono-num">${escHtml(r.filename)}</summary>
                  <pre class="plugin-release-notes" style="margin-top:8px">${escHtml(JSON.stringify(r.data, null, 2).slice(0, 4000))}</pre>
                </details>
              `).join("")}
            </div>
          </div>
        ` : ""}

        <div>
          <div class="settings-sec-title">${escHtml(t("backups.files_title", { shown: det.files?.length || 0, total: det.file_count, trunc: det.files_truncated ? t("backups.files_trunc") : "" }))}</div>
          <div style="border:1px solid var(--pe-rule);background:var(--pe-surface);max-height:340px;overflow-y:auto">
            ${(det.files || []).map((f) => `
              <div style="display:flex;justify-content:space-between;gap:10px;padding:6px 10px;border-bottom:1px solid var(--pe-rule);font-size:12px">
                <span class="mono-num" style="word-break:break-all">${escHtml(f.rel_path)}</span>
                <span class="item-sub mono-num" style="white-space:nowrap">${humanSize(f.size)}</span>
              </div>
            `).join("")}
          </div>
        </div>
      </div>
    `, { wide: true });

    document.getElementById("bk-dr-close").onclick = () => closeDrawer(detDrTok);
    document.getElementById("bk-dr-open").onclick = () => openDir(det.path);
    document.getElementById("bk-dr-pin").onclick = async () => {
      await togglePin(container, det);
      if (isViewActive("backups", epoch) && isDrawerActive(detDrTok)) openBackupDetailDrawer(container, det.name);
    };
    const resBtn = document.getElementById("bk-dr-restore");
    if (resBtn) resBtn.onclick = () => openRestoreModal(container, det);
  } catch (e) {
    closeDrawer(loadDrTok);
    toast(t("backups.detail_fail", { msg: e.message }), "err");
  }
}

function renderBackupsBody(container, { listOnly = false } = {}) {
  const s = backupData?.summary || {};
  const items = backupData?.items || [];
  const danger = state.config?.danger || {};
  const allowCleanExt = Boolean(danger.allow_clean_external_backups);
  const retDays = backupData?.retention_days ?? 30;

  const headerHtml = renderChapterHeader({
    num: "07",
    eyebrow: t("view.backups.eyebrow"),
    title: t("view.backups.title"),
    subtitle: t("view.backups.sub"),
    actionsHtml: `
      <button class="btn-ghost" id="bk-btn-refresh" type="button" ${isLoading ? "disabled" : ""}>${icon("refresh", "ico-sm")} ${escHtml(t("common.refresh"))}</button>
      <button class="btn-secondary" id="bk-btn-open-root" type="button" ${!backupData?.exists ? "disabled" : ""}>${icon("folder", "ico-sm")} ${escHtml(t("backups.open_root"))}</button>
      <button class="btn-primary" id="bk-btn-cleanup" type="button" ${!backupData?.exists ? "disabled" : ""}>${icon("trash", "ico-sm")} ${escHtml(t("backups.cleanup_btn"))}</button>
    `,
  });

  if (isLoading && !backupData) {
    container.innerHTML = `
      ${headerHtml}
      <div class="empty-state-panel">
        <div class="empty-state-title">${escHtml(t("backups.loading"))}</div>
      </div>
    `;
    return;
  }

  const ql = queryText.trim().toLowerCase();
  const filtered = items.filter((it) => {
    if (scopeTab === "managed" && !it.is_managed) return false;
    if (scopeTab === "external" && it.is_managed) return false;
    if (scopeTab === "pinned" && !it.pinned) return false;
    if (scopeTab === "expired" && !it.expired) return false;
    if (ql) {
      const hay = `${it.name} ${it.summary} ${it.repo_slug} ${it.kind} ${it.tag}`.toLowerCase();
      if (!hay.includes(ql)) return false;
    }
    return true;
  });

  const metricHtml = `
    <div class="metric-strip">
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("backups.metric_total"))}</span>
        <span class="metric-val">${s.total_count || 0}</span>
        <span class="metric-sub">${escHtml(t("backups.metric_total_sub", { managed: s.managed_count || 0, external: s.external_count || 0 }))}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("backups.metric_size"))}</span>
        <span class="metric-val">${humanSize(s.total_bytes || 0)}</span>
        <span class="metric-sub" title="${escHtml(backupData?.backup_root || "")}">${escHtml(backupData?.backup_root || t("common.unset"))}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("backups.metric_pinned"))}</span>
        <span class="metric-val ${(s.pinned_count || 0) > 0 ? "is-green" : ""}">${s.pinned_count || 0}</span>
        <span class="metric-sub">${escHtml(t("backups.metric_pinned_sub"))}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">${escHtml(t("backups.metric_expired"))}</span>
        <span class="metric-val ${(s.expired_count || 0) > 0 ? "is-amber" : ""}">${s.expired_count || 0}</span>
        <span class="metric-sub">${escHtml(retDays > 0 ? t("backups.metric_expired_sub", { days: retDays, size: humanSize(s.expired_bytes || 0) }) : t("backups.metric_expired_off"))}</span>
      </div>
    </div>
  `;

  let listHtml = "";
  if (!backupData?.exists) {
    listHtml = `
      <div class="empty-state-panel">
        ${icon("history", "ico-lg")}
        <div class="empty-state-title">${escHtml(t("backups.no_root_title"))}</div>
        <div class="empty-state-desc">
          ${escHtml(t("backups.no_root_desc", { path: backupData?.backup_root || t("common.unset") }))}
        </div>
        <button class="btn-secondary" id="bk-go-settings" type="button">${icon("settings", "ico-sm")} ${escHtml(t("backups.check_path"))}</button>
      </div>
    `;
  } else if (!filtered.length) {
    listHtml = `
      <div class="empty-state-panel">
        ${icon("history", "ico-lg")}
        <div class="empty-state-title">${escHtml(items.length ? t("backups.empty_filter_title") : t("backups.empty_none_title"))}</div>
        <div class="empty-state-desc">${escHtml(items.length ? t("backups.empty_filter_desc") : t("backups.empty_none_desc"))}</div>
      </div>
    `;
  } else {
    listHtml = `
      <div class="backup-list">
        ${filtered.map((it) => {
          const [kLabel, kCls] = getKindMeta(it.kind);
          const delDisabled = it.pinned || (!it.is_managed && !allowCleanExt);
          const delTitle = it.pinned
            ? t("backups.del_tip_pinned")
            : (!it.is_managed && !allowCleanExt ? t("backups.del_tip_ext") : t("backups.del_tip"));
          const excludedInfo = it.backup_stats?.excluded_files
            ? t("backups.excluded_inline", { count: it.backup_stats.excluded_files, size: humanSize(it.backup_stats.excluded_bytes || 0) })
            : "";
          return `
            <div class="backup-row ${it.pinned ? "is-pinned" : ""} ${it.expired ? "is-expired" : ""} ${it.is_managed ? "" : "is-external"}">
              <div style="min-width:0">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                  <span style="font-weight:700;word-break:break-all">${escHtml(it.name)}</span>
                  <span class="badge ${it.is_managed ? "b-kind" : "b-muted"}">${escHtml(it.is_managed ? t("backups.managed_tag") : t("backups.external_tag"))}</span>
                  <span class="badge ${kCls}">${escHtml(kLabel)}</span>
                  ${it.pinned ? `<span class="badge b-green">${icon("lock", "ico-sm")} ${escHtml(t("backups.badge_pinned"))}</span>` : ""}
                  ${it.expired ? `<span class="badge b-amber">${escHtml(t("backups.badge_expired"))}</span>` : ""}
                </div>
                <div class="item-sub">
                  ${escHtml(it.summary || (it.is_managed ? t("backups.default_managed_sub") : t("backups.default_ext_sub")))}${escHtml(excludedInfo)}
                </div>
              </div>

              <div>
                <div class="mono-num" style="font-size:12px">${escHtml((it.created_at || "").replace("T", " ").slice(0, 16))}</div>
                <div class="item-sub mono-num">${escHtml(t("backups.age_days", { days: it.age_days }))}</div>
              </div>

              <div>
                <div class="mono-num" style="font-weight:600">${humanSize(it.total_bytes)}</div>
                <div class="item-sub mono-num">${escHtml(t("backups.files_cnt", { count: it.file_count }))}</div>
              </div>

              <div style="display:flex;align-items:center;gap:4px;justify-content:flex-end;flex-wrap:wrap">
                <button type="button" class="btn-ghost btn-sm" data-bk-detail="${escHtml(it.name)}">${escHtml(t("backups.detail_btn"))}</button>
                <button type="button" class="btn-ghost btn-sm" data-bk-pin="${escHtml(it.name)}" title="${escHtml(it.pinned ? t("backups.pin_tip_unlock") : t("backups.pin_tip_lock"))}">
                  ${icon(it.pinned ? "unlock" : "lock", "ico-sm")} ${escHtml(it.pinned ? t("backups.unlock_btn") : t("backups.lock_btn"))}
                </button>
                ${it.restorable_kind !== "none" ? `
                  <button type="button" class="btn-secondary btn-sm" data-bk-restore="${escHtml(it.name)}">${icon("restore", "ico-sm")} ${escHtml(t("backups.restore_btn"))}</button>
                ` : ""}
                <button type="button" class="btn-ghost btn-sm" data-bk-del="${escHtml(it.name)}" ${delDisabled ? "disabled" : ""} title="${escHtml(delTitle)}">
                  ${icon("trash", "ico-sm")}
                </button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  const policyMode = danger.permanent_delete_backups ? t("backups.mode_perm") : t("backups.mode_trash");
  const policyText = backupData?.auto_cleanup_enabled && backupData?.auto_cleanup_on_startup && retDays > 0
    ? t("backups.startup_policy_on", { days: retDays, mode: policyMode })
    : t("backups.startup_policy_off");

  const existingListRegion = listOnly ? container.querySelector("#bk-list-region") : null;
  if (existingListRegion) {
    existingListRegion.innerHTML = listHtml;
  } else {
    container.innerHTML = `
      ${headerHtml}
      ${metricHtml}
      <div class="sticky-toolbar">
        <div class="ed-tabs" style="margin-bottom:10px">
          <button class="ed-tab ${scopeTab === "all" ? "active" : ""}" data-tab="all" type="button">${escHtml(t("backups.tab_all", { count: s.total_count || 0 }))}</button>
          <button class="ed-tab ${scopeTab === "managed" ? "active" : ""}" data-tab="managed" type="button">${escHtml(t("backups.tab_managed", { count: s.managed_count || 0 }))}</button>
          <button class="ed-tab ${scopeTab === "external" ? "active" : ""}" data-tab="external" type="button">${escHtml(t("backups.tab_external", { count: s.external_count || 0 }))}</button>
          <button class="ed-tab ${scopeTab === "pinned" ? "active" : ""}" data-tab="pinned" type="button">${escHtml(t("backups.tab_pinned", { count: s.pinned_count || 0 }))}</button>
          <button class="ed-tab ${scopeTab === "expired" ? "active" : ""}" data-tab="expired" type="button">${escHtml(t("backups.tab_expired", { count: s.expired_count || 0 }))}</button>
        </div>
        <div class="toolbar">
          <input id="bk-search" data-global-search placeholder="${escHtml(t("backups.search_ph"))}" value="${escHtml(queryText)}" style="width:280px" />
          <span class="item-sub" style="margin-left:auto">
            ${escHtml(t("backups.startup_policy"))}<b>${escHtml(policyText)}</b>
          </span>
          <button class="btn-ghost btn-sm" id="bk-policy-btn" type="button">${icon("sliders", "ico-sm")} ${escHtml(t("backups.policy_btn"))}</button>
        </div>
      </div>
      <div id="bk-list-region">${listHtml}</div>
    `;

    document.getElementById("bk-btn-refresh").onclick = () => loadBackups(container);
    const openRootBtn = document.getElementById("bk-btn-open-root");
    if (openRootBtn) openRootBtn.onclick = () => openDir(backupData?.backup_root);
    const cleanupBtn = document.getElementById("bk-btn-cleanup");
    if (cleanupBtn) cleanupBtn.onclick = () => openCleanupModal(container);
    document.getElementById("bk-policy-btn").onclick = () => switchView("settings");

    container.querySelectorAll("[data-tab]").forEach((b) => {
      b.onclick = () => { scopeTab = b.dataset.tab; renderBackupsBody(container); };
    });
    const searchInp = document.getElementById("bk-search");
    if (searchInp) {
      searchInp.oninput = (e) => {
        queryText = e.target.value;
        if (backupsSearchTimer) window.clearTimeout(backupsSearchTimer);
        backupsSearchTimer = window.setTimeout(() => {
          renderBackupsBody(container, { listOnly: true });
        }, 140);
      };
    }
  }

  const listRegion = container.querySelector("#bk-list-region");
  if (!listRegion) return;
  const itemMap = new Map(items.map((it) => [it.name, it]));
  listRegion.onclick = (e) => {
    if (e.target.closest("#bk-go-settings")) { switchView("settings"); return; }
    const det = e.target.closest("[data-bk-detail]");
    if (det) { openBackupDetailDrawer(container, det.dataset.bkDetail); return; }
    const pin = e.target.closest("[data-bk-pin]");
    if (pin) { const it = itemMap.get(pin.dataset.bkPin); if (it) togglePin(container, it); return; }
    const rst = e.target.closest("[data-bk-restore]");
    if (rst) { const it = itemMap.get(rst.dataset.bkRestore); if (it) openRestoreModal(container, it); return; }
    const del = e.target.closest("[data-bk-del]");
    if (del && !del.disabled) { const it = itemMap.get(del.dataset.bkDel); if (it) openDeleteModal(container, it); }
  };
}

export function renderBackupsView(container) {
  loadBackups(container);
}
