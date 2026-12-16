import { api, closeModal, escHtml, getViewSession, humanSize, isViewActive, openModal, runJob, state, toast } from "/web/app.js";
import { getBackupRoot, renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

let tab = "kk_compat";
let convPaths = [];
let kkPlan = null;
let lastKkApplyReport = null;
let kkFilter = "all";
const kkSelected = new Set();

export function renderConvertView(container) {
  const headerHtml = renderChapterHeader({
    num: "06",
    eyebrow: t("view.convert.eyebrow"),
    title: t("view.convert.title"),
    subtitle: t("view.convert.sub"),
  });

  container.innerHTML = `
    ${headerHtml}
    <div class="ed-tabs">
      <button class="ed-tab ${tab === "kk_compat" ? "active" : ""}" data-tab="kk_compat" type="button">${icon("wrench", "ico-sm")} ${escHtml(t("convert.tab_kk"))}</button>
      <button class="ed-tab ${tab === "card_convert" ? "active" : ""}" data-tab="card_convert" type="button">${icon("convert", "ico-sm")} ${escHtml(t("convert.tab_card"))}</button>
    </div>
    <div id="conv-tab-body"></div>
  `;

  container.querySelectorAll("[data-tab]").forEach((b) => {
    b.onclick = () => {
      tab = b.dataset.tab;
      renderConvertView(container);
    };
  });

  const body = document.getElementById("conv-tab-body");
  if (tab === "kk_compat") renderKkCompatTab(body);
  else renderCardConvertTab(body);
}

function renderKkCompatTab(body) {
  const backupRoot = getBackupRoot(state);
  body.innerHTML = `
    <div class="editorial-callout">
      <b>${escHtml(t("convert.kk_callout_title"))}</b>${escHtml(t("convert.kk_callout_desc", { root: backupRoot }))}
    </div>
    <div class="sticky-toolbar">
      <div class="toolbar">
        <button class="btn-primary" id="kk-scan" type="button">${icon("search", "ico-sm")} ${escHtml(t("convert.kk_scan"))}</button>
        <select id="kk-filter">
          <option value="all" ${kkFilter === "all" ? "selected" : ""}>${escHtml(t("convert.kk_filter_all"))}</option>
          <option value="referenced" ${kkFilter === "referenced" ? "selected" : ""}>${escHtml(t("convert.kk_filter_ref"))}</option>
          <option value="safe" ${kkFilter === "safe" ? "selected" : ""}>${escHtml(t("convert.kk_filter_safe"))}</option>
          <option value="risky" ${kkFilter === "risky" ? "selected" : ""}>${escHtml(t("convert.kk_filter_risky"))}</option>
        </select>
        <button class="btn-ghost" id="kk-sel-safe" type="button" ${kkPlan ? "" : "disabled"}>${escHtml(t("convert.kk_sel_safe"))}</button>
        <button class="btn-ghost" id="kk-sel-all" type="button" ${kkPlan ? "" : "disabled"}>${escHtml(t("convert.kk_sel_all"))}</button>
        <button class="btn-ghost" id="kk-sel-none" type="button" ${kkPlan ? "" : "disabled"}>${escHtml(t("common.clear"))}</button>
        <button class="btn-primary" id="kk-apply" type="button" style="margin-left:auto" disabled>${icon("wrench", "ico-sm")} ${escHtml(t("convert.kk_apply", { count: 0 }))}</button>
      </div>
      <div class="item-sub mono-num" id="kk-summary" style="margin-top:8px">${escHtml(t("convert.kk_init_hint"))}</div>
    </div>
    <div id="kk-result"></div>
  `;

  function getFilteredItems() {
    if (!kkPlan) return [];
    return (kkPlan.items || []).filter((it) => {
      if (kkFilter === "referenced") return it.card_count > 0;
      if (kkFilter === "safe") return it.risk === "safe";
      if (kkFilter === "risky") return it.risk !== "safe";
      return true;
    });
  }

  function updateApplyBtn() {
    const btn = document.getElementById("kk-apply");
    if (!btn) return;
    btn.disabled = kkSelected.size === 0;
    btn.innerHTML = `${icon("wrench", "ico-sm")} ${escHtml(t("convert.kk_apply", { count: kkSelected.size }))}`;
  }

  function renderKkApplyReport() {
    if (!isViewActive("convert") || !lastKkApplyReport) return;
    const resEl = document.getElementById("kk-result");
    if (!resEl) return;
    const res = lastKkApplyReport;
    resEl.innerHTML = `
      <div class="editorial-panel">
        <h3 style="margin-top:0;font-family:var(--font-serif)">${icon("check-circle", "ico-sm")} ${escHtml(t("convert.kk_done_title", { ok: res.patched_count, skip: res.skipped_count, fail: res.failed_count }))}</h3>
        <div class="item-sub" style="margin-bottom:8px">${escHtml(res.restart_hint)}</div>
        ${res.backup_session ? `
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
            <span class="item-sub">${escHtml(t("convert.kk_backup_dir"))}<code>${escHtml(res.backup_session)}</code></span>
            <button class="btn-secondary" id="kk-open-bk" type="button">${icon("folder", "ico-sm")} ${escHtml(t("convert.kk_open_backup"))}</button>
          </div>` : ""}
        ${(res.failed || []).length ? `
          <div class="editorial-callout is-amber" style="margin-top:8px">
            <b>${escHtml(t("convert.kk_failed_items"))}</b><br/>
            ${res.failed.map((f) => `${escHtml(f.name)}: ${escHtml(f.error)}`).join("<br/>")}
          </div>` : ""}
      </div>
    `;
    const openBk = document.getElementById("kk-open-bk");
    if (openBk) {
      openBk.onclick = () => api("/api/shell/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "open_dir", target: res.backup_session }),
      });
    }
  }

  function renderPlanTable() {
    if (!isViewActive("convert")) return;
    const resEl = document.getElementById("kk-result");
    const sumEl = document.getElementById("kk-summary");
    if (!resEl || !sumEl || !kkPlan) return;
    const s = kkPlan.summary;
    sumEl.textContent = t("convert.kk_summary", {
      total: s.total,
      safe: s.safe,
      caution: s.caution,
      conflict: s.conflict,
      ref: s.referenced_mods,
    });

    const bSafe = document.getElementById("kk-sel-safe");
    const bAll = document.getElementById("kk-sel-all");
    const bNone = document.getElementById("kk-sel-none");
    if (bSafe) bSafe.disabled = !kkPlan.items.length;
    if (bAll) bAll.disabled = !kkPlan.items.length;
    if (bNone) bNone.disabled = !kkPlan.items.length;

    const items = getFilteredItems();
    if (!items.length) {
      resEl.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--st-green)">${icon("check-circle", "ico-sm")} ${escHtml(t("convert.kk_empty"))}</div>`;
      updateApplyBtn();
      return;
    }

    const riskBadge = {
      safe: ["b-green", t("convert.risk_safe")],
      caution: ["b-amber", t("convert.risk_caution")],
      conflict: ["b-red", t("convert.risk_conflict")],
    };

    resEl.innerHTML = `
      <table class="data-table">
        <thead><tr><th style="width:34px"></th><th>${escHtml(t("convert.col_pkg"))}</th><th>GUID</th><th>${escHtml(t("convert.col_cards"))}</th><th>${escHtml(t("convert.col_risk"))}</th><th>${escHtml(t("convert.col_game"))}</th></tr></thead>
        <tbody>
          ${items.map((it) => {
            const [rcls, rtxt] = riskBadge[it.risk] || ["b-muted", it.risk];
            const checked = kkSelected.has(it.path) ? "checked" : "";
            const samples = (it.sample_cards || []).join(", ");
            return `
            <tr>
              <td><input type="checkbox" class="kk-chk" data-path="${encodeURIComponent(it.path)}" ${checked} /></td>
              <td>
                <div><b>${escHtml(it.name)}</b> <span class="item-sub mono-num">${humanSize(it.size)}</span></div>
                <div class="item-sub mono-num">${escHtml(it.rel_path)}</div>
              </td>
              <td><code>${escHtml(it.guid || "-")}</code></td>
              <td class="mono-num">${it.card_count > 0 ? `<span class="badge b-indigo" title="${escHtml(samples)}">${escHtml(t("convert.cards_count", { count: it.card_count }))}</span>` : `<span class="item-sub">0</span>`}</td>
              <td>
                <span class="badge ${rcls}">${escHtml(rtxt)}</span>
                <div class="item-sub">${escHtml(it.risk_reason)}</div>
              </td>
              <td class="item-sub">${escHtml(it.game)}</td>
            </tr>`;
          }).join("")}
        </tbody>
      </table>
    `;

    resEl.querySelectorAll(".kk-chk").forEach((chk) => {
      chk.onchange = () => {
        const p = decodeURIComponent(chk.dataset.path);
        if (chk.checked) kkSelected.add(p);
        else kkSelected.delete(p);
        updateApplyBtn();
      };
    });
    updateApplyBtn();
  }

  async function doScan() {
    const { epoch } = getViewSession();
    try {
      const { job_id } = await api("/api/kk-compat/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ include_disabled: false, refresh: true }),
      });
      kkPlan = await runJob(job_id);
      lastKkApplyReport = null;
      kkSelected.clear();
      for (const it of kkPlan.items || []) {
        if (it.default_selected) kkSelected.add(it.path);
      }
      if (isViewActive("convert", epoch)) {
        renderPlanTable();
      } else {
        toast(t("convert.kk_bg_ready", { count: kkPlan?.summary?.total || 0 }), "ok");
      }
    } catch (e) {
      toast(t("convert.kk_scan_fail", { msg: e.message }), "err");
    }
  }

  document.getElementById("kk-scan").onclick = doScan;
  document.getElementById("kk-filter").onchange = (e) => {
    kkFilter = e.target.value;
    renderPlanTable();
  };
  document.getElementById("kk-sel-safe").onclick = () => {
    kkSelected.clear();
    for (const it of kkPlan?.items || []) {
      if (it.risk === "safe") kkSelected.add(it.path);
    }
    renderPlanTable();
  };
  document.getElementById("kk-sel-all").onclick = () => {
    for (const it of getFilteredItems()) kkSelected.add(it.path);
    renderPlanTable();
  };
  document.getElementById("kk-sel-none").onclick = () => {
    kkSelected.clear();
    renderPlanTable();
  };

  document.getElementById("kk-apply").onclick = () => {
    const paths = [...kkSelected];
    if (!paths.length) return;
    const itemsMap = new Map((kkPlan?.items || []).map((x) => [x.path, x]));
    const riskyCount = paths.filter((p) => itemsMap.get(p)?.risk !== "safe").length;
    const warnNote = riskyCount
      ? `<div class="editorial-callout is-amber" style="margin-bottom:10px">${icon("warning", "ico-sm")} ${escHtml(t("convert.kk_risky_warn", { count: riskyCount }))}</div>`
      : "";
    openModal(`
      <h3>${escHtml(t("convert.kk_modal_title"))}</h3>
      ${warnNote}
      <div class="item-sub" style="margin-bottom:14px">
        ${escHtml(t("convert.kk_modal_desc", { count: paths.length, root: getBackupRoot(state) }))}
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px">
        <button class="btn-ghost" id="kk-m-cancel" type="button">${escHtml(t("common.cancel"))}</button>
        <button class="btn-primary" id="kk-m-go" type="button">${escHtml(t("convert.kk_modal_ok"))}</button>
      </div>
    `);
    document.getElementById("kk-m-cancel").onclick = closeModal;
    document.getElementById("kk-m-go").onclick = async () => {
      const { epoch } = getViewSession();
      closeModal();
      try {
        const { job_id } = await api("/api/kk-compat/apply", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ paths }),
        });
        const res = await runJob(job_id);
        toast(
          t("convert.kk_done_title", { ok: res.patched_count, skip: res.skipped_count, fail: res.failed_count }),
          res.failed_count ? "err" : "ok"
        );
        lastKkApplyReport = res;
        kkPlan = null;
        kkSelected.clear();
        if (isViewActive("convert", epoch)) {
          renderKkApplyReport();
          updateApplyBtn();
        }
      } catch (e) {
        toast(t("convert.kk_fail", { msg: e.message }), "err");
      }
    };
  };

  if (kkPlan) renderPlanTable();
  else if (lastKkApplyReport) renderKkApplyReport();
  else doScan();
}

function renderCardConvertTab(body) {
  body.innerHTML = `
    <div class="editorial-callout is-amber">
      <b>${escHtml(t("convert.card_callout_title"))}</b>${escHtml(t("convert.card_callout_desc"))}
    </div>
    <div class="editorial-panel" style="margin-bottom:14px">
      <div class="toolbar" style="margin-bottom:8px">
        <button class="btn-secondary" id="cv-pick" type="button">${icon("file", "ico-sm")} ${escHtml(t("convert.card_pick"))}</button>
        <select id="cv-target">
          <option value="KKS">${escHtml(t("convert.card_to_kks"))}</option>
          <option value="KK">${escHtml(t("convert.card_to_kk"))}</option>
        </select>
        <button class="btn-primary" id="cv-apply" type="button" ${convPaths.length ? "" : "disabled"}>${icon("convert", "ico-sm")} ${escHtml(t("convert.card_apply", { count: convPaths.length }))}</button>
      </div>
      <div class="item-sub" id="cv-list">${escHtml(t("convert.card_none"))}</div>
    </div>
    <div id="cv-result"></div>
  `;

  async function refreshPreview() {
    if (!convPaths.length) return;
    const { epoch } = getViewSession();
    const targetEl = document.getElementById("cv-target");
    if (!targetEl) return;
    const target = targetEl.value;
    const res = await api("/api/convert/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths: convPaths, target }),
    });
    if (!isViewActive("convert", epoch)) return;
    const applyEl = document.getElementById("cv-apply");
    const listEl = document.getElementById("cv-list");
    const resEl = document.getElementById("cv-result");
    if (!applyEl || !listEl || !resEl) return;
    applyEl.disabled = false;
    applyEl.innerHTML = `${icon("convert", "ico-sm")} ${escHtml(t("convert.card_apply", { count: convPaths.length }))}`;
    listEl.textContent = t("convert.card_selected", { count: convPaths.length });
    resEl.innerHTML = `
      <table class="data-table">
        <thead><tr><th>${escHtml(t("convert.col_filename"))}</th><th>${escHtml(t("convert.col_cur_ver"))}</th><th>${escHtml(t("convert.col_status"))}</th><th>${escHtml(t("convert.col_note"))}</th></tr></thead>
        <tbody>
          ${res.items.map((it) => `<tr><td>${escHtml(it.name)}</td><td>${escHtml(it.game || "-")}</td><td><span class="badge ${it.status === "ready" ? "b-green" : "b-muted"}">${escHtml(it.status)}</span></td><td>${escHtml(it.reason)}</td></tr>`).join("")}
        </tbody>
      </table>
    `;
  }

  document.getElementById("cv-pick").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/dialog/pick", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "cards" }),
      });
      if (res.busy) { toast(t("common.file_dialog_busy"), "info"); return; }
      if (res.paths?.length) { convPaths = res.paths; refreshPreview().catch((err) => toast(err.message, "err")); }
    } catch (err) {
      toast(t("common.open_dialog_fail", { msg: err.message }), "err");
    } finally {
      btn.disabled = false;
    }
  };
  document.getElementById("cv-target").onchange = () => refreshPreview().catch(() => {});

  document.getElementById("cv-apply").onclick = async () => {
    const { epoch } = getViewSession();
    const target = document.getElementById("cv-target").value;
    try {
      const res = await api("/api/convert/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paths: convPaths, target }),
      });
      toast(t("convert.card_done", { ok: res.converted, fail: res.failed }), "ok");
      if (!isViewActive("convert", epoch)) return;
      const resEl = document.getElementById("cv-result");
      if (!resEl) return;
      resEl.innerHTML = `
        <div class="item-sub" style="margin-bottom:8px">${escHtml(t("convert.card_out_dir"))}<code>${escHtml(res.output_dir)}</code></div>
        <table class="data-table">
          <thead><tr><th>${escHtml(t("convert.col_filename"))}</th><th>${escHtml(t("convert.col_dir"))}</th><th>${escHtml(t("convert.col_verdict"))}</th><th>${escHtml(t("convert.col_output"))}</th></tr></thead>
          <tbody>
            ${res.results.map((r) => `<tr><td>${escHtml(r.name)}</td><td>${escHtml(r.from || "-")} → ${escHtml(r.target || target)}</td><td><span class="badge ${r.verdict === "pass" ? "b-green" : "b-amber"}">${escHtml(r.verdict)}</span></td><td class="item-sub mono-num">${escHtml(r.output || r.error || "")}</td></tr>`).join("")}
          </tbody>
        </table>
      `;
    } catch (e) {
      toast(t("convert.card_fail", { msg: e.message }), "err");
    }
  };
}
