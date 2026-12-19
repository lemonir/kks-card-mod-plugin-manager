import { api, closeModal, escHtml, getViewSession, humanSize, isViewActive, openModal, runJob, state, toast } from "/web/app.js";
import { attachEditorialCombobox, closeEditorialCombobox, copyText, getBackupRoot, renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

let tab = "organize";

let orgKind = "zipmods";
let orgMode = "move";
let orgSrc = "";
let orgDst = "";
let orgScope = "root_only";
let orgMoveUnclassified = false;
let orgPlan = null;
let orgSelected = new Set();
let orgUnclassSelected = new Set();
let orgUcAuthorVal = "";
let orgViewTab = "place";
let orgPage = 1;
let orgQuery = "";
const ORG_PAGE_SIZE = 50;

let ddScope = "mods";
let ddStrategy = "content_hash";
let dedupPlan = null;
let ddPage = 1;
let ddPageSize = 20;
let ddFilter = "all";
let ddQuery = "";
let ddSelections = [];

let crPlan = null;
let crIncludeAuthor = false;
let crOnlyGeneric = true;
let crFolder = "";
let crTierFilter = "all";
let crQuery = "";
let crPage = 1;
const CR_PAGE_SIZE = 40;
let crEdited = new Map();

function formatVersion(v) {
  const clean = String(v || "").trim().replace(/^[vVrR]+/, "");
  return clean ? `v${clean}` : "";
}

function formatItemMeta(it) {
  const parts = [];
  const fv = formatVersion(it.version);
  if (fv) parts.push(fv);
  if (it.zip_date) parts.push(it.zip_date);
  if (it.format) parts.push(it.format);
  parts.push(humanSize(it.size));
  return parts.join(" · ");
}

function openCardPreviewModal({ path, title, subtitle = "" }) {
  const src = `/api/thumb?path=${encodeURIComponent(path)}`;
  openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px">
      <h3 style="margin:0;font-size:16px;word-break:break-all">${escHtml(title || path)}</h3>
      <button class="btn-ghost" id="card-zoom-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
    </div>
    <img class="card-zoom-img" src="${src}" alt="${escHtml(title || "card")}" />
    ${subtitle ? `<div class="item-sub" style="margin-bottom:6px">${escHtml(subtitle)}</div>` : ""}
    <div class="item-sub" style="word-break:break-all">${escHtml(t("organize.card_path", { path }))}</div>
  `);
  document.getElementById("card-zoom-close").onclick = closeModal;
}

export function renderOrganizeView(container) {
  const pc = state.config.paths;
  if (!orgSrc) orgSrc = pc.mods_import_target;
  if (!orgDst) orgDst = pc.mods_import_target;
  if (["organize", "dedup", "rename"].includes(state.pendingOrganizeTab)) {
    tab = state.pendingOrganizeTab;
    state.pendingOrganizeTab = null;
  }

  const headerHtml = renderChapterHeader({
    num: "03",
    eyebrow: t("view.organize.eyebrow"),
    title: t("view.organize.title"),
    subtitle: t("view.organize.sub"),
  });

  container.innerHTML = `
    ${headerHtml}
    <div class="ed-tabs">
      <button class="ed-tab ${tab === "organize" ? "active" : ""}" data-tab="organize" type="button">${icon("folder", "ico-sm")} ${escHtml(t("organize.tab_organize"))}</button>
      <button class="ed-tab ${tab === "dedup" ? "active" : ""}" data-tab="dedup" type="button">${icon("layers", "ico-sm")} ${escHtml(t("organize.tab_dedup"))}</button>
      <button class="ed-tab ${tab === "rename" ? "active" : ""}" data-tab="rename" type="button">${icon("edit", "ico-sm")} ${escHtml(t("organize.tab_rename"))}</button>
    </div>
    <div id="org-body"></div>
  `;
  container.querySelectorAll("[data-tab]").forEach((b) => {
    b.onclick = () => { tab = b.dataset.tab; renderOrganizeView(container); };
  });

  const body = document.getElementById("org-body");
  if (tab === "organize") renderOrganizeTab(body, pc);
  else if (tab === "dedup") renderDedupTab(body);
  else renderCoordRenameTab(body);
}

function renderOrganizeTab(body, pc) {
  const defaults = {
    zipmods: [pc.mods_import_target, pc.mods_import_target],
    chara_f: [pc.chara_female_dir, pc.chara_female_dir],
    chara_m: [pc.chara_male_dir, pc.chara_male_dir],
    coordinate: [pc.coordinate_dir, pc.coordinate_dir],
  };

  body.innerHTML = `
    <div class="editorial-panel" style="margin-bottom:14px">
      <div class="toolbar" style="margin-bottom:10px">
        <select id="org-kind">
          <option value="zipmods" ${orgKind === "zipmods" ? "selected" : ""}>${escHtml(t("organize.kind_zipmods"))}</option>
          <option value="chara_f" ${orgKind === "chara_f" ? "selected" : ""}>${escHtml(t("organize.kind_chara_f"))}</option>
          <option value="chara_m" ${orgKind === "chara_m" ? "selected" : ""}>${escHtml(t("organize.kind_chara_m"))}</option>
          <option value="coordinate" ${orgKind === "coordinate" ? "selected" : ""}>${escHtml(t("organize.kind_coord"))}</option>
        </select>
        <select id="org-mode">
          <option value="move" ${orgMode === "move" ? "selected" : ""}>${escHtml(t("organize.mode_move"))}</option>
          <option value="copy" ${orgMode === "copy" ? "selected" : ""}>${escHtml(t("organize.mode_copy"))}</option>
        </select>
        <select id="org-scope">
          <option value="root_only" ${orgScope === "root_only" ? "selected" : ""}>${escHtml(t("organize.scope_root"))}</option>
          <option value="root_and_unclassified" ${orgScope === "root_and_unclassified" ? "selected" : ""}>${escHtml(t("organize.scope_root_unclass"))}</option>
          <option value="all_subdirs" ${orgScope === "all_subdirs" ? "selected" : ""}>${escHtml(t("organize.scope_all"))}</option>
        </select>
        <span class="badge b-amber" id="org-redline">${icon("shield", "ico-sm")} ${escHtml(t("organize.redline_move"))}</span>
      </div>

      <div class="toolbar" style="margin-bottom:10px">
        <label style="font-size:12.5px;display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="org-move-unclass" ${orgMoveUnclassified ? "checked" : ""} />
          <span>${escHtml(t("organize.move_unclass"))}</span>
        </label>
      </div>

      <div id="org-scope-warn" class="editorial-callout is-amber ${orgScope === "all_subdirs" ? "" : "hidden"}">
        ${icon("warning", "ico-sm")} ${escHtml(t("organize.scope_all_warn"))}
      </div>

      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <div>
          <div class="item-sub" style="margin-bottom:3px">${escHtml(t("organize.src_dir"))}</div>
          <div style="display:flex;gap:6px"><input id="org-src" style="flex:1" value="${escHtml(orgSrc)}" /><button class="btn-ghost" id="org-pick-src" type="button">${escHtml(t("common.browse"))}</button></div>
        </div>
        <div>
          <div class="item-sub" style="margin-bottom:3px">${escHtml(t("organize.dst_dir"))}</div>
          <div style="display:flex;gap:6px"><input id="org-dst" style="flex:1" value="${escHtml(orgDst)}" /><button class="btn-ghost" id="org-pick-dst" type="button">${escHtml(t("common.browse"))}</button></div>
        </div>
      </div>

      <div style="margin-top:12px;display:flex;gap:8px;align-items:center">
        <button class="btn-secondary" id="org-preview" type="button">${icon("search", "ico-sm")} ${escHtml(t("organize.preview_btn"))}</button>
        <button class="btn-primary" id="org-apply" type="button" ${orgSelected.size ? "" : "disabled"}>${icon("check", "ico-sm")} ${escHtml(t("organize.apply_btn", { count: orgSelected.size }))}</button>
      </div>
    </div>
    <div id="org-result"></div>
  `;

  const kindSel = document.getElementById("org-kind");
  const modeSel = document.getElementById("org-mode");
  const redline = document.getElementById("org-redline");
  const srcInp = document.getElementById("org-src");
  const dstInp = document.getElementById("org-dst");
  const scopeSel = document.getElementById("org-scope");
  const unclassChk = document.getElementById("org-move-unclass");
  const scopeWarn = document.getElementById("org-scope-warn");

  function syncModeLock() {
    const isMod = kindSel.value === "zipmods";
    if (isMod) {
      modeSel.value = "move";
      orgMode = "move";
      modeSel.disabled = true;
      redline.classList.remove("hidden");
    } else {
      modeSel.disabled = false;
      redline.classList.add("hidden");
    }
  }
  syncModeLock();

  function updateApplyBtn() {
    const applyBtn = document.getElementById("org-apply");
    if (!applyBtn) return;
    applyBtn.disabled = orgSelected.size === 0;
    applyBtn.innerHTML = `${icon("check", "ico-sm")} ${escHtml(t("organize.apply_btn", { count: orgSelected.size }))}`;
  }

  function renderPlanResult() {
    if (!isViewActive("organize")) return;
    const resEl = document.getElementById("org-result");
    if (!resEl) return;
    if (!orgPlan) {
      resEl.innerHTML = "";
      orgSelected.clear();
      updateApplyBtn();
      return;
    }
    updateApplyBtn();

    const isCardKind = orgPlan.kind !== "zipmods";
    const allPlace = orgPlan.rows.filter((r) => r.action === "place");
    const allUnclass = orgPlan.rows.filter((r) => r.action === "skip_unclassified");
    if (!isCardKind && orgViewTab === "unclassified") orgViewTab = "place";

    const viewSwitchHtml = isCardKind && allUnclass.length ? `
      <div class="ed-tabs" style="margin-bottom:8px">
        <button class="ed-tab ${orgViewTab === "place" ? "active" : ""}" data-org-view="place" type="button">${escHtml(t("organize.tab_place", { count: allPlace.length }))}</button>
        <button class="ed-tab ${orgViewTab === "unclassified" ? "active" : ""}" data-org-view="unclassified" type="button">${escHtml(t("organize.tab_unclass", { count: allUnclass.length }))}</button>
      </div>
    ` : "";

    resEl.innerHTML = `
      <div class="sticky-toolbar">
        <div class="toolbar">
          <div class="item-sub mono-num" id="org-plan-stats">
            ${escHtml(t("organize.plan_stats", {
              total: orgPlan.total,
              toPlace: orgPlan.to_place,
              selected: orgSelected.size,
              inPlace: orgPlan.in_place,
              skipped: orgPlan.skipped_unclassified || 0,
              bad: orgPlan.unparsable,
            }))}
          </div>
          <input id="org-filter-q" data-global-search placeholder="${escHtml(t("organize.filter_placeholder"))}" value="${escHtml(orgQuery)}" style="margin-left:auto;width:240px" />
        </div>
        ${viewSwitchHtml}
      </div>
      <div id="org-table-region"></div>
    `;

    resEl.querySelectorAll("[data-org-view]").forEach((btn) => {
      btn.onclick = () => {
        orgViewTab = btn.dataset.orgView;
        orgPage = 1;
        renderPlanResult();
      };
    });

    const qInp = document.getElementById("org-filter-q");
    qInp.oninput = (e) => {
      orgQuery = e.target.value;
      orgPage = 1;
      renderTableRegion();
    };

    function renderTableRegion() {
      closeEditorialCombobox();
      const reg = document.getElementById("org-table-region");
      if (!reg) return;
      updateApplyBtn();
      const statsEl = document.getElementById("org-plan-stats");
      if (statsEl) {
        statsEl.textContent = t("organize.plan_stats", {
          total: orgPlan.total,
          toPlace: orgPlan.to_place,
          selected: orgSelected.size,
          inPlace: orgPlan.in_place,
          skipped: orgPlan.skipped_unclassified || 0,
          bad: orgPlan.unparsable,
        });
      }

      const baseList = orgViewTab === "unclassified" ? allUnclass : allPlace;

      const ql = orgQuery.trim().toLowerCase();
      const filtered = ql
        ? baseList.filter((r) =>
            r.name.toLowerCase().includes(ql) ||
            r.author.toLowerCase().includes(ql) ||
            r.folder.toLowerCase().includes(ql) ||
            (r.src_rel_dir || "").toLowerCase().includes(ql)
          )
        : baseList;
      const totalPages = Math.max(1, Math.ceil(filtered.length / ORG_PAGE_SIZE));
      if (orgPage > totalPages) orgPage = totalPages;
      const start = (orgPage - 1) * ORG_PAGE_SIZE;
      const pageRows = filtered.slice(start, start + ORG_PAGE_SIZE);

      const srcDirs = Object.entries(orgPlan.by_source_dir || {});
      const filteredSelCount = filtered.filter((r) => orgSelected.has(r.source)).length;
      const srcChipsHtml = orgViewTab === "place" && srcDirs.length ? `
        <div class="editorial-panel" style="padding:10px 12px;margin-bottom:10px">
          <div class="dd-action-bar" style="margin-bottom:${srcDirs.length > 1 ? "8px" : "0"}">
            <span class="dd-group-label">${escHtml(t("organize.src_dir_chips"))}</span>
            <button class="btn-ghost btn-sm" id="org-sel-all" type="button">${escHtml(ql ? t("organize.sel_filtered", { sel: filteredSelCount, total: filtered.length }) : t("organize.sel_all_cnt", { sel: orgSelected.size, total: allPlace.length }))}</button>
            <button class="btn-ghost btn-sm" id="org-sel-none" type="button">${escHtml(t("common.select_none"))}</button>
            <button class="btn-ghost btn-sm" id="org-sel-page-on" type="button">${escHtml(t("organize.page_on"))}</button>
            <button class="btn-ghost btn-sm" id="org-sel-page-off" type="button">${escHtml(t("organize.page_off"))}</button>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:6px">
            ${srcDirs.map(([dir, totalInDir]) => {
              const itemsInDir = allPlace.filter((r) => (r.src_rel_dir || "") === dir);
              const checkedInDir = itemsInDir.filter((r) => orgSelected.has(r.source)).length;
              const allChecked = checkedInDir === itemsInDir.length && itemsInDir.length > 0;
              const isPartial = checkedInDir > 0 && !allChecked;
              const label = dir ? dir : t("common.root_dir");
              return `
                <label class="dir-chip ${allChecked ? "is-checked" : (isPartial ? "is-partial" : "")}">
                  <input type="checkbox" class="org-dir-chk" data-dir="${escHtml(dir)}" ${allChecked ? "checked" : ""} />
                  <span>${escHtml(label)} <span class="mono-num">(${checkedInDir}/${totalInDir})</span></span>
                </label>
              `;
            }).join("")}
          </div>
        </div>
      ` : "";

      const unclassFilteredSel = filtered.filter((r) => orgUnclassSelected.has(r.source)).length;
      const unclassBarHtml = orgViewTab === "unclassified" && allUnclass.length ? `
        <div class="editorial-panel" style="padding:10px 12px;margin-bottom:10px">
          <div class="dd-action-bar">
            <button class="btn-ghost btn-sm" id="org-uc-sel-all" type="button">${escHtml(ql ? t("organize.sel_filtered", { sel: unclassFilteredSel, total: filtered.length }) : t("organize.sel_all_cnt", { sel: orgUnclassSelected.size, total: allUnclass.length }))}</button>
            <button class="btn-ghost btn-sm" id="org-uc-sel-none" type="button">${escHtml(t("common.select_none"))}</button>
            <button class="btn-ghost btn-sm" id="org-uc-page-on" type="button">${escHtml(t("organize.page_on"))}</button>
            <span class="dd-divider"></span>
            <input id="org-uc-author" value="${escHtml(orgUcAuthorVal)}" placeholder="${escHtml(t("organize.uc_author_placeholder"))}" style="width:190px" />
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
              <input type="checkbox" id="org-uc-move" checked />
              <span>${escHtml(t("organize.uc_move"))}</span>
            </label>
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
              <input type="checkbox" id="org-uc-write" />
              <span>${escHtml(t("organize.uc_write"))}</span>
            </label>
            <button class="btn-primary btn-sm" id="org-uc-apply" type="button" style="margin-left:auto" ${orgUnclassSelected.size ? "" : "disabled"}>${icon("check", "ico-sm")} ${escHtml(t("organize.uc_apply", { count: orgUnclassSelected.size }))}</button>
          </div>
        </div>
      ` : "";

      const colSpan = 1 + (isCardKind ? 1 : 0) + 5;

      reg.innerHTML = `
        ${srcChipsHtml}
        ${unclassBarHtml}
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:36px">${escHtml(t("organize.col_sel"))}</th>
              ${isCardKind ? `<th style="width:58px">${escHtml(t("organize.col_preview"))}</th>` : ""}
              <th>${escHtml(t("organize.col_filename"))}</th>
              <th>${escHtml(t("organize.col_src"))}</th>
              <th>${escHtml(t("organize.col_author"))}</th>
              <th>${escHtml(orgViewTab === "unclassified" ? t("organize.col_status") : t("organize.col_target"))}</th>
              <th>${escHtml(t("organize.col_size"))}</th>
            </tr>
          </thead>
          <tbody>
            ${pageRows.map((r) => {
              const checked = orgViewTab === "place" ? orgSelected.has(r.source) : orgUnclassSelected.has(r.source);
              const srcLabel = r.src_rel_dir ? `<span class="badge b-amber">${escHtml(r.src_rel_dir)}</span>` : `<span class="badge b-muted">${escHtml(t("common.root_dir"))}</span>`;
              const targetCol = r.action === "skip_unclassified"
                ? `<span class="badge b-muted">${escHtml(t("organize.skip_stay"))}</span>`
                : `<span class="badge b-indigo">${escHtml(r.folder)}</span>`;
              const subTxt = r.action === "skip_unclassified"
                ? t("organize.preview_sub_unclass", { author: r.author })
                : t("organize.preview_sub_target", { author: r.author, folder: r.folder });
              const thumbCell = isCardKind
                ? `<td><img class="org-thumb" loading="lazy" src="/api/thumb?path=${encodeURIComponent(r.source)}" data-preview-src="${escHtml(r.source)}" data-preview-name="${escHtml(r.name)}" data-preview-sub="${escHtml(subTxt)}" alt="${escHtml(r.name)}" /></td>`
                : "";
              return `
                <tr>
                  <td><input type="checkbox" class="${orgViewTab === "place" ? "org-row-chk" : "org-uc-row-chk"}" data-src="${escHtml(r.source)}" ${checked ? "checked" : ""} /></td>
                  ${thumbCell}
                  <td>${escHtml(r.name)}</td>
                  <td>${srcLabel}</td>
                  <td>${escHtml(r.author)}</td>
                  <td>${targetCol}</td>
                  <td class="mono-num">${humanSize(r.size)}</td>
                </tr>
              `;
            }).join("") || `<tr><td colspan="${colSpan}" style="text-align:center;color:var(--pe-ink-muted)">${escHtml(baseList.length ? t("organize.no_filter_match") : t("organize.no_files"))}</td></tr>`}
          </tbody>
        </table>
        ${totalPages > 1 ? `
          <div class="toolbar" style="margin-top:12px;justify-content:center">
            <button class="btn-ghost" id="org-pg-prev" type="button" ${orgPage <= 1 ? "disabled" : ""}>${escHtml(t("common.prev_page"))}</button>
            <span class="item-sub mono-num">${escHtml(t("common.page_of_count", { page: orgPage, total: totalPages, count: filtered.length }))}</span>
            <button class="btn-ghost" id="org-pg-next" type="button" ${orgPage >= totalPages ? "disabled" : ""}>${escHtml(t("common.next_page"))}</button>
          </div>
        ` : ""}
      `;

      reg.querySelectorAll(".org-thumb").forEach((img) => {
        img.onclick = () => openCardPreviewModal({
          path: img.dataset.previewSrc,
          title: img.dataset.previewName,
          subtitle: img.dataset.previewSub,
        });
      });

      if (orgViewTab === "place" && srcDirs.length) {
        document.getElementById("org-sel-all").onclick = () => {
          const targets = ql ? filtered : allPlace;
          targets.forEach((r) => orgSelected.add(r.source));
          renderTableRegion();
        };
        document.getElementById("org-sel-none").onclick = () => {
          if (ql) filtered.forEach((r) => orgSelected.delete(r.source));
          else orgSelected.clear();
          renderTableRegion();
        };
        document.getElementById("org-sel-page-on").onclick = () => { pageRows.forEach((r) => orgSelected.add(r.source)); renderTableRegion(); };
        document.getElementById("org-sel-page-off").onclick = () => { pageRows.forEach((r) => orgSelected.delete(r.source)); renderTableRegion(); };

        reg.querySelectorAll(".org-dir-chk").forEach((chk) => {
          const dir = chk.dataset.dir;
          const itemsInDir = allPlace.filter((r) => (r.src_rel_dir || "") === dir);
          const checkedInDir = itemsInDir.filter((r) => orgSelected.has(r.source)).length;
          chk.indeterminate = checkedInDir > 0 && checkedInDir < itemsInDir.length;
          chk.onchange = () => {
            allPlace.forEach((r) => {
              if ((r.src_rel_dir || "") === dir) {
                if (chk.checked) orgSelected.add(r.source);
                else orgSelected.delete(r.source);
              }
            });
            renderTableRegion();
          };
        });
      }

      if (orgViewTab === "unclassified" && allUnclass.length) {
        const ucAuthorEl = document.getElementById("org-uc-author");
        if (ucAuthorEl) {
          ucAuthorEl.oninput = () => { orgUcAuthorVal = ucAuthorEl.value; };
          ucAuthorEl.onchange = () => { orgUcAuthorVal = ucAuthorEl.value; };
          attachEditorialCombobox(ucAuthorEl, orgPlan.existing_authors || []);
        }
        document.getElementById("org-uc-sel-all").onclick = () => {
          (ql ? filtered : allUnclass).forEach((r) => orgUnclassSelected.add(r.source));
          renderTableRegion();
        };
        document.getElementById("org-uc-sel-none").onclick = () => {
          if (ql) filtered.forEach((r) => orgUnclassSelected.delete(r.source));
          else orgUnclassSelected.clear();
          renderTableRegion();
        };
        document.getElementById("org-uc-page-on").onclick = () => {
          pageRows.forEach((r) => orgUnclassSelected.add(r.source));
          renderTableRegion();
        };
        document.getElementById("org-uc-apply").onclick = () => {
          const authorVal = (document.getElementById("org-uc-author")?.value || "").trim();
          const moveFiles = Boolean(document.getElementById("org-uc-move")?.checked);
          const writeCard = Boolean(document.getElementById("org-uc-write")?.checked);
          const chosen = Array.from(orgUnclassSelected);
          if (!chosen.length) return;
          if (!authorVal) { toast(t("organize.enter_uc_author"), "err"); return; }

          const execUpdate = async () => {
            const { epoch } = getViewSession();
            try {
              const res = await api("/api/cards/set-author", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  paths: chosen,
                  author: authorVal,
                  move_to_folder: moveFiles,
                  target_dir: dstInp.value,
                  write_to_card: writeCard,
                }),
              });
              const wHint = res.written_count ? t("organize.uc_written_hint", { count: res.written_count }) : "";
              const fHint = res.failed.length ? t("organize.uc_failed_hint", { count: res.failed.length }) : "";
              toast(t("organize.uc_done", { ok: res.updated.length, author: res.author, wHint, fHint }), res.failed.length && !res.updated.length ? "err" : "ok");
              orgUnclassSelected.clear();
              orgUcAuthorVal = "";
              if (isViewActive("organize", epoch)) {
                document.getElementById("org-preview")?.click();
              }
            } catch (err) {
              toast(t("organize.uc_fail", { msg: err.message }), "err");
            }
          };

          if (!moveFiles && !writeCard) {
            execUpdate();
            return;
          }
          const actionsDesc = [
            moveFiles ? t("organize.uc_act_move") : "",
            writeCard ? t("organize.uc_act_write") : "",
          ].filter(Boolean).join(t("organize.uc_join"));
          openModal(`
            <h3>${escHtml(t("organize.uc_modal_title"))}</h3>
            <p>${escHtml(t("organize.uc_modal_desc", { count: chosen.length, author: authorVal, root: getBackupRoot(state), actions: actionsDesc }))}</p>
            <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
              <button class="btn-ghost" id="uc-c-cancel" type="button">${escHtml(t("common.cancel"))}</button>
              <button class="btn-primary" id="uc-c-ok" type="button">${escHtml(t("organize.uc_modal_ok", { count: chosen.length }))}</button>
            </div>
          `);
          document.getElementById("uc-c-cancel").onclick = closeModal;
          document.getElementById("uc-c-ok").onclick = () => { closeModal(); execUpdate(); };
        };
      }

      reg.querySelectorAll(".org-row-chk").forEach((chk) => {
        chk.onchange = () => {
          const srcPath = chk.dataset.src;
          if (chk.checked) orgSelected.add(srcPath);
          else orgSelected.delete(srcPath);
          renderTableRegion();
        };
      });
      reg.querySelectorAll(".org-uc-row-chk").forEach((chk) => {
        chk.onchange = () => {
          const srcPath = chk.dataset.src;
          if (chk.checked) orgUnclassSelected.add(srcPath);
          else orgUnclassSelected.delete(srcPath);
          renderTableRegion();
        };
      });

      if (totalPages > 1) {
        document.getElementById("org-pg-prev").onclick = () => { orgPage--; renderTableRegion(); };
        document.getElementById("org-pg-next").onclick = () => { orgPage++; renderTableRegion(); };
      }
    }

    renderTableRegion();
  }

  kindSel.onchange = () => {
    orgKind = kindSel.value;
    const [s, d] = defaults[orgKind];
    orgSrc = s; orgDst = d;
    srcInp.value = s; dstInp.value = d;
    orgPlan = null; orgSelected.clear(); orgPage = 1;
    syncModeLock();
    renderPlanResult();
  };
  modeSel.onchange = () => { orgMode = modeSel.value; };
  srcInp.onchange = () => { orgSrc = srcInp.value; orgPlan = null; renderPlanResult(); };
  dstInp.onchange = () => { orgDst = dstInp.value; orgPlan = null; renderPlanResult(); };
  scopeSel.onchange = () => {
    orgScope = scopeSel.value;
    scopeWarn.classList.toggle("hidden", orgScope !== "all_subdirs");
    orgPlan = null;
    renderPlanResult();
  };
  unclassChk.onchange = () => {
    orgMoveUnclassified = unclassChk.checked;
    orgPlan = null;
    renderPlanResult();
  };

  document.getElementById("org-pick-src").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/dialog/pick", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind: "folder", initial_dir: srcInp.value }) });
      if (res.busy) { toast(t("common.file_dialog_busy"), "info"); return; }
      if (res.paths?.[0]) { orgSrc = res.paths[0]; srcInp.value = res.paths[0]; orgPlan = null; renderPlanResult(); }
    } catch (err) {
      toast(t("common.open_dialog_fail", { msg: err.message }), "err");
    } finally {
      btn.disabled = false;
    }
  };
  document.getElementById("org-pick-dst").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/dialog/pick", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind: "folder", initial_dir: dstInp.value }) });
      if (res.busy) { toast(t("common.file_dialog_busy"), "info"); return; }
      if (res.paths?.[0]) { orgDst = res.paths[0]; dstInp.value = res.paths[0]; orgPlan = null; renderPlanResult(); }
    } catch (err) {
      toast(t("common.open_dialog_fail", { msg: err.message }), "err");
    } finally {
      btn.disabled = false;
    }
  };

  document.getElementById("org-preview").onclick = async () => {
    const { epoch } = getViewSession();
    try {
      const { job_id } = await api("/api/organize/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: kindSel.value,
          src_dir: srcInp.value,
          target_dir: dstInp.value,
          mode: modeSel.value,
          recursive: scopeSel.value === "all_subdirs",
          scan_scope: scopeSel.value,
          move_unclassified: unclassChk.checked,
        }),
      });
      orgPlan = await runJob(job_id);
      orgSelected = new Set(orgPlan.rows.filter((r) => r.action === "place").map((r) => r.source));
      orgUnclassSelected.clear();
      orgViewTab = "place";
      orgPage = 1;
      orgQuery = "";
      if (isViewActive("organize", epoch)) {
        renderPlanResult();
      } else {
        toast(t("organize.preview_bg_ready", { count: orgPlan.to_place }), "ok");
      }
    } catch (e) {
      toast(t("import.preview_fail", { msg: e.message }), "err");
    }
  };

  document.getElementById("org-apply").onclick = () => {
    if (!orgPlan || !orgSelected.size) return;
    const chosenRows = orgPlan.rows.filter((r) => r.action === "place" && orgSelected.has(r.source));
    const srcCounts = new Map();
    let hasSubdirSource = false;
    chosenRows.forEach((r) => {
      const k = r.src_rel_dir || t("common.root_dir");
      if (r.src_rel_dir) hasSubdirSource = true;
      srcCounts.set(k, (srcCounts.get(k) || 0) + 1);
    });
    const dirListHtml = Array.from(srcCounts.entries())
      .slice(0, 8)
      .map(([d, n]) => `<code>${escHtml(d)}</code> (${n})`)
      .join(", ") + (srcCounts.size > 8 ? escHtml(t("organize.confirm_more_dirs", { count: srcCounts.size })) : "");

    openModal(`
      <h3>${escHtml(t("organize.confirm_title"))}</h3>
      <p>${escHtml(t("organize.confirm_desc", { count: chosenRows.length, mode: modeSel.value, root: getBackupRoot(state) }))}</p>
      <p class="item-sub">${escHtml(t("organize.confirm_dirs", { dirs: "" }))}${dirListHtml}</p>
      ${hasSubdirSource ? `<div class="editorial-callout is-amber" style="margin-top:10px">${escHtml(t("organize.confirm_subdir_warn"))}</div>` : ""}
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
        <button class="btn-ghost" id="org-c-cancel" type="button">${escHtml(t("common.cancel"))}</button>
        <button class="btn-primary" id="org-c-ok" type="button">${escHtml(t("organize.confirm_ok", { count: chosenRows.length }))}</button>
      </div>
    `);
    document.getElementById("org-c-cancel").onclick = closeModal;
    document.getElementById("org-c-ok").onclick = async () => {
      const { epoch } = getViewSession();
      closeModal();
      try {
        const { job_id } = await api("/api/organize/apply", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            kind: kindSel.value,
            src_dir: srcInp.value,
            target_dir: dstInp.value,
            mode: modeSel.value,
            recursive: scopeSel.value === "all_subdirs",
            scan_scope: scopeSel.value,
            move_unclassified: unclassChk.checked,
            selected_sources: Array.from(orgSelected),
          }),
        });
        const res = await runJob(job_id);
        toast(t("organize.done_toast", { placed: res.placed, skipped: res.skipped, failed: res.failed.length }), "ok");
        orgPlan = null;
        orgSelected.clear();
        if (isViewActive("organize", epoch)) renderPlanResult();
      } catch (e) {
        toast(t("organize.exec_fail", { msg: e.message }), "err");
      }
    };
  };

  if (orgPlan) renderPlanResult();
}

function renderDedupTab(body) {
  const backupRoot = getBackupRoot(state);
  if (["content_hash", "guid_conflict", "shader_conflict"].includes(state.pendingDedupStrategy)) {
    ddStrategy = state.pendingDedupStrategy;
    state.pendingDedupStrategy = null;
  }
  body.innerHTML = `
    <div class="editorial-panel" style="margin-bottom:14px">
      <div class="toolbar" style="margin-bottom:8px">
        <select id="dd-scope">
          <option value="mods" ${ddScope === "mods" ? "selected" : ""}>${escHtml(t("dedup.scope_mods"))}</option>
          <option value="chara_f" ${ddScope === "chara_f" ? "selected" : ""}>${escHtml(t("kind.chara_f"))}</option>
          <option value="chara_m" ${ddScope === "chara_m" ? "selected" : ""}>${escHtml(t("kind.chara_m"))}</option>
          <option value="coordinate" ${ddScope === "coordinate" ? "selected" : ""}>${escHtml(t("kind.coordinate"))}</option>
          <option value="scene" ${ddScope === "scene" ? "selected" : ""}>${escHtml(t("dedup.scope_scene"))}</option>
        </select>
        <select id="dd-strategy">
          <option value="content_hash" ${ddStrategy === "content_hash" ? "selected" : ""}>${escHtml(t("dedup.strat_hash"))}</option>
          <option value="guid_conflict" ${ddStrategy === "guid_conflict" ? "selected" : ""}>${escHtml(t("dedup.strat_guid"))}</option>
          <option value="shader_conflict" ${ddStrategy === "shader_conflict" ? "selected" : ""}>${escHtml(t("dedup.strat_shader"))}</option>
        </select>
        <button class="btn-secondary" id="dd-preview" type="button">${icon("search", "ico-sm")} ${escHtml(t("dedup.scan_btn"))}</button>
        <button class="btn-danger" id="dd-apply" type="button" style="margin-left:auto" disabled>${icon("trash", "ico-sm")} ${escHtml(t("dedup.apply_btn", { count: 0 }))}</button>
      </div>
      <div class="item-sub">${escHtml(t("dedup.rule_hint", { root: backupRoot }))}</div>
    </div>
    <div id="dd-result"></div>
  `;

  const scopeSel = document.getElementById("dd-scope");
  const stratSel = document.getElementById("dd-strategy");
  function syncDedupStrat() {
    if (scopeSel.value !== "mods") {
      stratSel.value = "content_hash";
      ddStrategy = "content_hash";
      stratSel.disabled = true;
    } else {
      stratSel.disabled = false;
    }
  }
  syncDedupStrat();
  scopeSel.onchange = () => { ddScope = scopeSel.value; syncDedupStrat(); };
  stratSel.onchange = () => { ddStrategy = stratSel.value; };

  function getFilteredEntries() {
    if (!dedupPlan?.groups?.length) return [];
    const q = ddQuery.trim().toLowerCase();
    const out = [];
    dedupPlan.groups.forEach((g, gi) => {
      const sel = ddSelections[gi];
      if (ddFilter === "diff_ver" && !g.has_version_diff) return;
      if (ddFilter === "same_ver" && g.has_version_diff) return;
      if (ddFilter === "enabled" && !sel?.enabled) return;
      if (ddFilter === "suspect" && !g.suspect_different_mod) return;
      if (q) {
        const hitKey = (g.key || "").toLowerCase().includes(q);
        const hitItem = (g.items || []).some((it) =>
          (it.path || "").toLowerCase().includes(q) || (it.name || "").toLowerCase().includes(q)
        );
        if (!hitKey && !hitItem) return;
      }
      out.push({ g, gi });
    });
    return out;
  }

  function getQuarantineStats(pageEntries = null) {
    if (!dedupPlan?.groups?.length) return { keepCount: 0, paths: [], pageEnabled: 0, otherEnabled: 0 };
    const pageSet = pageEntries ? new Set(pageEntries.map((e) => e.gi)) : null;
    const paths = [];
    let keepCount = 0;
    let pageEnabled = 0;
    let otherEnabled = 0;
    dedupPlan.groups.forEach((g, gi) => {
      const sel = ddSelections[gi];
      if (!sel || !sel.enabled) return;
      keepCount++;
      if (pageSet) {
        if (pageSet.has(gi)) pageEnabled++;
        else otherEnabled++;
      }
      g.items.forEach((it) => {
        if (it.path !== sel.keep) paths.push(it.path);
      });
    });
    return { keepCount, paths, pageEnabled, otherEnabled };
  }

  function getCurrentPageEntries() {
    const filtered = getFilteredEntries();
    const totalPages = Math.max(1, Math.ceil(filtered.length / ddPageSize));
    if (ddPage > totalPages) ddPage = totalPages;
    const start = (ddPage - 1) * ddPageSize;
    return {
      filtered,
      totalPages,
      pageEntries: filtered.slice(start, start + ddPageSize),
    };
  }

  function updateSummaryAndApplyBtn() {
    const { filtered, pageEntries } = getCurrentPageEntries();
    const { keepCount, paths, pageEnabled } = getQuarantineStats(pageEntries);
    const btn = document.getElementById("dd-apply");
    if (btn) {
      btn.disabled = paths.length === 0;
      btn.innerHTML = keepCount > 0
        ? `${icon("trash", "ico-sm")} ${escHtml(t("dedup.apply_btn_groups", { count: paths.length, groups: keepCount }))}`
        : `${icon("trash", "ico-sm")} ${escHtml(t("dedup.apply_btn", { count: 0 }))}`;
    }
    const sumEl = document.getElementById("dd-summary-line");
    if (sumEl && dedupPlan?.groups?.length) {
      const totalGroups = dedupPlan.groups.length;
      const filterHint = filtered.length !== totalGroups ? t("dedup.filter_hint", { count: filtered.length }) : "";
      sumEl.textContent = t("dedup.summary_line", {
        keep: keepCount,
        total: totalGroups,
        pageSel: pageEnabled,
        pageTotal: pageEntries.length,
        filterHint,
        paths: paths.length,
      });
    }
  }

  function renderPagerHtml(idPrefix, page, totalPages) {
    if (totalPages <= 1) return "";
    const opts = [];
    for (let p = 1; p <= totalPages; p++) {
      opts.push(`<option value="${p}" ${p === page ? "selected" : ""}>${escHtml(t("common.page_of", { page: p, total: totalPages }))}</option>`);
    }
    return `
      <div class="dd-pager">
        <button class="btn-ghost btn-sm" id="${idPrefix}-prev" type="button" ${page <= 1 ? "disabled" : ""}>${escHtml(t("common.prev_page"))}</button>
        <select class="dd-page-select" id="${idPrefix}-jump">${opts.join("")}</select>
        <button class="btn-ghost btn-sm" id="${idPrefix}-next" type="button" ${page >= totalPages ? "disabled" : ""}>${escHtml(t("common.next_page"))}</button>
      </div>
    `;
  }

  function bindPagerEvents(idPrefix, totalPages) {
    if (totalPages <= 1) return;
    const scrollTop = () => document.getElementById("dd-result")?.scrollIntoView({ behavior: "smooth", block: "start" });
    document.getElementById(`${idPrefix}-prev`).onclick = () => { ddPage--; renderDedupGroupsRegion(); scrollTop(); };
    document.getElementById(`${idPrefix}-next`).onclick = () => { ddPage++; renderDedupGroupsRegion(); scrollTop(); };
    document.getElementById(`${idPrefix}-jump`).onchange = (e) => { ddPage = Number(e.target.value) || 1; renderDedupGroupsRegion(); scrollTop(); };
  }

  function renderDedupGroupsRegion() {
    const grpReg = document.getElementById("dd-groups-region");
    if (!grpReg || !dedupPlan) return;
    const { filtered, totalPages, pageEntries } = getCurrentPageEntries();
    const hasFilterOrQuery = ddFilter !== "all" || ddQuery.trim() !== "";

    const topActionHtml = `
      <div class="dd-action-bar" style="margin-bottom:10px;padding:8px 12px;background:var(--pe-surface);border:1px solid var(--pe-rule)">
        <span class="dd-group-label">${escHtml(t("dedup.this_page"))}</span>
        <button class="btn-secondary btn-sm" id="dd-page-on" type="button" ${pageEntries.length ? "" : "disabled"}>${escHtml(t("dedup.page_on", { count: pageEntries.length }))}</button>
        <button class="btn-ghost btn-sm" id="dd-page-off" type="button" ${pageEntries.length ? "" : "disabled"}>${escHtml(t("dedup.page_off"))}</button>
        <span class="dd-divider"></span>
        <span class="dd-group-label">${escHtml(hasFilterOrQuery ? t("dedup.filtered_scope") : t("dedup.all_scope"))}</span>
        <button class="btn-ghost btn-sm" id="dd-scope-on" type="button" ${filtered.length ? "" : "disabled"}>${escHtml(hasFilterOrQuery ? t("dedup.select_filtered", { count: filtered.length }) : t("dedup.select_all_groups"))}</button>
        <button class="btn-ghost btn-sm" id="dd-scope-off" type="button" ${filtered.length ? "" : "disabled"}>${escHtml(hasFilterOrQuery ? t("dedup.skip_filtered") : t("dedup.skip_all_groups"))}</button>
        ${renderPagerHtml("dd-top", ddPage, totalPages)}
      </div>
    `;

    const cardsHtml = pageEntries.length ? pageEntries.map(({ g, gi }) => {
      const sel = ddSelections[gi];
      const statusBadges = [];
      if (g.suspect_different_mod) {
        statusBadges.push(`<span class="badge b-amber">${icon("warning", "ico-sm")} ${escHtml(t("dedup.suspect_badge"))}</span>`);
      } else if (g.low_overlap) {
        statusBadges.push(`<span class="badge b-amber">${escHtml(t("dedup.low_overlap_badge"))}</span>`);
      }
      if (g.has_version_diff) {
        statusBadges.push(`<span class="badge b-indigo">${escHtml(t("dedup.diff_ver_badge"))}</span>`);
      }
      return `
        <div class="dd-group-card ${sel.enabled ? "" : "is-skipped"}" data-group="${gi}">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;gap:10px;flex-wrap:wrap">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <span style="font-weight:700" class="mono-num">${escHtml(t("dedup.group_num", { num: gi + 1 }))}</span>
              <code>${escHtml(g.key)}</code>
              <button type="button" class="copy-mini-btn dd-copy-key" data-key="${escHtml(g.key)}" title="${escHtml(t("dedup.copy_key_tip"))}">${icon("copy", "ico-sm")}</button>
              ${statusBadges.join("")}
            </div>
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer;white-space:nowrap">
              <input type="checkbox" class="dd-grp-chk" data-gi="${gi}" ${sel.enabled ? "checked" : ""} /> ${escHtml(t("dedup.handle_group"))}
            </label>
          </div>
          ${g.items.map((it) => {
            const isKeep = sel.keep === it.path;
            const badgeCls = !sel.enabled ? "b-muted" : (isKeep ? "b-green" : "b-red");
            const badgeTxt = !sel.enabled ? t("dedup.st_skip") : (isKeep ? t("dedup.st_keep") : t("dedup.st_quarantine"));
            const isCardScope = dedupPlan.scope !== "mods";
            return `
              <label style="display:flex;align-items:center;gap:8px;padding:4px 0;font-size:12.5px;cursor:pointer">
                <input type="radio" name="keep_${gi}" value="${escHtml(it.path)}" ${isKeep ? "checked" : ""} ${sel.enabled ? "" : "disabled"} />
                ${isCardScope ? `<img class="org-thumb" loading="lazy" src="/api/thumb?path=${encodeURIComponent(it.path)}" data-preview-src="${escHtml(it.path)}" data-preview-name="${escHtml(it.name)}" data-preview-sub="${escHtml(t("dedup.group_num", { num: gi + 1 }))} · ${humanSize(it.size)}" alt="${escHtml(it.name)}" />` : ""}
                <span class="badge dd-badge ${badgeCls}">${escHtml(badgeTxt)}</span>
                ${it.recommended_keep ? `<span class="badge b-cyan">${escHtml(t("dedup.rec_badge"))}${it.recommend_reason ? ` · ${escHtml(it.recommend_reason)}` : ""}</span>` : ""}
                ${it.valid === false ? `<span class="badge b-red">${escHtml(t("dedup.bad_pkg"))}</span>` : ""}
                <span style="word-break:break-all">${escHtml(it.path)}</span>
                ${g.kind === "shader_conflict" ? `<span class="badge b-muted mono-num">${escHtml(it.guid || "?")}</span>` : ""}
                ${g.kind === "shader_conflict" && it.unity_version ? `<span class="badge ${it.unity_version.startsWith("2019.") ? "b-green" : "b-amber"} mono-num">Unity ${escHtml(it.unity_version)}</span>` : ""}
                ${g.kind === "shader_conflict" && it.shader_count ? `<span class="badge b-indigo mono-num">${escHtml(t("dedup.shader_count", { count: it.shader_count }))}</span>` : ""}
                <span class="dd-meta-row">${escHtml(formatItemMeta(it))}</span>
              </label>
            `;
          }).join("")}
        </div>
      `;
    }).join("") : `<div class="editorial-panel" style="text-align:center;color:var(--pe-ink-muted)">${escHtml(t("dedup.no_match"))}</div>`;

    const botPagerHtml = totalPages > 1 ? `
      <div class="toolbar" style="margin-top:12px;justify-content:center">
        ${renderPagerHtml("dd-bot", ddPage, totalPages)}
      </div>
    ` : "";

    grpReg.innerHTML = `${topActionHtml}${cardsHtml}${botPagerHtml}`;

    document.getElementById("dd-page-on").onclick = () => {
      pageEntries.forEach(({ gi }) => { ddSelections[gi].enabled = true; });
      renderDedupGroupsRegion();
    };
    document.getElementById("dd-page-off").onclick = () => {
      pageEntries.forEach(({ gi }) => { ddSelections[gi].enabled = false; });
      renderDedupGroupsRegion();
    };
    document.getElementById("dd-scope-on").onclick = () => {
      let skippedSuspect = 0;
      filtered.forEach(({ g, gi }) => {
        if (!hasFilterOrQuery && g.suspect_different_mod) {
          ddSelections[gi].enabled = false;
          skippedSuspect++;
        } else {
          ddSelections[gi].enabled = true;
        }
      });
      renderDedupGroupsRegion();
      if (skippedSuspect > 0) {
        toast(t("dedup.skipped_suspect_toast", { count: skippedSuspect }), "ok");
      }
    };
    document.getElementById("dd-scope-off").onclick = () => {
      filtered.forEach(({ gi }) => { ddSelections[gi].enabled = false; });
      renderDedupGroupsRegion();
    };

    grpReg.querySelectorAll(".dd-copy-key").forEach((b) => {
      b.onclick = () => copyText(b.dataset.key, t("dedup.copy_key_label"), toast);
    });

    grpReg.querySelectorAll(".org-thumb").forEach((img) => {
      img.onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        openCardPreviewModal({
          path: img.dataset.previewSrc,
          title: img.dataset.previewName,
          subtitle: img.dataset.previewSub,
        });
      };
    });

    grpReg.querySelectorAll(".dd-grp-chk").forEach((chk) => {
      chk.onchange = () => {
        const gi = Number(chk.dataset.gi);
        const enabled = chk.checked;
        ddSelections[gi].enabled = enabled;
        const card = grpReg.querySelector(`[data-group="${gi}"]`);
        if (card) {
          card.classList.toggle("is-skipped", !enabled);
          card.querySelectorAll('input[type="radio"]').forEach((r) => { r.disabled = !enabled; });
          card.querySelectorAll("label").forEach((lbl) => {
            const r = lbl.querySelector('input[type="radio"]');
            const b = lbl.querySelector(".dd-badge");
            if (!r || !b) return;
            const keep = r.value === ddSelections[gi].keep;
            b.className = `badge dd-badge ${!enabled ? "b-muted" : (keep ? "b-green" : "b-red")}`;
            b.textContent = !enabled ? t("dedup.st_skip") : (keep ? t("dedup.st_keep") : t("dedup.st_quarantine"));
          });
        }
        updateSummaryAndApplyBtn();
      };
    });

    grpReg.querySelectorAll('input[type="radio"]').forEach((rad) => {
      rad.onchange = () => {
        const gi = Number(rad.name.replace("keep_", ""));
        ddSelections[gi].keep = rad.value;
        const card = grpReg.querySelector(`[data-group="${gi}"]`);
        if (card) {
          card.querySelectorAll("label").forEach((lbl) => {
            const r = lbl.querySelector('input[type="radio"]');
            const b = lbl.querySelector(".dd-badge");
            if (!r || !b) return;
            const keep = r.value === rad.value;
            b.className = `badge dd-badge ${keep ? "b-green" : "b-red"}`;
            b.textContent = keep ? t("dedup.st_keep") : t("dedup.st_quarantine");
          });
        }
        updateSummaryAndApplyBtn();
      };
    });

    bindPagerEvents("dd-top", totalPages);
    bindPagerEvents("dd-bot", totalPages);
    updateSummaryAndApplyBtn();
  }

  function renderDedupList() {
    if (!isViewActive("organize")) return;
    const resEl = document.getElementById("dd-result");
    if (!resEl) return;
    if (!dedupPlan) {
      resEl.innerHTML = "";
      updateSummaryAndApplyBtn();
      return;
    }
    if (!dedupPlan.groups.length) {
      resEl.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--st-green)">${icon("check-circle", "ico-sm")} ${escHtml(t("dedup.no_dups"))}</div>`;
      updateSummaryAndApplyBtn();
      return;
    }

    const isGuidMode = dedupPlan.strategy === "guid_conflict";
    const suspectCount = dedupPlan.groups.filter((g) => g.suspect_different_mod).length;
    const diffVerCount = isGuidMode ? dedupPlan.groups.filter((g) => g.has_version_diff).length : 0;
    const sameVerCount = isGuidMode ? dedupPlan.groups.length - diffVerCount : 0;

    resEl.innerHTML = `
      <div class="sticky-toolbar dd-controls-card">
        <div class="dd-action-bar">
          <button class="pill ${ddFilter === "all" ? "active" : ""}" data-dd-filter="all" type="button">${escHtml(t("dedup.filter_all", { count: dedupPlan.groups.length }))}</button>
          ${isGuidMode ? `
            <button class="pill ${ddFilter === "diff_ver" ? "active" : ""}" data-dd-filter="diff_ver" type="button">${escHtml(t("dedup.filter_diff_ver", { count: diffVerCount }))}</button>
            <button class="pill ${ddFilter === "same_ver" ? "active" : ""}" data-dd-filter="same_ver" type="button">${escHtml(t("dedup.filter_same_ver", { count: sameVerCount }))}</button>
          ` : ""}
          <button class="pill ${ddFilter === "enabled" ? "active" : ""}" data-dd-filter="enabled" type="button">${escHtml(t("dedup.filter_enabled"))}</button>
          ${suspectCount > 0 ? `
            <button class="pill ${ddFilter === "suspect" ? "active" : ""}" data-dd-filter="suspect" type="button">${icon("warning", "ico-sm")} ${escHtml(t("dedup.filter_suspect", { count: suspectCount }))}</button>
          ` : ""}
          <input id="dd-search-q" data-global-search placeholder="${escHtml(t("dedup.search_placeholder"))}" value="${escHtml(ddQuery)}" style="margin-left:auto;width:230px" />
          <select id="dd-page-size" title="${escHtml(t("dedup.per_page_tip"))}">
            <option value="20" ${ddPageSize === 20 ? "selected" : ""}>${escHtml(t("dedup.per_page", { n: 20 }))}</option>
            <option value="30" ${ddPageSize === 30 ? "selected" : ""}>${escHtml(t("dedup.per_page", { n: 30 }))}</option>
            <option value="50" ${ddPageSize === 50 ? "selected" : ""}>${escHtml(t("dedup.per_page", { n: 50 }))}</option>
          </select>
        </div>
        <div class="item-sub mono-num" id="dd-summary-line"></div>
      </div>

      <div id="dd-groups-region"></div>
    `;

    resEl.querySelectorAll("[data-dd-filter]").forEach((btn) => {
      btn.onclick = () => {
        ddFilter = btn.dataset.ddFilter;
        ddPage = 1;
        resEl.querySelectorAll("[data-dd-filter]").forEach((b) => b.classList.toggle("active", b.dataset.ddFilter === ddFilter));
        renderDedupGroupsRegion();
      };
    });
    const qInp = document.getElementById("dd-search-q");
    qInp.oninput = (e) => {
      ddQuery = e.target.value;
      ddPage = 1;
      renderDedupGroupsRegion();
    };
    document.getElementById("dd-page-size").onchange = (e) => {
      ddPageSize = Number(e.target.value) || 20;
      ddPage = 1;
      renderDedupGroupsRegion();
    };

    renderDedupGroupsRegion();
  }

  async function runDedupPreview(preserveState = null, epoch = null) {
    const targetEpoch = epoch ?? getViewSession().epoch;
    try {
      const { job_id } = await api("/api/dedup/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scope: scopeSel.value, strategy: stratSel.value }),
      });
      dedupPlan = await runJob(job_id);
      ddSelections = (dedupPlan.groups || []).map((g) => {
        const defaultKeep = (g.items.find((it) => it.recommended_keep) || g.items[0]).path;
        const prev = preserveState?.map?.get(g.key);
        if (prev) {
          const validKeep = g.items.some((it) => it.path === prev.keep) ? prev.keep : defaultKeep;
          return { enabled: prev.enabled, keep: validKeep };
        }
        return {
          enabled: g.default_enabled !== false,
          keep: defaultKeep,
        };
      });
      if (preserveState) {
        const filteredAfter = getFilteredEntries();
        const maxPages = Math.max(1, Math.ceil(filteredAfter.length / ddPageSize));
        ddPage = Math.min(preserveState.page, maxPages);
      } else {
        ddPage = 1;
        ddFilter = "all";
        ddQuery = "";
      }
      if (isViewActive("organize", targetEpoch)) {
        renderDedupList();
      } else if (!preserveState) {
        toast(t("dedup.bg_ready", { count: dedupPlan.groups?.length || 0 }), "ok");
      }
    } catch (e) {
      toast(t("dedup.scan_fail", { msg: e.message }), "err");
    }
  }

  document.getElementById("dd-preview").onclick = () => runDedupPreview(null);

  document.getElementById("dd-apply").onclick = () => {
    const { pageEntries } = getCurrentPageEntries();
    const { keepCount, paths, pageEnabled, otherEnabled } = getQuarantineStats(pageEntries);
    if (!paths.length) return;
    const crossPageHint = otherEnabled > 0
      ? `<div class="editorial-callout is-amber" style="margin-top:10px">${escHtml(t("dedup.cross_page_hint", { keep: keepCount, page: pageEnabled, other: otherEnabled }))}</div>`
      : "";
    openModal(`
      <h3>${escHtml(t("dedup.confirm_title"))}</h3>
      <p>${escHtml(t("dedup.confirm_desc", { keep: keepCount, page: pageEnabled, other: otherEnabled, paths: paths.length, root: getBackupRoot(state) }))}</p>
      ${crossPageHint}
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
        <button class="btn-ghost" id="dd-c-cancel" type="button">${escHtml(t("common.cancel"))}</button>
        <button class="btn-danger" id="dd-c-ok" type="button">${escHtml(t("dedup.confirm_ok", { count: paths.length }))}</button>
      </div>
    `);
    document.getElementById("dd-c-cancel").onclick = closeModal;
    document.getElementById("dd-c-ok").onclick = async () => {
      const { epoch } = getViewSession();
      closeModal();
      const preserved = new Map();
      (dedupPlan?.groups || []).forEach((g, gi) => {
        if (ddSelections[gi]) preserved.set(g.key, { ...ddSelections[gi] });
      });
      const prevPage = ddPage;
      try {
        const { job_id } = await api("/api/dedup/apply", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ scope: scopeSel.value, quarantine_paths: paths }),
        });
        const res = await runJob(job_id);
        toast(t("dedup.done_toast", { count: res.quarantined_count, session: res.backup_session }), "ok");
        await runDedupPreview({ map: preserved, page: prevPage }, epoch);
      } catch (e) {
        toast(t("dedup.fail_toast", { msg: e.message }), "err");
      }
    };
  };

  if (dedupPlan) renderDedupList();
  if (state.pendingOrganizeAutoScan) {
    state.pendingOrganizeAutoScan = false;
    document.getElementById("dd-preview")?.click();
  }
}

function renderCoordRenameTab(body) {
  body.innerHTML = `
    <div class="editorial-panel" style="margin-bottom:14px">
      <div class="toolbar" style="margin-bottom:10px;flex-wrap:wrap">
        <button class="btn-primary" id="cr-scan" type="button">${icon("search", "ico-sm")} ${escHtml(t("rename.scan_btn"))}</button>
        <select id="cr-folder" style="min-width:170px;max-width:300px">
          <option value="">${escHtml(t("rename.all_folders"))}</option>
        </select>
        <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="cr-only-generic" ${crOnlyGeneric ? "checked" : ""} />
          <span>${escHtml(t("rename.only_generic"))}</span>
        </label>
        <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="cr-author-prefix" ${crIncludeAuthor ? "checked" : ""} />
          <span>${escHtml(t("rename.include_author"))}</span>
        </label>
        <span class="badge b-green" style="margin-left:auto">${icon("shield", "ico-sm")} ${escHtml(t("rename.lossless_badge"))}</span>
      </div>
      <div class="item-sub">${escHtml(t("rename.desc"))}</div>
    </div>
    <div id="cr-undo-bar"></div>
    <div id="cr-results"></div>
  `;

  const scanBtn = document.getElementById("cr-scan");
  const folderSel = document.getElementById("cr-folder");
  const onlyGenChk = document.getElementById("cr-only-generic");
  const authorChk = document.getElementById("cr-author-prefix");

  function getEntry(it) {
    if (!crEdited.has(it.path)) {
      crEdited.set(it.path, { selected: Boolean(it.selected), stem: it.suggested_stem || "" });
    }
    return crEdited.get(it.path);
  }

  function countSelected() {
    let n = 0;
    for (const it of crPlan?.items || []) {
      const e = getEntry(it);
      if (e.selected && (e.stem || "").trim()) n++;
    }
    return n;
  }

  let crReqSeq = 0;

  async function runPreview(preservePage = 1) {
    const { epoch } = getViewSession();
    const reqId = ++crReqSeq;
    const prevFolder = crFolder;
    scanBtn.disabled = true;
    try {
      const res = await api("/api/coord-rename/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          include_author: crIncludeAuthor,
          only_generic: crOnlyGeneric,
          folder: crFolder,
        }),
      });
      if (!isViewActive("organize", epoch) || tab !== "rename" || reqId !== crReqSeq) return;
      crPlan = res;
      crEdited = new Map();
      (res.items || []).forEach((it) => {
        crEdited.set(it.path, { selected: Boolean(it.selected), stem: it.suggested_stem || "" });
      });
      crPage = Math.max(1, preservePage);
      renderFolders();
      renderUndoBar();
      renderResults();
    } catch (e) {
      if (reqId === crReqSeq) {
        crFolder = prevFolder;
        if (folderSel.isConnected) renderFolders();
        toast(t("rename.scan_fail", { msg: e.message }), "err");
      }
    } finally {
      if (reqId === crReqSeq && scanBtn.isConnected) scanBtn.disabled = false;
    }
  }

  const folderLabel = (f) => (f === "." ? t("rename.root_folder") : f);

  function renderFolders() {
    const folders = crPlan?.folders || [];
    const hasCurrent = !crFolder || folders.some((f) => f.name === crFolder);
    const extraOpt = !hasCurrent
      ? `<option value="${escHtml(crFolder)}" selected>${escHtml(folderLabel(crFolder))} (0)</option>`
      : "";
    folderSel.innerHTML = `<option value="">${escHtml(t("rename.all_folders"))}</option>` +
      folders.map((f) => `<option value="${escHtml(f.name)}" ${f.name === crFolder ? "selected" : ""}>${escHtml(folderLabel(f.name))} (${f.count})</option>`).join("") +
      extraOpt;
  }

  function renderUndoBar() {
    const box = document.getElementById("cr-undo-bar");
    if (!box) return;
    const u = crPlan?.last_undo;
    if (!u) { box.innerHTML = ""; return; }
    box.innerHTML = `
      <div class="editorial-panel" style="margin-bottom:14px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
        <div>
          <strong style="font-size:13px">${escHtml(t("rename.undo_available"))}</strong>
          <span class="item-sub" style="margin-left:8px">${escHtml(u.summary)} · ${escHtml(u.created_at || u.session_name)}</span>
        </div>
        <button class="btn-secondary btn-sm" id="cr-undo" type="button">${icon("restore", "ico-sm")} ${escHtml(t("rename.undo_btn"))}</button>
      </div>
    `;
    document.getElementById("cr-undo").onclick = () => {
      openModal(`
        <h3 style="margin-top:0">${escHtml(t("rename.undo_confirm_title"))}</h3>
        <p>${escHtml(t("rename.undo_confirm_desc", { summary: u.summary, session: u.session_name }))}</p>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
          <button class="btn-ghost" id="cr-u-cancel" type="button">${escHtml(t("common.cancel"))}</button>
          <button class="btn-primary" id="cr-u-ok" type="button">${escHtml(t("rename.undo_btn"))}</button>
        </div>
      `);
      document.getElementById("cr-u-cancel").onclick = closeModal;
      document.getElementById("cr-u-ok").onclick = async () => {
        closeModal();
        try {
          const res = await api("/api/coord-rename/undo", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_name: u.session_name }),
          });
          toast(t("rename.undo_done", { restored: res.restored, skipped: res.skipped }), "ok");
          await runPreview(1);
        } catch (e) {
          toast(t("rename.undo_fail", { msg: e.message }), "err");
        }
      };
    };
  }

  function renderResults() {
    const box = document.getElementById("cr-results");
    if (!box) return;
    if (!crPlan) {
      box.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--pe-ink-muted);padding:32px">${escHtml(t("rename.empty_prompt"))}</div>`;
      return;
    }

    const s = crPlan.summary || {};
    const ql = crQuery.trim().toLowerCase();
    const filtered = (crPlan.items || []).filter((it) => {
      if (crTierFilter === "mix" && it.tier !== "mix" && it.tier !== "unknown") return false;
      if (crTierFilter !== "all" && crTierFilter !== "mix" && it.tier !== crTierFilter) return false;
      if (ql) {
        const e = getEntry(it);
        const hay = `${it.name} ${it.display_name} ${it.folder_name} ${folderLabel(it.folder_name)} ${e.stem} ${(it.candidates || []).map((c) => `${c.label} ${c.mod_name} ${c.filename}`).join(" ")}`.toLowerCase();
        if (!hay.includes(ql)) return false;
      }
      return true;
    });

    const totalPages = Math.max(1, Math.ceil(filtered.length / CR_PAGE_SIZE));
    if (crPage > totalPages) crPage = totalPages;
    const pageItems = filtered.slice((crPage - 1) * CR_PAGE_SIZE, crPage * CR_PAGE_SIZE);
    const selCount = countSelected();

    const tierBadge = (tier, srcLabel) => {
      if (tier === "internal") return ["b-green", t("rename.tier_internal")];
      if (tier === "mod") return ["b-indigo", srcLabel === "mod_single" ? t("rename.tier_mod_single") : t("rename.tier_mod_primary")];
      if (tier === "mix") return ["b-amber", t("rename.tier_mix")];
      return ["b-muted", t("rename.tier_unknown")];
    };

    box.innerHTML = `
      <div class="editorial-panel" style="margin-bottom:12px">
        <div class="toolbar" style="flex-wrap:wrap;gap:8px;margin-bottom:10px">
          <button class="btn-ghost btn-sm ${crTierFilter === "all" ? "is-active" : ""}" data-crf="all" type="button">${escHtml(t("rename.filter_all", { count: s.total || 0 }))}</button>
          <button class="btn-ghost btn-sm ${crTierFilter === "internal" ? "is-active" : ""}" data-crf="internal" type="button">${escHtml(t("rename.filter_internal", { count: s.internal || 0 }))}</button>
          <button class="btn-ghost btn-sm ${crTierFilter === "mod" ? "is-active" : ""}" data-crf="mod" type="button">${escHtml(t("rename.filter_mod", { count: s.mod || 0 }))}</button>
          <button class="btn-ghost btn-sm ${crTierFilter === "mix" ? "is-active" : ""}" data-crf="mix" type="button">${escHtml(t("rename.filter_mix", { count: (s.mix || 0) + (s.unknown || 0) }))}</button>
          <input id="cr-search" placeholder="${escHtml(t("rename.search_placeholder"))}" value="${escHtml(crQuery)}" style="width:210px;margin-left:auto" />
        </div>
        <div class="toolbar" style="flex-wrap:wrap;gap:8px">
          <button class="btn-ghost btn-sm" id="cr-sel-high" type="button">${escHtml(t("rename.select_high"))}</button>
          <button class="btn-ghost btn-sm" id="cr-sel-none" type="button">${escHtml(t("rename.select_none"))}</button>
          <button class="btn-primary" id="cr-apply" type="button" style="margin-left:auto" ${selCount ? "" : "disabled"}>${icon("check", "ico-sm")} ${escHtml(t("rename.apply_btn", { count: selCount }))}</button>
        </div>
      </div>

      <div id="cr-list" style="display:flex;flex-direction:column;gap:8px">
        ${pageItems.length ? pageItems.map((it) => {
          const e = getEntry(it);
          const [bcls, btxt] = tierBadge(it.tier, it.source_label);
          const chips = (it.candidates || []).slice(0, 5).map((c) => `
            <button type="button" class="btn-ghost btn-sm cr-chip" data-path="${escHtml(it.path)}" data-label="${escHtml(c.label)}" title="${escHtml(c.filename || c.mod_name)}" style="padding:2px 8px;font-size:11.5px;${c.is_common ? "opacity:0.65" : ""}">${escHtml(c.label)}</button>
          `).join("");
          return `
            <div class="editorial-panel" style="padding:10px 12px;display:flex;gap:12px;align-items:center">
              <input type="checkbox" class="cr-chk" data-path="${escHtml(it.path)}" ${e.selected ? "checked" : ""} />
              <img class="import-thumb is-zoomable cr-zoom" loading="lazy" decoding="async" data-path="${escHtml(it.path)}" data-title="${escHtml(e.stem || it.name)}" data-sub="${escHtml(folderLabel(it.folder_name))}" src="/api/thumb?path=${encodeURIComponent(it.path)}&w=160" style="width:56px;height:74px;object-fit:cover;flex-shrink:0;cursor:pointer" />
              <div style="flex:1;min-width:0;display:flex;flex-direction:column;gap:5px">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                  <span class="mono-num" style="font-size:12px;color:var(--pe-ink-muted);word-break:break-all">${escHtml(it.name)}</span>
                  <span class="badge b-muted">${escHtml(folderLabel(it.folder_name))}</span>
                  <span class="badge ${bcls}">${escHtml(btxt)}</span>
                </div>
                <div style="display:flex;align-items:center;gap:6px">
                  <span class="item-sub" style="flex-shrink:0">→</span>
                  <input class="cr-name-inp" data-path="${escHtml(it.path)}" value="${escHtml(e.stem)}" placeholder="${escHtml(t("rename.input_placeholder"))}" style="flex:1;min-width:160px;font-size:13px" />
                  <span class="mono-num item-sub" style="flex-shrink:0">.png</span>
                </div>
                ${chips ? `<div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap"><span class="item-sub" style="font-size:11px">${escHtml(t("rename.candidates_label"))}</span>${chips}</div>` : ""}
              </div>
            </div>
          `;
        }).join("") : `<div class="editorial-panel" style="text-align:center;color:var(--pe-ink-muted);padding:24px">${escHtml(t("rename.no_matches"))}</div>`}
      </div>

      <div class="toolbar" style="margin-top:14px;justify-content:center;gap:10px">
        <button class="btn-ghost btn-sm" id="cr-prev" type="button" ${crPage <= 1 ? "disabled" : ""}>${escHtml(t("common.prev_page"))}</button>
        <span class="item-sub mono-num">${escHtml(t("common.page_of", { page: crPage, total: totalPages }))}</span>
        <button class="btn-ghost btn-sm" id="cr-next" type="button" ${crPage >= totalPages ? "disabled" : ""}>${escHtml(t("common.next_page"))}</button>
      </div>
    `;

    function refreshApplyBtn() {
      const btn = document.getElementById("cr-apply");
      if (!btn) return;
      const n = countSelected();
      btn.disabled = n === 0;
      btn.innerHTML = `${icon("check", "ico-sm")} ${escHtml(t("rename.apply_btn", { count: n }))}`;
    }

    box.querySelectorAll("[data-crf]").forEach((b) => {
      b.onclick = () => { crTierFilter = b.dataset.crf; crPage = 1; renderResults(); };
    });
    const searchEl = document.getElementById("cr-search");
    let stimer = null;
    if (searchEl) {
      searchEl.oninput = (ev) => {
        crQuery = ev.target.value;
        crPage = 1;
        if (stimer) window.clearTimeout(stimer);
        stimer = window.setTimeout(() => {
          const pos = searchEl.selectionStart;
          renderResults();
          const nxt = document.getElementById("cr-search");
          if (nxt) { nxt.focus(); if (pos != null) nxt.setSelectionRange(pos, pos); }
        }, 180);
      };
    }
    document.getElementById("cr-sel-high").onclick = () => {
      for (const it of crPlan.items || []) {
        const e = getEntry(it);
        const isHigh = it.tier === "internal" || it.tier === "mod";
        e.selected = isHigh && Boolean((e.stem || "").trim()) && `${e.stem}.png`.toLowerCase() !== it.name.toLowerCase();
      }
      renderResults();
    };
    document.getElementById("cr-sel-none").onclick = () => {
      for (const it of crPlan.items || []) {
        getEntry(it).selected = false;
      }
      renderResults();
    };
    document.getElementById("cr-prev").onclick = () => { crPage--; renderResults(); };
    document.getElementById("cr-next").onclick = () => { crPage++; renderResults(); };

    box.querySelectorAll(".cr-chk").forEach((chk) => {
      chk.onchange = () => {
        const e = crEdited.get(chk.dataset.path) || { selected: false, stem: "" };
        e.selected = chk.checked;
        crEdited.set(chk.dataset.path, e);
        refreshApplyBtn();
      };
    });
    box.querySelectorAll(".cr-name-inp").forEach((inp) => {
      inp.oninput = () => {
        const p = inp.dataset.path;
        const e = crEdited.get(p) || { selected: false, stem: "" };
        e.stem = inp.value;
        if (inp.value.trim()) {
          e.selected = true;
          const rowChk = box.querySelector(`.cr-chk[data-path="${CSS.escape(p)}"]`);
          if (rowChk) rowChk.checked = true;
        }
        crEdited.set(p, e);
        refreshApplyBtn();
      };
    });
    box.querySelectorAll(".cr-chip").forEach((chip) => {
      chip.onclick = () => {
        const p = chip.dataset.path;
        const label = chip.dataset.label;
        const e = crEdited.get(p) || { selected: false, stem: "" };
        const curItem = (crPlan.items || []).find((x) => x.path === p);
        const finalStem = crIncludeAuthor && curItem?.author && !label.toLowerCase().startsWith(`[${curItem.author.toLowerCase()}]`)
          ? `[${curItem.author}] ${label}`
          : label;
        e.stem = finalStem;
        e.selected = true;
        crEdited.set(p, e);
        const rowInp = box.querySelector(`.cr-name-inp[data-path="${CSS.escape(p)}"]`);
        if (rowInp) rowInp.value = finalStem;
        const rowChk = box.querySelector(`.cr-chk[data-path="${CSS.escape(p)}"]`);
        if (rowChk) rowChk.checked = true;
        refreshApplyBtn();
      };
    });
    box.querySelectorAll(".cr-zoom").forEach((img) => {
      img.onclick = () => openCardPreviewModal({
        path: img.dataset.path,
        title: img.dataset.title,
        subtitle: img.dataset.sub,
      });
    });

    document.getElementById("cr-apply").onclick = () => {
      const todo = [];
      for (const it of crPlan.items || []) {
        const e = getEntry(it);
        const stem = (e.stem || "").trim();
        if (e.selected && stem) {
          todo.push({ path: it.path, new_name: `${stem}.png` });
        }
      }
      if (!todo.length) return;
      openModal(`
        <h3 style="margin-top:0">${escHtml(t("rename.confirm_title"))}</h3>
        <p>${escHtml(t("rename.confirm_desc", { count: todo.length }))}</p>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
          <button class="btn-ghost" id="cr-c-cancel" type="button">${escHtml(t("common.cancel"))}</button>
          <button class="btn-primary" id="cr-c-ok" type="button">${escHtml(t("rename.apply_btn", { count: todo.length }))}</button>
        </div>
      `);
      document.getElementById("cr-c-cancel").onclick = closeModal;
      document.getElementById("cr-c-ok").onclick = async () => {
        closeModal();
        try {
          const { job_id } = await api("/api/coord-rename/apply", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ items: todo }),
          });
          const res = await runJob(job_id);
          toast(t("rename.done_toast", { count: res.renamed_count, failed: (res.failed || []).length }), res.failed?.length ? "err" : "ok");
          await runPreview(1);
        } catch (e) {
          toast(t("rename.fail_toast", { msg: e.message }), "err");
        }
      };
    };
  }

  scanBtn.onclick = () => runPreview(1);
  folderSel.onchange = () => { crFolder = folderSel.value; if (crPlan) runPreview(1); };
  onlyGenChk.onchange = () => { crOnlyGeneric = onlyGenChk.checked; if (crPlan) runPreview(1); };
  authorChk.onchange = () => { crIncludeAuthor = authorChk.checked; if (crPlan) runPreview(crPage); };

  if (crPlan) {
    renderFolders();
    renderUndoBar();
    renderResults();
  } else {
    renderResults();
  }
  if (state.pendingOrganizeAutoScan) {
    state.pendingOrganizeAutoScan = false;
    runPreview(1);
  }
}
