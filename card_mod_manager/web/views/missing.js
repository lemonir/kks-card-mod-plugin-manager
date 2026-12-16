import { api, closeModal, escHtml, getViewSession, isViewActive, openModal, openShell, runApiJob, runJob, state, toast, updateStatsUI } from "/web/app.js";
import { copyText, renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

const mState = {
  includeChara: true,
  includeCoord: true,
  includeScene: false,
  onlyVerified: false,
  q: "",
};

let lastDownloadReport = null;
let missingScanSeq = 0;

export function renderMissingView(container) {
  let redirectedFromGallery = false;
  if (typeof state.pendingMissingQuery === "string") {
    mState.q = state.pendingMissingQuery;
    state.pendingMissingQuery = null;
    redirectedFromGallery = true;
  }

  const headerHtml = renderChapterHeader({
    num: "04",
    eyebrow: t("view.missing.eyebrow"),
    title: t("view.missing.title"),
    subtitle: t("view.missing.sub"),
  });

  container.innerHTML = `
    ${headerHtml}

    <div class="sticky-toolbar">
      <div class="toolbar">
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-chara" ${mState.includeChara ? "checked" : ""} /> ${escHtml(t("missing.chara"))}</label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-coord" ${mState.includeCoord ? "checked" : ""} /> ${escHtml(t("missing.coord"))}</label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-scene" ${mState.includeScene ? "checked" : ""} /> ${escHtml(t("missing.scene"))}</label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-ver" ${mState.onlyVerified ? "checked" : ""} /> ${escHtml(t("missing.only_verified"))}</label>
        <input id="ms-q" data-global-search placeholder="${escHtml(t("missing.search_placeholder"))}" value="${escHtml(mState.q)}" style="width:220px" />
        <button class="btn-primary" id="ms-scan" type="button">${icon("search", "ico-sm")} ${escHtml(t("missing.scan_btn"))}</button>
        <button class="btn-secondary" id="ms-online" type="button" style="margin-left:auto">${icon("globe", "ico-sm")} ${escHtml(t("missing.refresh_sources"))}</button>
        <button class="btn-secondary" id="ms-export-ids" type="button" disabled>${icon("file", "ico-sm")} ${escHtml(t("missing.export_ids"))}</button>
        <button class="btn-secondary" id="ms-dl-all" type="button" disabled>${icon("download", "ico-sm")} ${escHtml(t("missing.dl_direct"))}</button>
      </div>
      <div class="item-sub mono-num" id="ms-summary" style="margin-top:8px">${escHtml(t("missing.init_hint"))}</div>
    </div>

    <div id="ms-dl-report"></div>
    <div id="ms-table-wrap"></div>
  `;

  const { epoch } = getViewSession();
  let lastRows = [];

  function renderDownloadReport() {
    if (!isViewActive("missing", epoch)) return;
    const repEl = document.getElementById("ms-dl-report");
    if (!repEl) return;
    if (!lastDownloadReport) {
      repEl.innerHTML = "";
      return;
    }
    const okList = lastDownloadReport.downloaded || [];
    const failList = lastDownloadReport.failed || [];
    repEl.innerHTML = `
      <div class="editorial-panel" style="margin-bottom:14px;border-left:3px solid ${failList.length && !okList.length ? "var(--st-red)" : "var(--st-green)"}">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:${okList.length || failList.length ? "8px" : "0"}">
          <b>${escHtml(t("missing.dl_report_title", { ok: okList.length, fail: failList.length }))}</b>
          <button class="btn-ghost btn-sm" id="ms-dl-rep-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.collapse"))}</button>
        </div>
        ${okList.length ? `
          <div style="margin-bottom:6px">
            ${okList.map((d) => `<div class="item-sub" style="color:var(--st-green)">✓ <code>${escHtml(d.guid)}</code> → <code>${escHtml(d.folder)}</code>${d.matched_via === "migration" ? escHtml(t("missing.dl_migrated", { guid: d.actual_guid || "" })) : ""}</div>`).join("")}
          </div>
        ` : ""}
        ${failList.length ? `
          <div style="display:flex;flex-direction:column;gap:5px;max-height:200px;overflow:auto">
            ${failList.map((f) => `
              <div class="item-sub" style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-top:1px solid var(--pe-rule)">
                <span><code>${escHtml(f.guid)}</code> — <span style="color:var(--st-red)">${escHtml(f.error)}</span></span>
                ${f.url ? `<button type="button" class="link-chip ms-rep-open" data-url="${encodeURIComponent(f.url)}">${icon("external", "ico-sm")} ${escHtml(t("missing.open_browser_dl"))}</button>` : ""}
              </div>
            `).join("")}
          </div>
        ` : ""}
      </div>
    `;
    document.getElementById("ms-dl-rep-close").onclick = () => {
      lastDownloadReport = null;
      repEl.innerHTML = "";
    };
    repEl.querySelectorAll(".ms-rep-open").forEach((b) => {
      b.onclick = () => api("/api/shell/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "open_url", target: decodeURIComponent(b.dataset.url) }),
      });
    });
  }

  renderDownloadReport();

  async function doScan(refresh = false) {
    const seq = ++missingScanSeq;
    const chEl = document.getElementById("ms-chara");
    const coEl = document.getElementById("ms-coord");
    const scEl = document.getElementById("ms-scene");
    const vrEl = document.getElementById("ms-ver");
    const qEl = document.getElementById("ms-q");
    if (!chEl || !coEl || !scEl || !vrEl || !qEl || !container.isConnected) return;

    mState.includeChara = chEl.checked;
    mState.includeCoord = coEl.checked;
    mState.includeScene = scEl.checked;
    mState.onlyVerified = vrEl.checked;
    mState.q = qEl.value;

    const types = [];
    if (mState.includeChara) types.push("chara_f", "chara_m");
    if (mState.includeCoord) types.push("coordinate");
    if (mState.includeScene) types.push("scene");
    if (!types.length) { toast(t("missing.pick_one_type"), "err"); return; }

    const scanBtn = document.getElementById("ms-scan");
    if (refresh && scanBtn) {
      scanBtn.disabled = true;
      scanBtn.textContent = t("missing.scanning");
    }
    try {
      const qs = new URLSearchParams({
        types: types.join(","),
        only_verified: String(mState.onlyVerified),
        q: mState.q,
        refresh: String(refresh),
      });
      const data = await api(`/api/missing/scan?${qs.toString()}`);
      if (seq !== missingScanSeq || !isViewActive("missing", epoch)) return;
      const summaryEl = document.getElementById("ms-summary");
      const wrap = document.getElementById("ms-table-wrap");
      if (!summaryEl || !wrap || !container.isConnected) return;
      if (data.stats) updateStatsUI(data.stats);
      lastRows = data.rows || [];
      const s = data.summary;
      const kkHint = s.kk_skipped_total ? t("missing.summary_kk_hint", { count: s.kk_skipped_total }) : "";
      summaryEl.textContent = t("missing.summary", {
        cards: s.cards_total,
        ref: s.referenced,
        present: s.present,
        missing: s.missing_total,
        kkHint,
        br: data.cache_info.betterrepack,
        ka: data.cache_info.kkarchive,
      });

      const expBtn = document.getElementById("ms-export-ids");
      if (expBtn) expBtn.disabled = lastRows.length === 0;

      const directGuids = lastRows.filter((r) => r.can_auto_download).map((r) => r.guid);
      const dlBtn = document.getElementById("ms-dl-all");
      dlBtn.disabled = directGuids.length === 0;
      dlBtn.innerHTML = `${icon("download", "ico-sm")} ${escHtml(t("missing.dl_direct_count", { count: directGuids.length }))}`;

      const kkSkippedRows = lastRows.filter((r) => r.status === "kk_skipped" && (r.local_paths || []).length);
      const kkPaths = [...new Set(kkSkippedRows.flatMap((r) => r.local_paths || []))];

      if (!lastRows.length) {
        wrap.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--st-green)">${icon("check-circle", "ico-sm")} ${escHtml(t("missing.no_missing"))}</div>`;
        return;
      }

      const kkBanner = kkPaths.length ? `
        <div class="editorial-callout is-amber" style="display:flex;align-items:center;justify-content:space-between;gap:12px">
          <span>${icon("warning", "ico-sm")} ${escHtml(t("missing.kk_banner", { mods: kkSkippedRows.length, files: kkPaths.length }))}</span>
          <button class="btn-primary" id="ms-fix-kk-all" type="button" style="white-space:nowrap">${icon("wrench", "ico-sm")} ${escHtml(t("missing.fix_kk_all", { count: kkPaths.length }))}</button>
        </div>
      ` : "";

      wrap.innerHTML = `
        ${kkBanner}
        <table class="data-table">
          <thead><tr><th>${escHtml(t("missing.col_guid"))}</th><th>${escHtml(t("missing.col_cards"))}</th><th>${escHtml(t("missing.col_status"))}</th><th>${escHtml(t("missing.col_actions"))}</th></tr></thead>
          <tbody>
            ${lastRows.slice(0, 400).map((r) => {
              let statusHtml = `<span class="badge ${r.has_verified ? "b-green" : "b-muted"}">${escHtml(r.has_verified ? t("missing.badge_verified") : t("missing.badge_search"))}</span>`;
              let extraAction = "";
              if (r.status === "kk_skipped") {
                statusHtml = `<span class="badge b-amber" title="${escHtml((r.local_paths || []).join("\n"))}">${escHtml(t("missing.badge_kk_skipped"))}</span>`;
                extraAction = `<button class="btn-primary btn-sm" type="button" data-fix-kk="${encodeURIComponent(JSON.stringify(r.local_paths || []))}">${icon("wrench", "ico-sm")} ${escHtml(t("missing.fix_kk_btn"))}</button>`;
              } else if (r.status === "disabled") {
                statusHtml = `<span class="badge b-muted" title="${escHtml((r.local_paths || []).join("\n"))}">${escHtml(t("missing.badge_disabled"))}</span>`;
              }
              return `
              <tr>
                <td>
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                    <code>${escHtml(r.guid)}</code>
                    <button type="button" class="copy-mini-btn ms-copy-guid" data-guid="${escHtml(r.guid)}" title="${escHtml(t("gallery.copy_guid_tip"))}">${icon("copy", "ico-sm")}</button>
                  </div>
                  <div class="item-sub">${escHtml((r.samples || []).slice(0, 2).join(", "))}</div>
                </td>
                <td class="mono-num"><b>${r.cards}</b></td>
                <td>${statusHtml}</td>
                <td>
                  ${extraAction}
                  ${r.links.map((l) => `<button type="button" class="link-chip" data-url="${encodeURIComponent(l.url)}" title="${escHtml(l.label)}">${icon("external", "ico-sm")} ${escHtml(l.badge)}</button>`).join("")}
                  <button type="button" class="btn-ghost btn-sm" data-add-guid="${encodeURIComponent(r.guid)}">${escHtml(t("missing.add_source"))}</button>
                </td>
              </tr>`;
            }).join("")}
          </tbody>
        </table>
      `;

      async function fixKkPaths(paths) {
        if (!paths.length) return;
        try {
          const res = await runApiJob("/api/kk-compat/apply", { paths });
          toast(t("missing.fix_done", { ok: res.patched_count, fail: res.failed_count }), res.failed_count ? "err" : "ok");
          if (isViewActive("missing", epoch)) doScan(true);
        } catch (e) {
          toast(t("missing.fix_fail", { msg: e.message }), "err");
        }
      }

      const fixAllBtn = document.getElementById("ms-fix-kk-all");
      if (fixAllBtn) fixAllBtn.onclick = () => fixKkPaths(kkPaths);

      wrap.onclick = (e) => {
        const fixBtn = e.target.closest("[data-fix-kk]");
        if (fixBtn) {
          fixKkPaths(JSON.parse(decodeURIComponent(fixBtn.dataset.fixKk)));
          return;
        }
        const copyBtn = e.target.closest(".ms-copy-guid");
        if (copyBtn) {
          copyText(copyBtn.dataset.guid, "GUID", toast);
          return;
        }
        const urlBtn = e.target.closest("[data-url]");
        if (urlBtn) {
          openShell("open_url", decodeURIComponent(urlBtn.dataset.url));
          return;
        }
        const addBtn = e.target.closest("[data-add-guid]");
        if (addBtn) {
          const g = decodeURIComponent(addBtn.dataset.addGuid);
          const mToken = openModal(`
            <h3>${escHtml(t("missing.add_modal_title"))}</h3>
            <div class="item-sub" style="margin-bottom:10px">${escHtml(t("missing.add_modal_sub", { guid: g }))}</div>
            <div style="display:flex;flex-direction:column;gap:8px">
              <input id="ml-label" placeholder="${escHtml(t("missing.add_label_ph"))}" />
              <input id="ml-url" placeholder="https://..." />
            </div>
            <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
              <button class="btn-ghost" id="ml-cancel" type="button">${escHtml(t("common.cancel"))}</button>
              <button class="btn-primary" id="ml-save" type="button">${escHtml(t("common.save"))}</button>
            </div>
          `);
          document.getElementById("ml-cancel").onclick = () => closeModal(mToken);
          document.getElementById("ml-save").onclick = async () => {
            try {
              await api("/api/missing/manual-links", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  guid: g,
                  label: document.getElementById("ml-label").value,
                  url: document.getElementById("ml-url").value,
                }),
              });
              closeModal(mToken);
              toast(t("missing.add_saved"), "ok");
              if (isViewActive("missing", epoch)) doScan(false);
            } catch (e) {
              toast(t("common.save_failed", { msg: e.message }), "err");
            }
          };
        }
      };
    } finally {
      if (scanBtn) {
        scanBtn.disabled = false;
        scanBtn.innerHTML = `${icon("search", "ico-sm")} ${escHtml(t("missing.scan_btn"))}`;
      }
    }
  }

  document.getElementById("ms-scan").onclick = () => doScan(true).catch((e) => toast(e.message, "err"));
  document.getElementById("ms-ver").onchange = () => doScan(false).catch((e) => toast(e.message, "err"));
  document.getElementById("ms-q").onkeydown = (e) => {
    if (e.key === "Enter") doScan(false).catch((err) => toast(err.message, "err"));
  };
  document.getElementById("ms-online").onclick = async () => {
    try {
      const { job_id } = await api("/api/missing/online-lookup", { method: "POST" });
      const res = await runJob(job_id);
      toast(t("missing.online_done", { br: res.betterrepack, ka: res.kkarchive }), "ok");
      if (isViewActive("missing", epoch)) doScan(false);
    } catch (e) {
      toast(t("missing.online_fail", { msg: e.message }), "err");
    }
  };
  document.getElementById("ms-export-ids").onclick = () => {
    if (!lastRows.length) return;
    const statusLabel = {
      missing: t("gallery.st_missing"),
      kk_skipped: t("gallery.st_kk_skipped"),
      disabled: t("gallery.st_disabled"),
    };
    openModal(`
      <h3>${escHtml(t("missing.export_title", { count: lastRows.length }))}</h3>
      <p class="item-sub" style="margin-bottom:12px">${escHtml(t("missing.export_desc"))}</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button class="btn-primary" id="exp-txt" type="button">${icon("download", "ico-sm")} ${escHtml(t("missing.export_txt"))}</button>
        <button class="btn-secondary" id="exp-csv" type="button">${icon("download", "ico-sm")} ${escHtml(t("missing.export_csv"))}</button>
        <button class="btn-ghost" id="exp-copy" type="button">${icon("copy", "ico-sm")} ${escHtml(t("missing.export_copy"))}</button>
      </div>
      <div style="text-align:right">
        <button class="btn-ghost" id="exp-close" type="button">${escHtml(t("common.close"))}</button>
      </div>
    `);
    const triggerDownload = (filename, content, mime) => {
      const blob = new Blob([content], { type: mime });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    };
    document.getElementById("exp-txt").onclick = () => {
      triggerDownload("missing_modids.txt", lastRows.map((r) => r.guid).join("\n"), "text/plain;charset=utf-8");
      toast(t("missing.export_txt_toast", { count: lastRows.length }), "ok");
    };
    document.getElementById("exp-csv").onclick = () => {
      const escCsv = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
      const lines = [t("missing.export_csv_header")];
      for (const r of lastRows) {
        lines.push([escCsv(r.guid), r.cards, escCsv(statusLabel[r.status] || r.status), escCsv((r.samples || []).join(" / "))].join(","));
      }
      triggerDownload("missing_modids.csv", "\ufeff" + lines.join("\n"), "text/csv;charset=utf-8");
      toast(t("missing.export_csv_toast", { count: lastRows.length }), "ok");
    };
    document.getElementById("exp-copy").onclick = () => copyText(lastRows.map((r) => r.guid).join("\n"), t("missing.export_copy_label", { count: lastRows.length }), toast);
    document.getElementById("exp-close").onclick = closeModal;
  };

  document.getElementById("ms-dl-all").onclick = async () => {
    const guids = lastRows.filter((r) => r.can_auto_download).map((r) => r.guid);
    if (!guids.length) return;
    try {
      const { job_id } = await api("/api/missing/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ guids }),
      });
      const res = await runJob(job_id);
      const okN = (res.downloaded || []).length;
      const failList = res.failed || [];
      lastDownloadReport = res;
      toast(t("missing.dl_done", { ok: okN, fail: failList.length }), failList.length && !okN ? "err" : "ok");
      if (isViewActive("missing", epoch)) {
        renderDownloadReport();
        if (document.getElementById("ms-chara")) {
          await doScan(true);
        }
      }
    } catch (e) {
      toast(t("missing.dl_fail", { msg: e.message }), "err");
    }
  };

  const hasIndex = (state.stats?.mods_total || 0) > 0 || (state.stats?.chara_f || 0) > 0;
  doScan(!redirectedFromGallery && !hasIndex).catch((e) => toast(e.message, "err"));
}
