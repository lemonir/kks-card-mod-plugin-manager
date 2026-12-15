import { api, closeModal, escHtml, humanSize, openModal, runJob, state, toast } from "/web/app.js";
import { attachEditorialCombobox, closeEditorialCombobox, copyText, getBackupRoot, renderChapterHeader } from "/web/editorial.js";
import { icon } from "/web/icons.js";

let tab = "organize";

// 按作者整理状态持久化
let orgKind = "zipmods";
let orgMode = "move";
let orgSrc = "";
let orgDst = "";
let orgScope = "root_only"; // root_only | root_and_unclassified | all_subdirs
let orgMoveUnclassified = false;
let orgPlan = null;
let orgSelected = new Set(); // 已勾选准备执行的 source 路径
let orgUnclassSelected = new Set(); // 未标明作者 tab 已勾选的 source 路径
let orgUcAuthorVal = "";
let orgViewTab = "place"; // place | unclassified
let orgPage = 1;
let orgQuery = "";
const ORG_PAGE_SIZE = 50;

// 去重状态持久化
let ddScope = "mods";
let ddStrategy = "content_hash";
let dedupPlan = null;
let ddPage = 1;
let ddPageSize = 20;
let ddFilter = "all"; // all | diff_ver | same_ver | enabled | suspect
let ddQuery = "";
// groupIndex -> { enabled: bool, keep: string }
let ddSelections = [];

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
      <button class="btn-ghost" id="card-zoom-close" type="button">${icon("close", "ico-sm")} 关闭</button>
    </div>
    <img class="card-zoom-img" src="${src}" alt="${escHtml(title || "card")}" />
    ${subtitle ? `<div class="item-sub" style="margin-bottom:6px">${escHtml(subtitle)}</div>` : ""}
    <div class="item-sub" style="word-break:break-all">路径：<code>${escHtml(path)}</code></div>
  `);
  document.getElementById("card-zoom-close").onclick = closeModal;
}

export function renderOrganizeView(container) {
  const pc = state.config.paths;
  if (!orgSrc) orgSrc = pc.mods_import_target;
  if (!orgDst) orgDst = pc.mods_import_target;

  const headerHtml = renderChapterHeader({
    num: "03",
    eyebrow: "CURATION & DEDUP",
    title: "整理与去重",
    subtitle: "按作者安全归档（zipmod 同库强制 move）及重复 / GUID 冲突安全隔离。",
  });

  container.innerHTML = `
    ${headerHtml}
    <div class="ed-tabs">
      <button class="ed-tab ${tab === "organize" ? "active" : ""}" data-tab="organize" type="button">${icon("folder", "ico-sm")} 按作者归档整理</button>
      <button class="ed-tab ${tab === "dedup" ? "active" : ""}" data-tab="dedup" type="button">${icon("layers", "ico-sm")} 重复与冲突清理</button>
    </div>
    <div id="org-body"></div>
  `;
  container.querySelectorAll("[data-tab]").forEach((b) => {
    b.onclick = () => { tab = b.dataset.tab; renderOrganizeView(container); };
  });

  const body = document.getElementById("org-body");
  if (tab === "organize") renderOrganizeTab(body, pc);
  else renderDedupTab(body);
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
          <option value="zipmods" ${orgKind === "zipmods" ? "selected" : ""}>zipmod（mods/MyMods/chara）</option>
          <option value="chara_f" ${orgKind === "chara_f" ? "selected" : ""}>女角色卡（female）</option>
          <option value="chara_m" ${orgKind === "chara_m" ? "selected" : ""}>男角色卡（male）</option>
          <option value="coordinate" ${orgKind === "coordinate" ? "selected" : ""}>服装卡（coordinate）</option>
        </select>
        <select id="org-mode">
          <option value="move" ${orgMode === "move" ? "selected" : ""}>move（移动，先备份）</option>
          <option value="copy" ${orgMode === "copy" ? "selected" : ""}>copy（复制，源保留）</option>
        </select>
        <select id="org-scope">
          <option value="root_only" ${orgScope === "root_only" ? "selected" : ""}>仅整理根目录散落文件（推荐 · 保护已有文件夹）</option>
          <option value="root_and_unclassified" ${orgScope === "root_and_unclassified" ? "selected" : ""}>根目录 + _未分类 内的直属文件</option>
          <option value="all_subdirs" ${orgScope === "all_subdirs" ? "selected" : ""}>递归全部子目录（谨慎 · 会移动子文件夹内文件）</option>
        </select>
        <span class="badge b-amber" id="org-redline">${icon("shield", "ico-sm")} zipmod 同库强制使用 move（防双 GUID）</span>
      </div>

      <div class="toolbar" style="margin-bottom:10px">
        <label style="font-size:12.5px;display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="org-move-unclass" ${orgMoveUnclassified ? "checked" : ""} />
          <span>将未标明作者的文件移入 <code>_未分类</code>（默认跳过不动，保护原位置）</span>
        </label>
      </div>

      <div id="org-scope-warn" class="editorial-callout is-amber ${orgScope === "all_subdirs" ? "" : "hidden"}">
        ${icon("warning", "ico-sm")} 已选择「递归全部子目录」：将会扫描你手动分类的文件夹并重新按卡内作者归档（已自动跳过 <code>_autosave</code>）。建议先预览后，在下方按来源目录取消不想动的文件夹。
      </div>

      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <div>
          <div class="item-sub" style="margin-bottom:3px">源目录</div>
          <div style="display:flex;gap:6px"><input id="org-src" style="flex:1" value="${escHtml(orgSrc)}" /><button class="btn-ghost" id="org-pick-src" type="button">浏览</button></div>
        </div>
        <div>
          <div class="item-sub" style="margin-bottom:3px">目标库目录</div>
          <div style="display:flex;gap:6px"><input id="org-dst" style="flex:1" value="${escHtml(orgDst)}" /><button class="btn-ghost" id="org-pick-dst" type="button">浏览</button></div>
        </div>
      </div>

      <div style="margin-top:12px;display:flex;gap:8px;align-items:center">
        <button class="btn-secondary" id="org-preview" type="button">${icon("search", "ico-sm")} 预览整理计划</button>
        <button class="btn-primary" id="org-apply" type="button" ${orgSelected.size ? "" : "disabled"}>${icon("check", "ico-sm")} 确认执行 (${orgSelected.size} 项)</button>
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
    applyBtn.innerHTML = `${icon("check", "ico-sm")} 确认执行 (${orgSelected.size} 项)`;
  }

  function renderPlanResult() {
    const resEl = document.getElementById("org-result");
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
        <button class="ed-tab ${orgViewTab === "place" ? "active" : ""}" data-org-view="place" type="button">拟归档 (${allPlace.length})</button>
        <button class="ed-tab ${orgViewTab === "unclassified" ? "active" : ""}" data-org-view="unclassified" type="button">未标明作者·已跳过 (${allUnclass.length})</button>
      </div>
    ` : "";

    resEl.innerHTML = `
      <div class="sticky-toolbar">
        <div class="toolbar">
          <div class="item-sub mono-num" id="org-plan-stats">
            共扫描 <b>${orgPlan.total}</b> 项：拟归档 <b>${orgPlan.to_place}</b> 项（已选 <b id="org-sel-num">${orgSelected.size}</b> 项）·
            已在位 ${orgPlan.in_place} ·
            未标明作者已跳过 ${orgPlan.skipped_unclassified || 0} ·
            坏包 ${orgPlan.unparsable}
          </div>
          <input id="org-filter-q" data-global-search placeholder="筛选文件名 / 原位置 / 作者… (按 / 聚焦)" value="${escHtml(orgQuery)}" style="margin-left:auto;width:240px" />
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
      const selNum = document.getElementById("org-sel-num");
      if (selNum) selNum.textContent = String(orgSelected.size);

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
            <span class="dd-group-label">来源目录快捷勾选：</span>
            <button class="btn-ghost btn-sm" id="org-sel-all" type="button">${ql ? `全选筛选 (${filteredSelCount}/${filtered.length})` : `全选 (${orgSelected.size}/${allPlace.length})`}</button>
            <button class="btn-ghost btn-sm" id="org-sel-none" type="button">全不选</button>
            <button class="btn-ghost btn-sm" id="org-sel-page-on" type="button">本页全选</button>
            <button class="btn-ghost btn-sm" id="org-sel-page-off" type="button">本页跳过</button>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:6px">
            ${srcDirs.map(([dir, totalInDir]) => {
              const itemsInDir = allPlace.filter((r) => (r.src_rel_dir || "") === dir);
              const checkedInDir = itemsInDir.filter((r) => orgSelected.has(r.source)).length;
              const allChecked = checkedInDir === itemsInDir.length && itemsInDir.length > 0;
              const isPartial = checkedInDir > 0 && !allChecked;
              const label = dir ? dir : "根目录";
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
            <button class="btn-ghost btn-sm" id="org-uc-sel-all" type="button">${ql ? `全选筛选 (${unclassFilteredSel}/${filtered.length})` : `全选 (${orgUnclassSelected.size}/${allUnclass.length})`}</button>
            <button class="btn-ghost btn-sm" id="org-uc-sel-none" type="button">全不选</button>
            <button class="btn-ghost btn-sm" id="org-uc-page-on" type="button">本页全选</button>
            <span class="dd-divider"></span>
            <input id="org-uc-author" value="${escHtml(orgUcAuthorVal)}" placeholder="输入补充作者名…" style="width:190px" />
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
              <input type="checkbox" id="org-uc-move" checked />
              <span>同时移入作者目录（先备份）</span>
            </label>
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
              <input type="checkbox" id="org-uc-write" />
              <span>同时写入卡内（KKEx，先备份校验）</span>
            </label>
            <button class="btn-primary btn-sm" id="org-uc-apply" type="button" style="margin-left:auto" ${orgUnclassSelected.size ? "" : "disabled"}>${icon("check", "ico-sm")} 应用作者 (${orgUnclassSelected.size})</button>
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
              <th style="width:36px">选</th>
              ${isCardKind ? `<th style="width:58px">预览</th>` : ""}
              <th>文件名</th>
              <th>原位置</th>
              <th>识别作者</th>
              <th>${orgViewTab === "unclassified" ? "状态" : "目标目录"}</th>
              <th>大小</th>
            </tr>
          </thead>
          <tbody>
            ${pageRows.map((r) => {
              const checked = orgViewTab === "place" ? orgSelected.has(r.source) : orgUnclassSelected.has(r.source);
              const srcLabel = r.src_rel_dir ? `<span class="badge b-amber">${escHtml(r.src_rel_dir)}</span>` : `<span class="badge b-muted">根目录</span>`;
              const targetCol = r.action === "skip_unclassified"
                ? `<span class="badge b-muted">跳过不动</span>`
                : `<span class="badge b-indigo">${escHtml(r.folder)}</span>`;
              const thumbCell = isCardKind
                ? `<td><img class="org-thumb" loading="lazy" src="/api/thumb?path=${encodeURIComponent(r.source)}" data-preview-src="${escHtml(r.source)}" data-preview-name="${escHtml(r.name)}" data-preview-sub="作者：${escHtml(r.author)} · ${r.action === "skip_unclassified" ? "未标明作者（跳过）" : `目标：${escHtml(r.folder)}`}" alt="${escHtml(r.name)}" /></td>`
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
            }).join("") || `<tr><td colspan="${colSpan}" style="text-align:center;color:var(--pe-ink-muted)">${baseList.length ? "当前筛选无匹配项" : "没有需要处理的文件"}</td></tr>`}
          </tbody>
        </table>
        ${totalPages > 1 ? `
          <div class="toolbar" style="margin-top:12px;justify-content:center">
            <button class="btn-ghost" id="org-pg-prev" type="button" ${orgPage <= 1 ? "disabled" : ""}>上一页</button>
            <span class="item-sub mono-num">第 ${orgPage} / ${totalPages} 页（共 ${filtered.length} 项）</span>
            <button class="btn-ghost" id="org-pg-next" type="button" ${orgPage >= totalPages ? "disabled" : ""}>下一页</button>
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
          if (!authorVal) { toast("请先输入补充的作者名", "err"); return; }

          const execUpdate = async () => {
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
              const wHint = res.written_count ? `，写入卡内 ${res.written_count} 张` : "";
              toast(`已为 ${res.updated.length} 张卡补充作者「${res.author}」${wHint}${res.failed.length ? `（失败 ${res.failed.length}）` : ""}`, res.failed.length && !res.updated.length ? "err" : "ok");
              orgUnclassSelected.clear();
              orgUcAuthorVal = "";
              document.getElementById("org-preview")?.click();
            } catch (err) {
              toast(`补充作者失败：${err.message}`, "err");
            }
          };

          if (!moveFiles && !writeCard) {
            execUpdate();
            return;
          }
          const actionsDesc = [
            moveFiles ? "安全移入该作者目录" : "",
            writeCard ? "写入卡片内 KKEx AuthorData" : "",
          ].filter(Boolean).join("并");
          openModal(`
            <h3>确认批量补充作者</h3>
            <p>将为已选的 <b>${chosen.length}</b> 张卡片补充作者 <code>${escHtml(authorVal)}</code>，并先全量备份至 <code>${escHtml(getBackupRoot(state))}</code> 后${actionsDesc}。</p>
            <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
              <button class="btn-ghost" id="uc-c-cancel" type="button">取消</button>
              <button class="btn-primary" id="uc-c-ok" type="button">确认应用 (${chosen.length})</button>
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
      if (res.busy) { toast("系统文件选择框已打开", "info"); return; }
      if (res.paths?.[0]) { orgSrc = res.paths[0]; srcInp.value = res.paths[0]; orgPlan = null; renderPlanResult(); }
    } catch (err) {
      toast(`打开选择框失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  };
  document.getElementById("org-pick-dst").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/dialog/pick", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind: "folder", initial_dir: dstInp.value }) });
      if (res.busy) { toast("系统文件选择框已打开", "info"); return; }
      if (res.paths?.[0]) { orgDst = res.paths[0]; dstInp.value = res.paths[0]; orgPlan = null; renderPlanResult(); }
    } catch (err) {
      toast(`打开选择框失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  };

  document.getElementById("org-preview").onclick = async () => {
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
      renderPlanResult();
    } catch (e) {
      toast(`预览失败：${e.message}`, "err");
    }
  };

  document.getElementById("org-apply").onclick = () => {
    if (!orgPlan || !orgSelected.size) return;
    const chosenRows = orgPlan.rows.filter((r) => r.action === "place" && orgSelected.has(r.source));
    const srcCounts = new Map();
    let hasSubdirSource = false;
    chosenRows.forEach((r) => {
      const k = r.src_rel_dir || "根目录";
      if (r.src_rel_dir) hasSubdirSource = true;
      srcCounts.set(k, (srcCounts.get(k) || 0) + 1);
    });
    const dirListHtml = Array.from(srcCounts.entries())
      .slice(0, 8)
      .map(([d, n]) => `<code>${escHtml(d)}</code> (${n})`)
      .join("、") + (srcCounts.size > 8 ? ` 等共 ${srcCounts.size} 个目录` : "");

    openModal(`
      <h3>确认执行归档整理</h3>
      <p>即将对已勾选的 <b>${chosenRows.length}</b> 个文件执行 <code>${escHtml(modeSel.value)}</code>（先全量备份到 <code>${escHtml(getBackupRoot(state))}</code>）。</p>
      <p class="item-sub">涉及来源目录：${dirListHtml}</p>
      ${hasSubdirSource ? `<div class="editorial-callout is-amber" style="margin-top:10px">注意：本次勾选包含现有子文件夹内的文件，执行后会按卡内识别的作者移动到新目录。</div>` : ""}
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
        <button class="btn-ghost" id="org-c-cancel" type="button">取消</button>
        <button class="btn-primary" id="org-c-ok" type="button">确认执行 (${chosenRows.length})</button>
      </div>
    `);
    document.getElementById("org-c-cancel").onclick = closeModal;
    document.getElementById("org-c-ok").onclick = async () => {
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
        toast(`整理完成：落位 ${res.placed} 项，跳过 ${res.skipped} 项，失败 ${res.failed.length} 项`, "ok");
        orgPlan = null;
        orgSelected.clear();
        renderPlanResult();
      } catch (e) {
        toast(`执行失败：${e.message}`, "err");
      }
    };
  };

  if (orgPlan) renderPlanResult();
}

function renderDedupTab(body) {
  const backupRoot = getBackupRoot(state);
  body.innerHTML = `
    <div class="editorial-panel" style="margin-bottom:14px">
      <div class="toolbar" style="margin-bottom:8px">
        <select id="dd-scope">
          <option value="mods" ${ddScope === "mods" ? "selected" : ""}>zipmod 全部库</option>
          <option value="chara_f" ${ddScope === "chara_f" ? "selected" : ""}>女角色卡</option>
          <option value="chara_m" ${ddScope === "chara_m" ? "selected" : ""}>男角色卡</option>
          <option value="coordinate" ${ddScope === "coordinate" ? "selected" : ""}>服装卡</option>
          <option value="scene" ${ddScope === "scene" ? "selected" : ""}>场景卡（Studio scene）</option>
        </select>
        <select id="dd-strategy">
          <option value="content_hash" ${ddStrategy === "content_hash" ? "selected" : ""}>内容完全重复（Size + SHA-256）</option>
          <option value="guid_conflict" ${ddStrategy === "guid_conflict" ? "selected" : ""}>同 GUID 多版本冲突（仅 zipmod）</option>
        </select>
        <button class="btn-secondary" id="dd-preview" type="button">${icon("search", "ico-sm")} 扫描重复</button>
        <button class="btn-danger" id="dd-apply" type="button" style="margin-left:auto" disabled>${icon("trash", "ico-sm")} 将未选中的 0 个多余副本移入隔离区</button>
      </div>
      <div class="item-sub">推荐顺序：文件完整 &gt; 最新版本 &gt; KKS 适配 &gt; STORE 标准包 &gt; 打包时间 &gt; 路径规范；未勾选副本会先全量备份再移入 <code>${escHtml(backupRoot)}</code> 隔离区（绝不直接删除）。</div>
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
        ? `${icon("trash", "ico-sm")} 将未选中的 ${paths.length} 个多余副本移入隔离区 (${keepCount} 组)`
        : `${icon("trash", "ico-sm")} 将未选中的 0 个多余副本移入隔离区`;
    }
    const sumEl = document.getElementById("dd-summary-line");
    if (sumEl && dedupPlan?.groups?.length) {
      const totalGroups = dedupPlan.groups.length;
      const filterHint = filtered.length !== totalGroups ? ` · 当前筛选 ${filtered.length} 组` : "";
      sumEl.innerHTML = `已勾选处理 <b>${keepCount}</b> / ${totalGroups} 组（本页已选 <b>${pageEnabled}</b> / ${pageEntries.length} 组${filterHint}）· 将隔离 <b>${paths.length}</b> 个多余副本`;
    }
  }

  function renderPagerHtml(idPrefix, page, totalPages) {
    if (totalPages <= 1) return "";
    const opts = [];
    for (let p = 1; p <= totalPages; p++) {
      opts.push(`<option value="${p}" ${p === page ? "selected" : ""}>第 ${p} / ${totalPages} 页</option>`);
    }
    return `
      <div class="dd-pager">
        <button class="btn-ghost btn-sm" id="${idPrefix}-prev" type="button" ${page <= 1 ? "disabled" : ""}>上一页</button>
        <select class="dd-page-select" id="${idPrefix}-jump">${opts.join("")}</select>
        <button class="btn-ghost btn-sm" id="${idPrefix}-next" type="button" ${page >= totalPages ? "disabled" : ""}>下一页</button>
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
        <span class="dd-group-label">本页：</span>
        <button class="btn-secondary btn-sm" id="dd-page-on" type="button" ${pageEntries.length ? "" : "disabled"}>本页全选 (${pageEntries.length})</button>
        <button class="btn-ghost btn-sm" id="dd-page-off" type="button" ${pageEntries.length ? "" : "disabled"}>本页全跳</button>
        <span class="dd-divider"></span>
        <span class="dd-group-label">${hasFilterOrQuery ? "筛选结果：" : "全库："}</span>
        <button class="btn-ghost btn-sm" id="dd-scope-on" type="button" ${filtered.length ? "" : "disabled"}>${hasFilterOrQuery ? `全选当前筛选 (${filtered.length})` : "全库全选"}</button>
        <button class="btn-ghost btn-sm" id="dd-scope-off" type="button" ${filtered.length ? "" : "disabled"}>${hasFilterOrQuery ? "跳过当前筛选" : "全库全跳"}</button>
        ${renderPagerHtml("dd-top", ddPage, totalPages)}
      </div>
    `;

    const cardsHtml = pageEntries.length ? pageEntries.map(({ g, gi }) => {
      const sel = ddSelections[gi];
      const statusBadges = [];
      if (g.suspect_different_mod) {
        statusBadges.push(`<span class="badge b-amber">${icon("warning", "ico-sm")} 疑似不同模组误撞 GUID · 默认跳过</span>`);
      } else if (g.low_overlap) {
        statusBadges.push(`<span class="badge b-amber">内容差异大 · 建议核对</span>`);
      }
      if (g.has_version_diff) {
        statusBadges.push(`<span class="badge b-indigo">多版本</span>`);
      }
      return `
        <div class="dd-group-card ${sel.enabled ? "" : "is-skipped"}" data-group="${gi}">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;gap:10px;flex-wrap:wrap">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <span style="font-weight:700" class="mono-num">组 #${gi + 1}</span>
              <code>${escHtml(g.key)}</code>
              <button type="button" class="copy-mini-btn dd-copy-key" data-key="${escHtml(g.key)}" title="复制标识">${icon("copy", "ico-sm")}</button>
              ${statusBadges.join("")}
            </div>
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer;white-space:nowrap">
              <input type="checkbox" class="dd-grp-chk" data-gi="${gi}" ${sel.enabled ? "checked" : ""} /> 处理本组
            </label>
          </div>
          ${g.items.map((it) => {
            const isKeep = sel.keep === it.path;
            const badgeCls = !sel.enabled ? "b-muted" : (isKeep ? "b-green" : "b-red");
            const badgeTxt = !sel.enabled ? "本组跳过" : (isKeep ? "将保留" : "隔离");
            const isCardScope = dedupPlan.scope !== "mods";
            return `
              <label style="display:flex;align-items:center;gap:8px;padding:4px 0;font-size:12.5px;cursor:pointer">
                <input type="radio" name="keep_${gi}" value="${escHtml(it.path)}" ${isKeep ? "checked" : ""} ${sel.enabled ? "" : "disabled"} />
                ${isCardScope ? `<img class="org-thumb" loading="lazy" src="/api/thumb?path=${encodeURIComponent(it.path)}" data-preview-src="${escHtml(it.path)}" data-preview-name="${escHtml(it.name)}" data-preview-sub="组 #${gi + 1} · ${humanSize(it.size)}" alt="${escHtml(it.name)}" />` : ""}
                <span class="badge dd-badge ${badgeCls}">${badgeTxt}</span>
                ${it.recommended_keep ? `<span class="badge b-cyan">推荐${it.recommend_reason ? ` · ${escHtml(it.recommend_reason)}` : ""}</span>` : ""}
                ${it.valid === false ? `<span class="badge b-red">坏包</span>` : ""}
                <span style="word-break:break-all">${escHtml(it.path)}</span>
                <span class="dd-meta-row">${escHtml(formatItemMeta(it))}</span>
              </label>
            `;
          }).join("")}
        </div>
      `;
    }).join("") : `<div class="editorial-panel" style="text-align:center;color:var(--pe-ink-muted)">当前筛选条件下没有匹配的重复组</div>`;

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
        toast(`已全选常规组，自动跳过 ${skippedSuspect} 组疑似不同模组误撞 GUID`, "ok");
      }
    };
    document.getElementById("dd-scope-off").onclick = () => {
      filtered.forEach(({ gi }) => { ddSelections[gi].enabled = false; });
      renderDedupGroupsRegion();
    };

    grpReg.querySelectorAll(".dd-copy-key").forEach((b) => {
      b.onclick = () => copyText(b.dataset.key, "标识", toast);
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

    // 单组勾选局部 DOM 刷新，避免滚回顶部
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
            b.textContent = !enabled ? "本组跳过" : (keep ? "将保留" : "隔离");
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
            b.textContent = keep ? "将保留" : "隔离";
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
    const resEl = document.getElementById("dd-result");
    if (!dedupPlan) {
      resEl.innerHTML = "";
      updateSummaryAndApplyBtn();
      return;
    }
    if (!dedupPlan.groups.length) {
      resEl.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--st-green)">${icon("check-circle", "ico-sm")} 未发现重复或冲突项</div>`;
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
          <button class="pill ${ddFilter === "all" ? "active" : ""}" data-dd-filter="all" type="button">全部 (${dedupPlan.groups.length})</button>
          ${isGuidMode ? `
            <button class="pill ${ddFilter === "diff_ver" ? "active" : ""}" data-dd-filter="diff_ver" type="button">版本不同 (${diffVerCount})</button>
            <button class="pill ${ddFilter === "same_ver" ? "active" : ""}" data-dd-filter="same_ver" type="button">同版不同包 (${sameVerCount})</button>
          ` : ""}
          <button class="pill ${ddFilter === "enabled" ? "active" : ""}" data-dd-filter="enabled" type="button">已勾选处理</button>
          ${suspectCount > 0 ? `
            <button class="pill ${ddFilter === "suspect" ? "active" : ""}" data-dd-filter="suspect" type="button">${icon("warning", "ico-sm")} 疑似误撞 (${suspectCount})</button>
          ` : ""}
          <input id="dd-search-q" data-global-search placeholder="搜索 GUID / 文件名 / 路径… (按 / 聚焦)" value="${escHtml(ddQuery)}" style="margin-left:auto;width:230px" />
          <select id="dd-page-size" title="每页显示组数">
            <option value="20" ${ddPageSize === 20 ? "selected" : ""}>20 组/页</option>
            <option value="30" ${ddPageSize === 30 ? "selected" : ""}>30 组/页</option>
            <option value="50" ${ddPageSize === 50 ? "selected" : ""}>50 组/页</option>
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

  async function runDedupPreview(preserveState = null) {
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
      renderDedupList();
    } catch (e) {
      toast(`扫描失败：${e.message}`, "err");
    }
  }

  document.getElementById("dd-preview").onclick = () => runDedupPreview(null);

  document.getElementById("dd-apply").onclick = () => {
    const { pageEntries } = getCurrentPageEntries();
    const { keepCount, paths, pageEnabled, otherEnabled } = getQuarantineStats(pageEntries);
    if (!paths.length) return;
    const crossPageHint = otherEnabled > 0
      ? `<div class="editorial-callout is-amber" style="margin-top:10px">提示：当前共有 <b>${keepCount}</b> 组被勾选（本页 <b>${pageEnabled}</b> 组，其它页 <b>${otherEnabled}</b> 组）。若只想处理当前页，可取消后先点「全库全跳」再点「本页全选」。</div>`
      : "";
    openModal(`
      <h3>确认隔离多余副本</h3>
      <p>本次将处理 <b>${keepCount}</b> 组（本页 ${pageEnabled} 组，其它页 ${otherEnabled} 组），保留 <b>${keepCount}</b> 个选中文件，并将未选中的 <b>${paths.length}</b> 个多余副本先全量备份，再移入 <code>${escHtml(getBackupRoot(state))}</code> 隔离区。</p>
      ${crossPageHint}
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
        <button class="btn-ghost" id="dd-c-cancel" type="button">取消</button>
        <button class="btn-danger" id="dd-c-ok" type="button">确认移入隔离区 (${paths.length})</button>
      </div>
    `);
    document.getElementById("dd-c-cancel").onclick = closeModal;
    document.getElementById("dd-c-ok").onclick = async () => {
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
        toast(`已安全隔离 ${res.quarantined_count} 个副本到 ${res.backup_session}`, "ok");
        await runDedupPreview({ map: preserved, page: prevPage });
      } catch (e) {
        toast(`隔离失败：${e.message}`, "err");
      }
    };
  };

  if (dedupPlan) renderDedupList();
}
