import { api, closeModal, escHtml, humanSize, openModal, runJob, state, toast } from "/web/app.js";
import { attachEditorialCombobox, closeEditorialCombobox, getBackupRoot, renderChapterHeader } from "/web/editorial.js";
import { icon } from "/web/icons.js";

let currentSession = null;
let filterKind = "all";
let filterStatus = "all";
let filterOrigin = "all";
let filterQuery = "";
let groupByOrigin = true;
let onlySelected = false;
let collapsedOrigins = new Set();
let importPage = 1;
const IMPORT_PAGE_SIZE = 50;

const KIND_BADGE = {
  chara_f: ["女角色卡", "b-kind"],
  chara_m: ["男角色卡", "b-kind"],
  coordinate: ["服装卡", "b-kind"],
  scene: ["场景卡", "b-kind"],
  zipmod: ["zipmod", "b-kind"],
};

const STATUS_BADGE = {
  import: ["可入库", "b-green"],
  duplicate: ["已存在", "b-muted"],
  dup_in_batch: ["本批重复", "b-muted"],
  version_conflict: ["版本冲突", "b-amber"],
  error: ["损坏/异常", "b-red"],
};

function originIcon(kind) {
  if (kind === "archive") return icon("archive", "ico-sm");
  if (kind === "folder") return icon("folder", "ico-sm");
  return icon("file", "ico-sm");
}

function resetImportFilters() {
  filterKind = "all";
  filterStatus = "all";
  filterOrigin = "all";
  filterQuery = "";
  onlySelected = false;
  collapsedOrigins = new Set();
  importPage = 1;
}

export async function handleImportDrop(paths) {
  if (!paths || !paths.length) return;
  try {
    const { job_id } = await api("/api/import/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths }),
    });
    currentSession = await runJob(job_id);
    resetImportFilters();
    renderImportView(document.getElementById("view-container"));
  } catch (e) {
    toast(`预览失败：${e.message}`, "err");
  }
}

async function handleBrowserFileUpload(fileList) {
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f, f.name);
  try {
    const res = await fetch("/api/import/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || "上传失败");
    currentSession = await runJob(data.job_id);
    resetImportFilters();
    renderImportView(document.getElementById("view-container"));
  } catch (e) {
    toast(`预览失败：${e.message}`, "err");
  }
}

function getOriginStats(items, originKey) {
  const inOrig = items.filter((it) => (it.origin_group || "local_files") === originKey);
  const selectable = inOrig.filter((it) => it.status !== "error");
  const selected = inOrig.filter((it) => it.selected).length;
  return { total: inOrig.length, selectable: selectable.length, selected, items: inOrig };
}

function toggleOriginSelection(items, originKey, checked) {
  const inOrig = items.filter((it) => (it.origin_group || "local_files") === originKey && it.status !== "error");
  if (!checked) {
    inOrig.forEach((it) => { it.selected = false; });
    return;
  }
  const importables = inOrig.filter((it) => it.status === "import");
  const targets = importables.length ? importables : inOrig;
  targets.forEach((it) => { it.selected = true; });
}

function syncOriginCheckboxes(container) {
  if (!currentSession) return;
  const items = currentSession.items;
  container.querySelectorAll(".imp-origin-chk, .imp-group-chk").forEach((chk) => {
    const key = chk.dataset.origin;
    const st = getOriginStats(items, key);
    chk.disabled = st.selectable === 0;
    chk.checked = st.selectable > 0 && st.selected === st.total;
    chk.indeterminate = st.selected > 0 && st.selected < st.total;
    const chipCnt = container.querySelector(`.origin-chip-cnt[data-origin="${CSS.escape(key)}"]`);
    if (chipCnt) chipCnt.textContent = `(${st.selected}/${st.total})`;
    const grpCnt = container.querySelector(`.imp-group-cnt[data-origin="${CSS.escape(key)}"]`);
    if (grpCnt) grpCnt.textContent = `已选 ${st.selected} / 共 ${st.total}`;
  });
}

function updateStickyBar(container) {
  if (!currentSession) return;
  const selectedCount = currentSession.items.filter((i) => i.selected).length;
  const countEl = container.querySelector("#imp-sel-count");
  const onlySelLbl = container.querySelector("#imp-only-sel-count");
  const btn = container.querySelector("#btn-confirm-import");
  if (countEl) countEl.textContent = `已勾选 ${selectedCount} 项`;
  if (onlySelLbl) onlySelLbl.textContent = `仅显示已勾选 (${selectedCount})`;
  if (btn) {
    btn.disabled = selectedCount === 0;
    btn.innerHTML = `${icon("check", "ico-sm")} 确认导入 ${selectedCount} 项`;
  }
}

function openImportZoomModal(it) {
  const src = `/api/import/thumb/${currentSession.session_id}/${it.id}`;
  openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px">
      <h3 style="margin:0;font-size:16px;word-break:break-all">${escHtml(it.display_name || it.name)}</h3>
      <button class="btn-ghost" id="imp-zoom-close" type="button">${icon("close", "ico-sm")} 关闭</button>
    </div>
    <img class="card-zoom-img" src="${src}" alt="${escHtml(it.name)}" />
    <div class="item-sub" style="margin-bottom:4px">
      来源：<b>${escHtml(it.origin_label || it.origin)}</b> · 识别作者：<b>${escHtml(it.author || "未标明")}</b> → 目标目录：<code>${escHtml(it.folder)}</code>
    </div>
    <div class="item-sub" style="word-break:break-all">
      文件：<code>${escHtml(it.rel_path || it.name)}</code> · <span class="mono-num">${humanSize(it.size)}</span>${it.missing_count > 0 ? ` · 缺 ${it.missing_count} Mod` : ""}
    </div>
  `);
  document.getElementById("imp-zoom-close").onclick = closeModal;
}

function renderImportRow(it) {
  const [kLabel, kCls] = KIND_BADGE[it.kind] || [it.kind, "b-kind"];
  const [sLabel, sCls] = STATUS_BADGE[it.status] || [it.status, "b-muted"];
  const isCard = ["chara_f", "chara_m", "coordinate", "scene"].includes(it.kind);
  const thumbHtml = isCard
    ? `<img class="import-thumb is-zoomable" loading="lazy" data-zoom-id="${it.id}" src="/api/import/thumb/${currentSession.session_id}/${it.id}" title="点击放大预览" alt="${escHtml(it.display_name || it.name)}" />`
    : `<div class="import-thumb-placeholder" aria-hidden="true">${icon("package", "ico-lg")}</div>`;
  const missBadge = it.missing_count > 0
    ? `<button type="button" class="badge b-amber" style="cursor:pointer" data-miss="${it.id}">缺 ${it.missing_count} Mod</button>`
    : "";
  const conflictNote = it.conflict
    ? `<div class="item-sub" style="color:var(--st-amber)">旧版 ${escHtml(it.conflict.existing_version || "?")} (${escHtml(it.conflict.existing_path)}) → 新版 ${escHtml(it.conflict.new_version || "?")}（勾选将先备份隔离旧版）</div>`
    : "";

  const oGroup = it.origin_group || "local_files";
  const oLabel = it.origin_label || it.origin || "本地散落文件";
  const oIcon = originIcon(it.origin_kind);
  const relDir = it.rel_path && it.rel_path !== it.name ? it.rel_path : "";
  const showRawName = it.display_name && it.display_name !== it.name && !relDir.endsWith(it.name);

  const metaParts = [];
  if (it.game) metaParts.push(it.game);
  if (isCard && it.missing_count === 0 && it.mod_count) metaParts.push(`依赖完整(${it.mod_count})`);
  metaParts.push(humanSize(it.size));

  const authorBadges = [
    it.author_source === "inferred_archive"
      ? `<span class="badge b-cyan" title="${escHtml(it.inferred_from || "同包推断")}">${icon("sparkles", "ico-sm")} 同包推断</span>`
      : "",
    it.author_matched_existing
      ? `<span class="badge b-indigo" title="跨语言/别名自动对齐至库内已有目录">${icon("globe", "ico-sm")} 等价对齐</span>`
      : "",
  ].filter(Boolean).join(" ");

  return `
    <div class="import-row ${it.status === "version_conflict" ? "is-conflict" : ""} ${it.status === "error" ? "is-error" : ""}">
      <input type="checkbox" class="imp-chk" data-id="${it.id}" ${it.selected ? "checked" : ""} ${it.status === "error" ? "disabled" : ""} aria-label="选择 ${escHtml(it.display_name || it.name)}" />
      ${thumbHtml}
      <div style="min-width:0">
        <div class="import-row-head">
          <div class="import-row-title-grp">
            <span class="import-row-name">${escHtml(it.display_name || it.name)}</span>
            <span class="badge ${kCls}">${kLabel}</span>
            <span class="badge ${sCls}">${sLabel}</span>
            ${missBadge}
          </div>
          <span class="import-row-meta">${escHtml(metaParts.join(" · "))}</span>
        </div>
        <div class="import-origin-line">
          <button type="button" class="import-origin-tag" data-fo="${escHtml(oGroup)}" title="点击按此来源筛选">${oIcon} ${escHtml(oLabel)}</button>
          ${relDir ? `<span class="import-rel-path">${escHtml(relDir)}</span>` : ""}
          ${showRawName ? `<span class="import-rel-path">(${escHtml(it.name)})</span>` : ""}
          ${it.guid ? `<span class="import-rel-path">GUID: ${escHtml(it.guid)}</span>` : ""}
        </div>
        <div class="item-sub">${escHtml(it.reason)}${it.author && it.author !== it.folder ? ` · 卡内作者：${escHtml(it.author)}` : ""}</div>
        ${conflictNote}
      </div>
      <div>
        <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin-bottom:3px">
          <span style="font-size:11px;color:var(--pe-ink-muted)">目标作者目录</span>
          ${authorBadges}
        </div>
        <input class="author-input" data-folder-id="${it.id}" value="${escHtml(it.folder || "")}" ${it.status === "error" ? "disabled" : ""} />
      </div>
    </div>
  `;
}

function deriveOrigins(items) {
  if (Array.isArray(currentSession?.origins) && currentSession.origins.length) {
    return currentSession.origins;
  }
  const map = new Map();
  for (const it of items) {
    const key = it.origin_group || "local_files";
    if (!map.has(key)) {
      map.set(key, {
        key,
        label: it.origin_label || it.origin || "本地散落文件",
        kind: it.origin_kind || "file",
        total: 0,
      });
    }
    map.get(key).total += 1;
  }
  return Array.from(map.values());
}

export function renderImportView(container) {
  const headerHtml = renderChapterHeader({
    num: "01",
    eyebrow: "SMART INGESTION",
    title: "一键智能导入",
    subtitle: "拖入压缩包、文件夹或散落角色卡 / 服装卡 / zipmod，自动识别归属并查重入库。",
  });

  if (!currentSession) {
    container.innerHTML = `
      ${headerHtml}
      <div class="dropzone-editorial" id="import-dropzone">
        <div class="dz-watermark" data-parallax="0.12" aria-hidden="true">IN</div>
        <div class="dz-ring" data-parallax="0.20" aria-hidden="true"></div>
        <div class="dz-rule" data-parallax="0.26" aria-hidden="true"></div>
        <div class="dz-content">
          <div class="dz-kicker">${icon("import", "ico-sm")} DROP ARCHIVES · FOLDERS · CARDS</div>
          <div class="drop-title">将压缩包、文件夹或卡片 / zipmod 拖入此处</div>
          <div class="drop-desc">
            支持 <code>.zip</code> / <code>.7z</code> / <code>.rar</code>（含嵌套包、Shift-JIS 日语编码）、女/男角色卡、服装卡、Studio 场景卡与 <code>.zipmod</code> / <code>.xltd</code>。<br/>
            入库前自动查重与跨语言作者对齐，绝不覆盖已有文件。
          </div>
          <div class="drop-actions">
            <button class="btn-primary" id="btn-pick-files" type="button">${icon("archive", "ico-sm")} 选择文件 / 压缩包</button>
            <button class="btn-secondary" id="btn-pick-folder" type="button">${icon("folder", "ico-sm")} 选择文件夹</button>
            <button class="btn-ghost" id="btn-paste-path" type="button">${icon("file", "ico-sm")} 输入本地路径</button>
          </div>
        </div>
      </div>
    `;
    const dz = document.getElementById("import-dropzone");
    dz.ondragover = (e) => { e.preventDefault(); dz.classList.add("dragover"); };
    dz.ondragleave = () => dz.classList.remove("dragover");
    dz.ondrop = (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      // pywebview 桌面窗壳下由原生 DOMEventHandler 零拷贝接管，避免触发大文件 HTTP 上传
      if (window.__isPyWebView || window.pywebview) return;
      const files = Array.from(e.dataTransfer?.files || []);
      const nativePaths = files.map((f) => f.path || f.pywebviewFullPath).filter(Boolean);
      if (nativePaths.length) handleImportDrop(nativePaths);
      else if (files.length) handleBrowserFileUpload(files);
    };
    async function pickDialogWithBtn(btnEl, kind) {
      if (!btnEl || btnEl.disabled) return;
      btnEl.disabled = true;
      try {
        const res = await api("/api/dialog/pick", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind }),
        });
        if (res.busy) {
          toast("系统文件选择框已打开，请先完成或关闭当前选择框", "info");
          return;
        }
        if (res.paths?.length) handleImportDrop(res.paths);
      } catch (e) {
        toast(`打开选择框失败：${e.message}`, "err");
      } finally {
        btnEl.disabled = false;
      }
    }
    document.getElementById("btn-pick-files").onclick = (e) => pickDialogWithBtn(e.currentTarget, "archives");
    document.getElementById("btn-pick-folder").onclick = (e) => pickDialogWithBtn(e.currentTarget, "folder");
    document.getElementById("btn-paste-path").onclick = () => {
      openModal(`
        <h3>输入本地文件或文件夹路径</h3>
        <p class="item-sub" style="margin-bottom:10px">每行一个路径，支持压缩包或文件夹</p>
        <textarea id="paste-paths-input" rows="4" style="width:100%" placeholder="D:\\Downloads\\..."></textarea>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
          <button class="btn-ghost" id="m-cancel" type="button">取消</button>
          <button class="btn-primary" id="m-ok" type="button">开始预览</button>
        </div>
      `);
      document.getElementById("m-cancel").onclick = closeModal;
      document.getElementById("m-ok").onclick = () => {
        const lines = document.getElementById("paste-paths-input").value.split(/\r?\n/).map((s) => s.trim().replace(/^"|"$/g, "")).filter(Boolean);
        closeModal();
        if (lines.length) handleImportDrop(lines);
      };
    };
    return;
  }

  const s = currentSession.summary;
  const items = currentSession.items;
  const origins = deriveOrigins(items);
  if (filterOrigin !== "all" && !origins.some((o) => o.key === filterOrigin)) {
    filterOrigin = "all";
  }

  const allAuthors = Array.from(new Set(Object.values(currentSession.existing_authors || {}).flat())).sort();
  const selectedCount = items.filter((i) => i.selected).length;
  const backupRoot = getBackupRoot(state);

  const originPanelHtml = origins.length ? `
    <div class="editorial-panel import-origin-panel">
      <div class="dd-action-bar">
        <span class="dd-group-label">来源分类与勾选（共 ${origins.length} 个来源）：</span>
        <button class="btn-ghost btn-sm" id="imp-vis-all" type="button">当前筛选全选</button>
        <button class="btn-ghost btn-sm" id="imp-vis-none" type="button">当前筛选取消</button>
        <label style="margin-left:auto;display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
          <input type="checkbox" id="imp-group-by-origin" ${groupByOrigin ? "checked" : ""} />
          <span>按来源分组展示</span>
        </label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
          <input type="checkbox" id="imp-only-selected" ${onlySelected ? "checked" : ""} />
          <span id="imp-only-sel-count">仅显示已勾选 (${selectedCount})</span>
        </label>
      </div>
      <div class="import-origin-chips">
        <button class="pill ${filterOrigin === "all" ? "active" : ""}" data-fo="all" type="button">全部来源 (${items.length})</button>
        ${origins.map((orig) => {
          const st = getOriginStats(items, orig.key);
          const isAct = filterOrigin === orig.key;
          return `
            <div class="origin-chip ${isAct ? "active" : ""}">
              <input type="checkbox" class="imp-origin-chk" data-origin="${escHtml(orig.key)}" title="勾选/取消此来源全部内容" />
              <button type="button" class="origin-chip-btn" data-fo="${escHtml(orig.key)}" title="点击仅显示此来源">
                <span>${originIcon(orig.kind)} ${escHtml(orig.label)}</span>
                <span class="origin-chip-cnt" data-origin="${escHtml(orig.key)}">(${st.selected}/${st.total})</span>
              </button>
            </div>
          `;
        }).join("")}
      </div>
    </div>
  ` : "";

  container.innerHTML = `
    ${headerHtml}

    <div class="sticky-toolbar">
      <div class="ed-tabs" style="margin-bottom:10px">
        <button class="ed-tab ${filterKind === "all" && filterStatus === "all" ? "active" : ""}" data-fk="all" type="button">全部 (${s.total_items})</button>
        ${s.chara_f ? `<button class="ed-tab ${filterKind === "chara_f" ? "active" : ""}" data-fk="chara_f" type="button">女角色卡 (${s.chara_f})</button>` : ""}
        ${s.chara_m ? `<button class="ed-tab ${filterKind === "chara_m" ? "active" : ""}" data-fk="chara_m" type="button">男角色卡 (${s.chara_m})</button>` : ""}
        ${s.coordinate ? `<button class="ed-tab ${filterKind === "coordinate" ? "active" : ""}" data-fk="coordinate" type="button">服装卡 (${s.coordinate})</button>` : ""}
        ${s.scene ? `<button class="ed-tab ${filterKind === "scene" ? "active" : ""}" data-fk="scene" type="button">场景卡 (${s.scene})</button>` : ""}
        ${s.zipmod ? `<button class="ed-tab ${filterKind === "zipmod" ? "active" : ""}" data-fk="zipmod" type="button">zipmod (${s.zipmod})</button>` : ""}
        <span style="margin-left:auto"></span>
        ${s.conflicts ? `<button class="pill ${filterStatus === "conflict" ? "active" : ""}" data-fs="conflict" type="button">${icon("warning", "ico-sm")} 版本冲突 (${s.conflicts})</button>` : ""}
        <button class="pill ${filterStatus === "dup" ? "active" : ""}" data-fs="dup" type="button">重复 (${s.duplicates})</button>
      </div>

      <div class="toolbar">
        <button class="btn-secondary" id="btn-sel-all" type="button">全选可入库项</button>
        <button class="btn-ghost" id="btn-sel-none" type="button">全部取消</button>
        <input id="imp-search" data-global-search placeholder="筛选文件名 / 来源 / 作者 / GUID… (按 / 聚焦)" value="${escHtml(filterQuery)}" style="width:240px" />
        <div style="display:flex;gap:6px;align-items:center;margin-left:auto;flex-wrap:wrap">
          <input id="batch-author" placeholder="批量指定作者目录…" style="width:165px" />
          <button class="btn-secondary" id="btn-apply-author" type="button">应用到已勾选</button>
          <button class="btn-ghost" id="btn-reset-import" type="button">重新选择</button>
        </div>
      </div>
    </div>

    ${originPanelHtml}
    <div id="imp-list-region"></div>

    ${currentSession.skipped.length ? `
      <details class="editorial-panel" style="margin-top:14px">
        <summary style="cursor:pointer;font-weight:600">已自动跳过 ${currentSession.skipped.length} 个非卡片/覆盖资源文件（点击展开）</summary>
        <div style="margin-top:8px;max-height:220px;overflow:auto">
          ${currentSession.skipped.slice(0, 120).map((sk) => `<div class="item-sub">• ${escHtml(sk.name)} — ${escHtml(sk.reason)} (${escHtml(sk.origin)})</div>`).join("")}
        </div>
      </details>
    ` : ""}

    <div class="sticky-bar">
      <div>
        <b id="imp-sel-count" class="mono-num">已勾选 ${selectedCount} 项</b>
        <span class="item-sub" style="margin-left:10px">绝不覆盖已有文件，版本升级将先备份旧版至 <code>${escHtml(backupRoot)}</code></span>
      </div>
      <button class="btn-primary" id="btn-confirm-import" type="button" ${selectedCount === 0 ? "disabled" : ""}>${icon("check", "ico-sm")} 确认导入 ${selectedCount} 项</button>
    </div>
  `;

  function getVisibleAll() {
    const ql = filterQuery.trim().toLowerCase();
    return items.filter((it) => {
      if (filterKind !== "all" && it.kind !== filterKind) return false;
      if (filterOrigin !== "all" && (it.origin_group || "local_files") !== filterOrigin) return false;
      if (onlySelected && !it.selected) return false;
      if (filterStatus === "conflict" && it.status !== "version_conflict") return false;
      if (filterStatus === "dup" && !["duplicate", "dup_in_batch"].includes(it.status)) return false;
      if (ql) {
        const hay = `${it.name} ${it.display_name || ""} ${it.author || ""} ${it.folder || ""} ${it.guid || ""} ${it.origin || ""} ${it.origin_label || ""} ${it.rel_path || ""} ${it.reason || ""}`.toLowerCase();
        if (!hay.includes(ql)) return false;
      }
      return true;
    });
  }

  function renderImportListRegion() {
    const region = document.getElementById("imp-list-region");
    if (!region) return;
    const visibleAll = getVisibleAll();
    const totalPages = Math.max(1, Math.ceil(visibleAll.length / IMPORT_PAGE_SIZE));
    if (importPage > totalPages) importPage = totalPages;
    const start = (importPage - 1) * IMPORT_PAGE_SIZE;
    const visible = visibleAll.slice(start, start + IMPORT_PAGE_SIZE);

    let listBodyHtml = "";
    if (!visible.length) {
      listBodyHtml = `<div class="editorial-panel" style="text-align:center;color:var(--pe-ink-muted)">${onlySelected ? "当前筛选下暂无已勾选项" : "当前筛选条件无匹配项"}</div>`;
    } else if (groupByOrigin) {
      const groups = new Map();
      for (const it of visible) {
        const og = it.origin_group || "local_files";
        if (!groups.has(og)) {
          groups.set(og, {
            key: og,
            label: it.origin_label || it.origin || "本地散落文件",
            kind: it.origin_kind || "file",
            rows: [],
          });
        }
        groups.get(og).rows.push(it);
      }
      listBodyHtml = Array.from(groups.values()).map((grp) => {
        const collapsed = collapsedOrigins.has(grp.key);
        const st = getOriginStats(items, grp.key);
        const kindCounts = {};
        st.items.forEach((x) => { kindCounts[x.kind] = (kindCounts[x.kind] || 0) + 1; });
        const kindBadges = Object.entries(kindCounts).map(([k, cnt]) => {
          const [kl, kc] = KIND_BADGE[k] || [k, "b-muted"];
          return `<span class="badge ${kc}">${kl} ${cnt}</span>`;
        }).join(" ");
        return `
          <div class="import-group">
            <div class="import-group-header">
              <input type="checkbox" class="imp-group-chk" data-origin="${escHtml(grp.key)}" title="勾选/取消该来源全部内容" />
              <button type="button" class="import-group-toggle" data-toggle-origin="${escHtml(grp.key)}" title="展开/折叠">${icon(collapsed ? "chevron-right" : "chevron-down", "ico-sm")}</button>
              <span class="import-group-title">${originIcon(grp.kind)} ${escHtml(grp.label)}</span>
              ${kindBadges}
              <span class="item-sub imp-group-cnt mono-num" data-origin="${escHtml(grp.key)}" style="margin-left:auto">已选 ${st.selected} / 共 ${st.total}</span>
              <button type="button" class="btn-ghost btn-sm imp-group-author" data-origin="${escHtml(grp.key)}">整组设作者</button>
            </div>
            ${collapsed ? "" : `<div class="import-list">${grp.rows.map(renderImportRow).join("")}</div>`}
          </div>
        `;
      }).join("");
    } else {
      listBodyHtml = `<div class="import-list">${visible.map(renderImportRow).join("")}</div>`;
    }

    const pagerHtml = totalPages > 1 ? `
      <div class="toolbar" style="margin-top:12px;justify-content:center">
        <button class="btn-ghost" id="imp-pg-prev" type="button" ${importPage <= 1 ? "disabled" : ""}>上一页</button>
        <span class="item-sub mono-num">第 ${importPage} / ${totalPages} 页（共 ${visibleAll.length} 项）</span>
        <button class="btn-ghost" id="imp-pg-next" type="button" ${importPage >= totalPages ? "disabled" : ""}>下一页</button>
      </div>
    ` : "";

    region.innerHTML = `${listBodyHtml}${pagerHtml}`;
    syncOriginCheckboxes(container);
    updateStickyBar(container);

    region.querySelectorAll("[data-fo]").forEach((b) => {
      b.onclick = () => {
        const target = b.dataset.fo;
        filterOrigin = (target !== "all" && filterOrigin === target) ? "all" : target;
        importPage = 1;
        renderImportView(container);
      };
    });
    region.querySelectorAll(".imp-group-chk").forEach((chk) => {
      chk.onchange = () => {
        toggleOriginSelection(items, chk.dataset.origin, chk.checked);
        renderImportListRegion();
      };
    });
    region.querySelectorAll("[data-toggle-origin]").forEach((btn) => {
      btn.onclick = () => {
        const key = btn.dataset.toggleOrigin;
        if (collapsedOrigins.has(key)) collapsedOrigins.delete(key);
        else collapsedOrigins.add(key);
        renderImportListRegion();
      };
    });
    region.querySelectorAll(".imp-group-author").forEach((btn) => {
      btn.onclick = () => {
        const key = btn.dataset.origin;
        const preset = document.getElementById("batch-author")?.value.trim() || "";
        if (preset) {
          items.forEach((it) => {
            if ((it.origin_group || "local_files") === key && it.status !== "error") it.folder = preset;
          });
          renderImportListRegion();
          toast(`已将该来源所有项目作者目录设为 ${preset}`, "ok");
          return;
        }
        const origLabel = origins.find((o) => o.key === key)?.label || key;
        openModal(`
          <h3>整组指定作者目录</h3>
          <p class="item-sub" style="margin-bottom:10px">来源：<b>${escHtml(origLabel)}</b></p>
          <input id="grp-author-inp" placeholder="输入目标作者目录名…" style="width:100%" />
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
            <button class="btn-ghost" id="m-cancel" type="button">取消</button>
            <button class="btn-primary" id="m-ok" type="button">应用到整组</button>
          </div>
        `);
        attachEditorialCombobox(document.getElementById("grp-author-inp"), allAuthors);
        document.getElementById("m-cancel").onclick = () => { closeEditorialCombobox(); closeModal(); };
        document.getElementById("m-ok").onclick = () => {
          const val = document.getElementById("grp-author-inp").value.trim();
          closeEditorialCombobox();
          closeModal();
          if (!val) return;
          items.forEach((it) => {
            if ((it.origin_group || "local_files") === key && it.status !== "error") it.folder = val;
          });
          renderImportListRegion();
          toast(`已将该来源所有项目作者目录设为 ${val}`, "ok");
        };
      };
    });

    if (totalPages > 1) {
      document.getElementById("imp-pg-prev").onclick = () => { importPage--; renderImportListRegion(); };
      document.getElementById("imp-pg-next").onclick = () => { importPage++; renderImportListRegion(); };
    }

    region.querySelectorAll(".imp-chk").forEach((chk) => {
      chk.onchange = () => {
        const it = items.find((x) => x.id === chk.dataset.id);
        if (it) it.selected = chk.checked;
        if (onlySelected) {
          renderImportListRegion();
          return;
        }
        updateStickyBar(container);
        syncOriginCheckboxes(container);
      };
    });
    region.querySelectorAll("[data-zoom-id]").forEach((img) => {
      img.onclick = () => {
        const it = items.find((x) => x.id === img.dataset.zoomId);
        if (it) openImportZoomModal(it);
      };
    });
    region.querySelectorAll("[data-folder-id]").forEach((inp) => {
      inp.onchange = () => {
        const it = items.find((x) => x.id === inp.dataset.folderId);
        if (it) it.folder = inp.value.trim() || "_未分类";
      };
      if (!inp.disabled) attachEditorialCombobox(inp, allAuthors);
    });
    region.querySelectorAll("[data-miss]").forEach((el) => {
      el.onclick = () => {
        const it = items.find((x) => x.id === el.dataset.miss);
        if (!it) return;
        openModal(`
          <h3>${escHtml(it.display_name)} 缺少 ${it.missing_count} 个 Mod</h3>
          <div style="max-height:320px;overflow:auto">
            ${it.missing_mods.map((g) => `<div class="item-sub" style="padding:5px 0;border-bottom:1px solid var(--pe-rule)"><code>${escHtml(g)}</code></div>`).join("")}
          </div>
          <div style="text-align:right;margin-top:14px"><button class="btn-primary" id="m-close" type="button">关闭</button></div>
        `);
        document.getElementById("m-close").onclick = closeModal;
      };
    });
  }

  renderImportListRegion();
  attachEditorialCombobox(document.getElementById("batch-author"), allAuthors);

  container.querySelectorAll("[data-fk]").forEach((b) => {
    b.onclick = () => { filterKind = b.dataset.fk; filterStatus = "all"; importPage = 1; renderImportView(container); };
  });
  container.querySelectorAll("[data-fs]").forEach((b) => {
    b.onclick = () => { filterStatus = filterStatus === b.dataset.fs ? "all" : b.dataset.fs; importPage = 1; renderImportView(container); };
  });
  container.querySelectorAll(".import-origin-chips [data-fo]").forEach((b) => {
    b.onclick = () => {
      const target = b.dataset.fo;
      filterOrigin = (target !== "all" && filterOrigin === target) ? "all" : target;
      importPage = 1;
      renderImportView(container);
    };
  });
  container.querySelectorAll(".imp-origin-chk").forEach((chk) => {
    chk.onchange = () => {
      toggleOriginSelection(items, chk.dataset.origin, chk.checked);
      renderImportListRegion();
    };
  });

  const grpToggle = document.getElementById("imp-group-by-origin");
  if (grpToggle) grpToggle.onchange = () => { groupByOrigin = grpToggle.checked; renderImportListRegion(); };
  const onlySelToggle = document.getElementById("imp-only-selected");
  if (onlySelToggle) onlySelToggle.onchange = () => { onlySelected = onlySelToggle.checked; importPage = 1; renderImportListRegion(); };

  const visAllBtn = document.getElementById("imp-vis-all");
  if (visAllBtn) {
    visAllBtn.onclick = () => {
      getVisibleAll().forEach((it) => {
        if (it.status === "error") return;
        if (it.status === "import" || filterStatus === "conflict" || filterStatus === "dup") it.selected = true;
      });
      renderImportListRegion();
    };
  }
  const visNoneBtn = document.getElementById("imp-vis-none");
  if (visNoneBtn) {
    visNoneBtn.onclick = () => {
      getVisibleAll().forEach((it) => { it.selected = false; });
      renderImportListRegion();
    };
  }

  document.getElementById("imp-search").oninput = (e) => {
    filterQuery = e.target.value;
    importPage = 1;
    renderImportListRegion();
  };

  document.getElementById("btn-sel-all").onclick = () => {
    items.forEach((it) => { if (it.status === "import") it.selected = true; });
    renderImportListRegion();
  };
  document.getElementById("btn-sel-none").onclick = () => {
    items.forEach((it) => { it.selected = false; });
    renderImportListRegion();
  };
  document.getElementById("btn-apply-author").onclick = () => {
    const val = document.getElementById("batch-author").value.trim();
    if (!val) return;
    items.forEach((it) => { if (it.selected) it.folder = val; });
    renderImportListRegion();
    toast(`已将勾选项目的作者目录设为 ${val}`, "ok");
  };
  document.getElementById("btn-reset-import").onclick = async () => {
    await api(`/api/import/session/${currentSession.session_id}`, { method: "DELETE" });
    currentSession = null;
    renderImportView(container);
  };
  document.getElementById("btn-confirm-import").onclick = async () => {
    const decisions = items.map((it) => ({ id: it.id, selected: it.selected, folder: it.folder }));
    try {
      const { job_id } = await api("/api/import/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: currentSession.session_id, decisions }),
      });
      const res = await runJob(job_id);
      toast(`导入完成：成功 ${res.imported_count} 项${res.upgraded_count ? `（升级替换 ${res.upgraded_count} 项）` : ""}`, "ok");
      currentSession = null;
      renderImportView(container);
    } catch (e) {
      toast(`导入失败：${e.message}`, "err");
    }
  };
}
