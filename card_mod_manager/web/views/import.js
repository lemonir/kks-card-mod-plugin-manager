import { api, closeModal, escHtml, getViewSession, humanSize, isViewActive, openModal, runJob, state, toast } from "/web/app.js";
import { attachEditorialCombobox, closeEditorialCombobox, getBackupRoot, renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

let currentSession = null;
let cancelingSessionId = null;
let filterKind = "all";
let filterStatus = "all";
let filterOrigin = "all";
let filterQuery = "";
let groupByOrigin = true;
let onlySelected = false;
let collapsedOrigins = new Set();
let importPage = 1;
const IMPORT_PAGE_SIZE = 50;

function getKindBadge(kind) {
  const cls = kind === "plugin" ? "b-cyan" : "b-kind";
  const key = `kind.${kind}`;
  const label = t(key);
  return [label === key ? kind : label, cls];
}

function getRepoSrcLabel(src) {
  if (src === "preset") return t("import.src_preset");
  if (src === "user") return t("import.src_user");
  if (src === "embedded") return t("import.src_embedded");
  if (src === "catalog") return t("import.src_catalog");
  return "";
}

function getStatusBadge(st) {
  const clsMap = {
    import: "b-green",
    duplicate: "b-muted",
    dup_in_batch: "b-muted",
    version_conflict: "b-amber",
    shader_conflict: "b-red",
    error: "b-red",
  };
  const key = `import.st_${st}`;
  const label = t(key);
  return [label === key ? st : label, clsMap[st] || "b-muted"];
}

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
    if (isViewActive("import")) {
      renderImportView(document.getElementById("view-container"));
    } else {
      toast(t("import.preview_ready_bg", { count: currentSession?.summary?.total_items || 0 }), "ok");
    }
  } catch (e) {
    toast(t("import.preview_fail", { msg: e.message }), "err");
  }
}

async function handleBrowserFileUpload(fileList) {
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f, f.name);
  try {
    const res = await fetch("/api/import/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || t("import.upload_fail"));
    currentSession = await runJob(data.job_id);
    resetImportFilters();
    if (isViewActive("import")) {
      renderImportView(document.getElementById("view-container"));
    } else {
      toast(t("import.preview_ready_bg", { count: currentSession?.summary?.total_items || 0 }), "ok");
    }
  } catch (e) {
    toast(t("import.preview_fail", { msg: e.message }), "err");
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
    chk.checked = st.selectable > 0 && st.selected === st.selectable;
    chk.indeterminate = st.selected > 0 && st.selected < st.selectable;
    const chipCnt = container.querySelector(`.origin-chip-cnt[data-origin="${CSS.escape(key)}"]`);
    if (chipCnt) chipCnt.textContent = `(${st.selected}/${st.total})`;
    const grpCnt = container.querySelector(`.imp-group-cnt[data-origin="${CSS.escape(key)}"]`);
    if (grpCnt) grpCnt.textContent = t("import.group_count", { selected: st.selected, total: st.total });
  });
}

function updateStickyBar(container, visibleItems = null) {
  if (!currentSession) return;
  const selectedCount = currentSession.items.filter((i) => i.selected).length;
  const countEl = container.querySelector("#imp-sel-count");
  const onlySelLbl = container.querySelector("#imp-only-sel-count");
  const btn = container.querySelector("#btn-confirm-import");
  const selNoneBtn = container.querySelector("#btn-sel-none");
  const selAllBtn = container.querySelector("#btn-sel-all");
  const applyAuthorBtn = container.querySelector("#btn-apply-author");
  const visNoneBtn = container.querySelector("#imp-vis-none");
  const visAllBtn = container.querySelector("#imp-vis-all");
  if (countEl) countEl.textContent = t("import.selected_count", { count: selectedCount });
  if (onlySelLbl) onlySelLbl.textContent = t("import.only_selected", { count: selectedCount });
  if (btn) {
    btn.disabled = selectedCount === 0 || cancelingSessionId === currentSession.session_id;
    btn.innerHTML = `${icon("check", "ico-sm")} ${escHtml(t("import.confirm_import", { count: selectedCount }))}`;
  }
  if (selNoneBtn) selNoneBtn.disabled = selectedCount === 0;
  if (selAllBtn) selAllBtn.disabled = !currentSession.items.some((i) => i.status === "import" && !i.selected);
  if (applyAuthorBtn) applyAuthorBtn.disabled = selectedCount === 0;
  if (Array.isArray(visibleItems)) {
    if (visNoneBtn) visNoneBtn.disabled = !visibleItems.some((i) => i.selected);
    if (visAllBtn) {
      visAllBtn.disabled = !visibleItems.some(
        (i) => i.status !== "error" && !i.selected && (i.status === "import" || filterStatus === "conflict" || filterStatus === "dup")
      );
    }
  }
}

function openImportZoomModal(it) {
  const src = `/api/import/thumb/${currentSession.session_id}/${it.id}`;
  openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px">
      <h3 style="margin:0;font-size:16px;word-break:break-all">${escHtml(it.display_name || it.name)}</h3>
      <button class="btn-ghost" id="imp-zoom-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
    </div>
    <img class="card-zoom-img" src="${src}" alt="${escHtml(it.name)}" />
    <div class="item-sub" style="margin-bottom:4px">
      ${escHtml(t("import.zoom_meta", { origin: it.origin_label || it.origin, author: it.author || t("plugins.ver_unknown"), folder: it.folder }))}
    </div>
    <div class="item-sub" style="word-break:break-all">
      ${escHtml(t("import.zoom_file", { file: it.rel_path || it.name, size: humanSize(it.size) }))}${it.missing_count > 0 ? ` · ${escHtml(t("import.missing_mods_badge", { count: it.missing_count }))}` : ""}
    </div>
  `);
  document.getElementById("imp-zoom-close").onclick = closeModal;
}

function openGithubImportModal() {
  let inspected = null;
  let pickedUrl = "";
  let pickedName = "";

  openModal(`
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px">
      <h3 style="margin:0;display:inline-flex;align-items:center;gap:8px">${icon("github", "ico-sm")} ${escHtml(t("import.gh_title"))}</h3>
      <button class="btn-ghost btn-sm" id="gh-imp-close" type="button">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
    </div>
    <p class="item-sub" style="margin-bottom:10px">${escHtml(t("import.gh_desc"))}</p>
    <div style="display:flex;gap:8px;align-items:center">
      <input id="gh-imp-url" class="mono-num" style="flex:1" placeholder="https://github.com/IllusionMods/KK_Plugins" />
      <button class="btn-secondary" id="gh-imp-fetch" type="button">${icon("search", "ico-sm")} ${escHtml(t("import.gh_fetch"))}</button>
    </div>
    <div id="gh-imp-status" class="item-sub" style="margin-top:8px"></div>
    <div id="gh-imp-body" style="margin-top:10px"></div>
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px;padding-top:10px;border-top:1px solid var(--pe-rule)">
      <button class="btn-ghost" id="gh-imp-cancel" type="button">${escHtml(t("common.cancel"))}</button>
      <button class="btn-primary" id="gh-imp-download" type="button" disabled>${icon("cloud-download", "ico-sm")} ${escHtml(t("import.gh_download"))}</button>
    </div>
  `);

  const urlInp = document.getElementById("gh-imp-url");
  const fetchBtn = document.getElementById("gh-imp-fetch");
  const statusEl = document.getElementById("gh-imp-status");
  const bodyEl = document.getElementById("gh-imp-body");
  const dlBtn = document.getElementById("gh-imp-download");

  document.getElementById("gh-imp-close").onclick = closeModal;
  document.getElementById("gh-imp-cancel").onclick = closeModal;

  function isSupportedGithubAsset(a) {
    if (!a || !a.name) return false;
    if (a.supported === false) return false;
    return /\.(zip|7z|rar|dll)$/i.test(String(a.name));
  }

  function renderAssets() {
    if (!inspected) return;
    const assets = inspected.assets || [];
    const supportedAssets = assets.filter(isSupportedGithubAsset);
    const rl = inspected.rate_limit;
    const rlText = rl && rl.remaining != null ? t("import.gh_api_left", { rem: rl.remaining, lim: rl.limit }) : "";
    bodyEl.innerHTML = `
      <div class="editorial-panel" style="padding:10px 12px;margin-bottom:10px">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <b>${escHtml(inspected.release_name || inspected.latest_tag || inspected.repo_slug)}</b>
            <span class="badge b-cyan mono-num">${escHtml(inspected.latest_tag || inspected.latest_version || "latest")}</span>
            ${inspected.prerelease ? `<span class="badge b-amber">Pre-release</span>` : ""}
          </div>
          <button type="button" class="repo-link-btn" id="gh-imp-open-repo">${icon("external", "ico-sm")} ${escHtml(inspected.repo_slug)}</button>
        </div>
        <div class="item-sub" style="margin-top:4px">
          ${escHtml(t("import.gh_published", { date: (inspected.published_at || "").slice(0, 10) || t("common.unknown") }))}${escHtml(rlText)}
        </div>
      </div>
      ${assets.length ? `
        <div class="item-sub" style="font-weight:600;color:var(--pe-ink-soft)">${escHtml(t("import.gh_pick_assets", { total: assets.length, supported: supportedAssets.length }))}</div>
        <div class="modal-asset-list">
          ${assets.map((a, i) => {
            const ok = isSupportedGithubAsset(a);
            return `
            <label class="modal-asset-row ${pickedUrl === a.url ? "is-picked" : ""} ${ok ? "" : "is-disabled"}" data-asset-idx="${i}">
              <input type="radio" name="gh-asset" value="${i}" ${pickedUrl === a.url ? "checked" : ""} ${ok ? "" : "disabled"} />
              <div style="min-width:0;flex:1">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                  <span class="mono-num" style="word-break:break-all;font-weight:600">${escHtml(a.name)}</span>
                  ${ok && a.recommended ? `<span class="badge b-green">${escHtml(t("import.gh_rec_kks"))}</span>` : ""}
                  ${!ok ? `<span class="badge b-red">${escHtml(t("import.gh_unsupported_badge"))}</span>` : ""}
                </div>
              </div>
              <span class="item-sub mono-num" style="white-space:nowrap">${humanSize(a.size)}</span>
            </label>
          `;
          }).join("")}
        </div>
        ${supportedAssets.length === 0 ? `<div class="editorial-callout is-amber" style="margin-top:8px">${icon("warning", "ico-sm")} ${escHtml(t("import.gh_unsupported_note"))}</div>` : ""}
      ` : `<div class="editorial-callout">${escHtml(t("import.gh_no_assets"))}</div>`}
    `;

    const openBtn = document.getElementById("gh-imp-open-repo");
    if (openBtn) {
      openBtn.onclick = () => api("/api/shell/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "open_url", target: inspected.release_url || inspected.repo_url }),
      }).catch((err) => toast(err.message, "err"));
    }

    bodyEl.querySelectorAll("input[name='gh-asset']").forEach((rad) => {
      rad.onchange = () => {
        const a = assets[Number(rad.value)];
        if (a) {
          pickedUrl = a.url;
          pickedName = a.name;
          dlBtn.disabled = false;
          renderAssets();
        }
      };
    });
  }

  async function doFetch() {
    const raw = urlInp.value.trim();
    if (!raw) {
      statusEl.textContent = t("import.gh_enter_url");
      statusEl.style.color = "var(--st-amber)";
      return;
    }
    fetchBtn.disabled = true;
    dlBtn.disabled = true;
    statusEl.style.color = "var(--pe-ink-muted)";
    statusEl.textContent = t("import.gh_fetching");
    bodyEl.innerHTML = "";
    try {
      const data = await api("/api/import/github-inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: raw }),
      });
      inspected = data;
      const assets = data.assets || [];
      const supportedAssets = assets.filter(isSupportedGithubAsset);
      const rec = supportedAssets.find((a) => a.recommended) || supportedAssets[0] || null;
      pickedUrl = rec ? rec.url : "";
      pickedName = rec ? rec.name : "";
      dlBtn.disabled = !pickedUrl;
      statusEl.textContent = supportedAssets.length
        ? t("import.gh_fetched_ok", { slug: data.repo_slug })
        : (assets.length ? t("import.gh_fetched_unsupported", { slug: data.repo_slug }) : t("import.gh_fetched_empty"));
      renderAssets();
    } catch (e) {
      inspected = null;
      pickedUrl = "";
      pickedName = "";
      statusEl.style.color = "var(--st-red)";
      statusEl.textContent = t("import.gh_fetch_fail", { msg: e.message });
    } finally {
      fetchBtn.disabled = false;
    }
  }

  fetchBtn.onclick = doFetch;
  urlInp.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); doFetch(); } };
  dlBtn.onclick = async () => {
    if (!inspected || !pickedUrl) return;
    dlBtn.disabled = true;
    fetchBtn.disabled = true;
    try {
      const { job_id } = await api("/api/import/github-preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          repo_url: inspected.repo_url,
          asset_url: pickedUrl,
          asset_name: pickedName,
        }),
      });
      closeModal();
      currentSession = await runJob(job_id);
      resetImportFilters();
      if (isViewActive("import")) {
        renderImportView(document.getElementById("view-container"));
      } else {
        toast(t("import.gh_bg_ready", { count: currentSession?.summary?.total_items || 0 }), "ok");
      }
    } catch (e) {
      toast(t("import.gh_dl_fail", { msg: e.message }), "err");
      if (dlBtn.isConnected) dlBtn.disabled = false;
      if (fetchBtn.isConnected) fetchBtn.disabled = false;
    }
  };
}

function renderImportRow(it) {
  const [kLabel, kCls] = getKindBadge(it.kind);
  const [sLabel, sCls] = getStatusBadge(it.status);
  const isCard = ["chara_f", "chara_m", "coordinate", "scene"].includes(it.kind);
  const isPlugin = it.kind === "plugin";
  const thumbHtml = isCard
    ? `<img class="import-thumb is-zoomable" loading="lazy" data-zoom-id="${it.id}" src="/api/import/thumb/${currentSession.session_id}/${it.id}" title="${escHtml(t("import.click_zoom"))}" alt="${escHtml(it.display_name || it.name)}" />`
    : `<div class="import-thumb-placeholder" aria-hidden="true">${icon(isPlugin ? "puzzle" : "package", "ico-lg")}</div>`;
  const missBadge = it.missing_count > 0
    ? `<button type="button" class="badge b-amber" style="cursor:pointer" data-miss="${it.id}">${escHtml(t("import.missing_mods_badge", { count: it.missing_count }))}</button>`
    : "";
  const conflictNote = it.is_downgrade
    ? `<div class="item-sub" style="color:var(--st-amber)">${icon("warning", "ico-sm")} ${escHtml(t("import.downgrade_warn", { oldVer: it.existing_version || "?", newVer: it.version || "?" }))}</div>`
    : (it.status === "shader_conflict" && it.conflict)
      ? (() => {
          const cols = it.conflict.colliding_shaders || [];
          const sample = cols.slice(0, 5).join(", ") + (cols.length > 5 ? ` (+${cols.length - 5})` : "");
          const target = (it.conflict.existing_mods || [])[0] || (it.conflict.in_batch || [])[0] || {};
          const targetStr = target.path || target.name || t("common.unknown");
          const unityStr = `${it.conflict.incoming_unity || "?"} vs ${target.unity_version || "?"}`;
          return `<div class="item-sub" style="color:var(--st-red)">${icon("warning", "ico-sm")} ${escHtml(t("import.shader_conflict_note", { shaders: sample, target: targetStr, unity: unityStr }))}</div>`;
        })()
    : it.conflict
      ? `<div class="item-sub" style="color:var(--st-amber)">${escHtml(t("import.conflict_note", { oldVer: it.conflict.existing_version || "?", oldPath: it.conflict.existing_path, newVer: it.conflict.new_version || "?" }))}</div>`
      : (isPlugin && it.will_replace
        ? `<div class="item-sub" style="color:var(--st-slate)">${escHtml(t("import.replace_plugin_note", { oldVer: it.existing_version || t("common.unknown"), newVer: it.version || t("common.unknown") }))}</div>`
        : "");

  const oGroup = it.origin_group || "local_files";
  const oLabel = it.origin_label || it.origin || t("import.local_files");
  const oIcon = originIcon(it.origin_kind);
  const relDir = it.rel_path && it.rel_path !== it.name ? it.rel_path : "";
  const showRawName = it.display_name && it.display_name !== it.name && !relDir.endsWith(it.name);

  const metaParts = [];
  if (it.game) metaParts.push(it.game);
  if (isPlugin && it.version) metaParts.push(`v${it.version}`);
  if (isPlugin && it.bundle_files?.length) metaParts.push(t("import.bundle_files", { count: it.bundle_files.length }));
  if (isCard && it.missing_count === 0 && it.mod_count) metaParts.push(t("import.deps_ok", { count: it.mod_count }));
  metaParts.push(humanSize(it.size));

  const authorBadges = [
    it.author_source === "inferred_archive"
      ? `<span class="badge b-cyan" title="${escHtml(it.inferred_from || t("import.inferred_badge"))}">${icon("sparkles", "ico-sm")} ${escHtml(t("import.inferred_badge"))}</span>`
      : "",
    it.author_matched_existing
      ? `<span class="badge b-indigo" title="${escHtml(t("import.matched_existing_tip"))}">${icon("globe", "ico-sm")} ${escHtml(t("import.matched_existing_badge"))}</span>`
      : "",
  ].filter(Boolean).join(" ");

  const repoSrcLabel = getRepoSrcLabel(it.repo_source);
  const rightColumnHtml = isPlugin ? `
    <div class="import-plugin-fields">
      <div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;margin-bottom:3px">
          <span style="font-size:11px;color:var(--pe-ink-muted)">${escHtml(t("import.target_bep_path"))}</span>
        </div>
        <input class="author-input mono-num" data-plugin-rel-id="${it.id}" value="${escHtml(it.plugin_rel_path || it.folder || "")}" ${it.status === "error" ? "disabled" : ""} />
      </div>
      <div>
        <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin-bottom:3px">
          <span style="font-size:11px;color:var(--pe-ink-muted)">${escHtml(t("import.target_gh_repo"))}</span>
          ${repoSrcLabel ? `<span class="badge b-muted">${escHtml(repoSrcLabel)}</span>` : ""}
        </div>
        <div class="import-plugin-repo-row">
          <input class="author-input mono-num" data-plugin-repo-id="${it.id}" placeholder="${escHtml(t("import.repo_placeholder"))}" value="${escHtml(it.repo_url || "")}" ${it.status === "error" ? "disabled" : ""} />
          ${it.repo_url ? `<button type="button" class="repo-edit-btn" data-open-repo="${escHtml(it.repo_url)}" title="${escHtml(t("import.open_repo_tip"))}">${icon("external", "ico-sm")}</button>` : ""}
        </div>
      </div>
    </div>
  ` : `
    <div>
      <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin-bottom:3px">
        <span style="font-size:11px;color:var(--pe-ink-muted)">${escHtml(t("import.target_author_dir"))}</span>
        ${authorBadges}
      </div>
      <input class="author-input" data-folder-id="${it.id}" value="${escHtml(it.folder || "")}" ${it.status === "error" ? "disabled" : ""} />
    </div>
  `;

  return `
    <div class="import-row ${isPlugin ? "is-plugin" : ""} ${it.status === "version_conflict" || it.status === "shader_conflict" ? "is-conflict" : ""} ${it.status === "error" ? "is-error" : ""}">
      <input type="checkbox" class="imp-chk" data-id="${it.id}" ${it.selected ? "checked" : ""} ${it.status === "error" ? "disabled" : ""} aria-label="${escHtml(it.display_name || it.name)}" />
      ${thumbHtml}
      <div style="min-width:0">
        <div class="import-row-head">
          <div class="import-row-title-grp">
            <span class="import-row-name">${escHtml(it.display_name || it.name)}</span>
            <span class="badge ${kCls}">${escHtml(kLabel)}</span>
            <span class="badge ${sCls}">${escHtml(sLabel)}</span>
            ${missBadge}
          </div>
          <span class="import-row-meta">${escHtml(metaParts.join(" · "))}</span>
        </div>
        <div class="import-origin-line">
          <button type="button" class="import-origin-tag" data-fo="${escHtml(oGroup)}" title="${escHtml(t("import.filter_by_origin_tip"))}">${oIcon} ${escHtml(oLabel)}</button>
          ${relDir ? `<span class="import-rel-path">${escHtml(relDir)}</span>` : ""}
          ${showRawName ? `<span class="import-rel-path">(${escHtml(it.name)})</span>` : ""}
          ${it.guid ? `<span class="import-rel-path">GUID: ${escHtml(it.guid)}</span>` : ""}
        </div>
        <div class="item-sub">${escHtml(it.reason)}${!isPlugin && it.author && it.author !== it.folder ? escHtml(t("import.card_author", { author: it.author })) : ""}</div>
        ${conflictNote}
      </div>
      ${rightColumnHtml}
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
        label: it.origin_label || it.origin || t("import.local_files"),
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
    eyebrow: t("view.import.eyebrow"),
    title: t("view.import.title"),
    subtitle: t("view.import.sub"),
  });

  if (!currentSession) {
    container.innerHTML = `
      ${headerHtml}
      <div class="dropzone-editorial" id="import-dropzone">
        <div class="dz-watermark" data-parallax="0.12" aria-hidden="true">IN</div>
        <div class="dz-ring" data-parallax="0.20" aria-hidden="true"></div>
        <div class="dz-rule" data-parallax="0.26" aria-hidden="true"></div>
        <div class="dz-content">
          <div class="dz-kicker">${icon("import", "ico-sm")} ${escHtml(t("import.kicker"))}</div>
          <div class="drop-title">${escHtml(t("import.drop_title"))}</div>
          <div class="drop-desc">
            ${escHtml(t("import.drop_desc_1"))}<br/>
            ${escHtml(t("import.drop_desc_2"))}
          </div>
          <div class="drop-actions">
            <button class="btn-primary" id="btn-pick-files" type="button">${icon("archive", "ico-sm")} ${escHtml(t("import.pick_files"))}</button>
            <button class="btn-secondary" id="btn-pick-folder" type="button">${icon("folder", "ico-sm")} ${escHtml(t("import.pick_folder"))}</button>
            <button class="btn-secondary" id="btn-import-github" type="button">${icon("github", "ico-sm")} ${escHtml(t("import.from_github"))}</button>
            <button class="btn-ghost" id="btn-paste-path" type="button">${icon("file", "ico-sm")} ${escHtml(t("import.paste_path"))}</button>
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
          toast(t("common.file_dialog_busy"), "info");
          return;
        }
        if (res.paths?.length) handleImportDrop(res.paths);
      } catch (e) {
        toast(t("common.open_dialog_fail", { msg: e.message }), "err");
      } finally {
        btnEl.disabled = false;
      }
    }
    document.getElementById("btn-pick-files").onclick = (e) => pickDialogWithBtn(e.currentTarget, "archives");
    document.getElementById("btn-pick-folder").onclick = (e) => pickDialogWithBtn(e.currentTarget, "folder");
    document.getElementById("btn-import-github").onclick = () => openGithubImportModal();
    document.getElementById("btn-paste-path").onclick = () => {
      openModal(`
        <h3>${escHtml(t("import.paste_modal_title"))}</h3>
        <p class="item-sub" style="margin-bottom:10px">${escHtml(t("import.paste_modal_hint"))}</p>
        <textarea id="paste-paths-input" rows="4" style="width:100%" placeholder="D:\\Downloads\\..."></textarea>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
          <button class="btn-ghost" id="m-cancel" type="button">${escHtml(t("common.cancel"))}</button>
          <button class="btn-primary" id="m-ok" type="button">${escHtml(t("import.paste_modal_ok"))}</button>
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
        <span class="dd-group-label">${escHtml(t("import.origin_bar", { count: origins.length }))}</span>
        <button class="btn-ghost btn-sm" id="imp-vis-all" type="button">${escHtml(t("import.vis_all"))}</button>
        <button class="btn-ghost btn-sm" id="imp-vis-none" type="button">${escHtml(t("import.vis_none"))}</button>
        <label style="margin-left:auto;display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
          <input type="checkbox" id="imp-group-by-origin" ${groupByOrigin ? "checked" : ""} />
          <span>${escHtml(t("import.group_by_origin"))}</span>
        </label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer">
          <input type="checkbox" id="imp-only-selected" ${onlySelected ? "checked" : ""} />
          <span id="imp-only-sel-count">${escHtml(t("import.only_selected", { count: selectedCount }))}</span>
        </label>
      </div>
      <div class="import-origin-chips">
        <button class="pill ${filterOrigin === "all" ? "active" : ""}" data-fo="all" type="button">${escHtml(t("import.all_origins", { count: items.length }))}</button>
        ${origins.map((orig) => {
          const st = getOriginStats(items, orig.key);
          const isAct = filterOrigin === orig.key;
          return `
            <div class="origin-chip ${isAct ? "active" : ""}">
              <input type="checkbox" class="imp-origin-chk" data-origin="${escHtml(orig.key)}" title="${escHtml(t("import.toggle_origin_tip"))}" />
              <button type="button" class="origin-chip-btn" data-fo="${escHtml(orig.key)}" title="${escHtml(t("import.filter_by_origin_tip"))}">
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
        <button class="ed-tab ${filterKind === "all" && filterStatus === "all" ? "active" : ""}" data-fk="all" type="button">${escHtml(t("common.all"))} (${s.total_items})</button>
        ${s.chara_f ? `<button class="ed-tab ${filterKind === "chara_f" ? "active" : ""}" data-fk="chara_f" type="button">${escHtml(t("kind.chara_f"))} (${s.chara_f})</button>` : ""}
        ${s.chara_m ? `<button class="ed-tab ${filterKind === "chara_m" ? "active" : ""}" data-fk="chara_m" type="button">${escHtml(t("kind.chara_m"))} (${s.chara_m})</button>` : ""}
        ${s.coordinate ? `<button class="ed-tab ${filterKind === "coordinate" ? "active" : ""}" data-fk="coordinate" type="button">${escHtml(t("kind.coordinate"))} (${s.coordinate})</button>` : ""}
        ${s.scene ? `<button class="ed-tab ${filterKind === "scene" ? "active" : ""}" data-fk="scene" type="button">${escHtml(t("kind.scene"))} (${s.scene})</button>` : ""}
        ${s.zipmod ? `<button class="ed-tab ${filterKind === "zipmod" ? "active" : ""}" data-fk="zipmod" type="button">${escHtml(t("kind.zipmod"))} (${s.zipmod})</button>` : ""}
        ${s.plugin ? `<button class="ed-tab ${filterKind === "plugin" ? "active" : ""}" data-fk="plugin" type="button">${escHtml(t("kind.plugin"))} (${s.plugin})</button>` : ""}
        <span style="margin-left:auto"></span>
        ${(s.conflicts || s.shader_conflicts) ? `<button class="pill ${filterStatus === "conflict" ? "active" : ""}" data-fs="conflict" type="button">${icon("warning", "ico-sm")} ${escHtml(t("import.filter_conflict", { count: (s.conflicts || 0) + (s.shader_conflicts || 0) }))}</button>` : ""}
        <button class="pill ${filterStatus === "dup" ? "active" : ""}" data-fs="dup" type="button">${escHtml(t("import.filter_dup", { count: s.duplicates }))}</button>
      </div>

      <div class="toolbar">
        <button class="btn-secondary" id="btn-sel-all" type="button">${escHtml(t("import.sel_all_importable"))}</button>
        <button class="btn-ghost" id="btn-sel-none" type="button">${escHtml(t("import.sel_none"))}</button>
        <input id="imp-search" data-global-search placeholder="${escHtml(t("import.search_placeholder"))}" value="${escHtml(filterQuery)}" style="width:240px" />
        <div style="display:flex;gap:6px;align-items:center;margin-left:auto;flex-wrap:wrap">
          <input id="batch-author" placeholder="${escHtml(t("import.batch_author_placeholder"))}" style="width:165px" />
          <button class="btn-secondary" id="btn-apply-author" type="button">${escHtml(t("import.apply_to_selected"))}</button>
          <button class="btn-ghost" id="btn-reset-import" type="button">${escHtml(t("import.reselect"))}</button>
        </div>
      </div>
    </div>

    ${originPanelHtml}
    <div id="imp-list-region"></div>

    ${currentSession.skipped.length ? `
      <details class="editorial-panel" style="margin-top:14px">
        <summary style="cursor:pointer;font-weight:600">${escHtml(t("import.skipped_summary", { count: currentSession.skipped.length }))}</summary>
        <div style="margin-top:8px;max-height:220px;overflow:auto">
          ${currentSession.skipped.slice(0, 120).map((sk) => `<div class="item-sub">• ${escHtml(sk.name)} — ${escHtml(sk.reason)} (${escHtml(sk.origin)})</div>`).join("")}
        </div>
      </details>
    ` : ""}

    <div class="sticky-bar">
      <div>
        <b id="imp-sel-count" class="mono-num">${escHtml(t("import.selected_count", { count: selectedCount }))}</b>
        <span class="item-sub" style="margin-left:10px">${escHtml(t("import.safety_hint", { root: backupRoot }))}</span>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button class="btn-ghost" id="btn-cancel-import" type="button">${icon("close", "ico-sm")} ${escHtml(t("import.cancel_import"))}</button>
        <button class="btn-primary" id="btn-confirm-import" type="button" ${selectedCount === 0 ? "disabled" : ""}>${icon("check", "ico-sm")} ${escHtml(t("import.confirm_import", { count: selectedCount }))}</button>
      </div>
    </div>
  `;

  function getVisibleAll() {
    const ql = filterQuery.trim().toLowerCase();
    return items.filter((it) => {
      if (filterKind !== "all" && it.kind !== filterKind) return false;
      if (filterOrigin !== "all" && (it.origin_group || "local_files") !== filterOrigin) return false;
      if (onlySelected && !it.selected) return false;
      if (filterStatus === "conflict" && !["version_conflict", "shader_conflict"].includes(it.status)) return false;
      if (filterStatus === "dup" && !["duplicate", "dup_in_batch"].includes(it.status)) return false;
      if (ql) {
        const hay = `${it.name} ${it.display_name || ""} ${it.author || ""} ${it.folder || ""} ${it.plugin_rel_path || ""} ${it.repo_url || ""} ${it.repo_slug || ""} ${it.guid || ""} ${it.origin || ""} ${it.origin_label || ""} ${it.rel_path || ""} ${it.reason || ""}`.toLowerCase();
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
      listBodyHtml = `<div class="editorial-panel" style="text-align:center;color:var(--pe-ink-muted)">${escHtml(onlySelected ? t("import.no_selected_match") : t("import.no_match"))}</div>`;
    } else if (groupByOrigin) {
      const groups = new Map();
      for (const it of visible) {
        const og = it.origin_group || "local_files";
        if (!groups.has(og)) {
          groups.set(og, {
            key: og,
            label: it.origin_label || it.origin || t("import.local_files"),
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
          const [kl, kc] = getKindBadge(k);
          return `<span class="badge ${kc}">${escHtml(kl)} ${cnt}</span>`;
        }).join(" ");
        const hasPlugins = st.items.some((x) => x.kind === "plugin");
        const hasNonPlugins = st.items.some((x) => x.kind !== "plugin");
        return `
          <div class="import-group">
            <div class="import-group-header">
              <input type="checkbox" class="imp-group-chk" data-origin="${escHtml(grp.key)}" title="${escHtml(t("import.toggle_origin_tip"))}" />
              <button type="button" class="import-group-toggle" data-toggle-origin="${escHtml(grp.key)}" title="${escHtml(collapsed ? t("common.expand") : t("common.collapse"))}">${icon(collapsed ? "chevron-right" : "chevron-down", "ico-sm")}</button>
              <span class="import-group-title">${originIcon(grp.kind)} ${escHtml(grp.label)}</span>
              ${kindBadges}
              <span class="item-sub imp-group-cnt mono-num" data-origin="${escHtml(grp.key)}" style="margin-left:auto">${escHtml(t("import.group_count", { selected: st.selected, total: st.total }))}</span>
              ${hasPlugins ? `<button type="button" class="btn-ghost btn-sm imp-group-repo" data-origin="${escHtml(grp.key)}">${icon("github", "ico-sm")} ${escHtml(t("import.group_set_repo"))}</button>` : ""}
              ${hasNonPlugins ? `<button type="button" class="btn-ghost btn-sm imp-group-author" data-origin="${escHtml(grp.key)}">${escHtml(t("import.group_set_author"))}</button>` : ""}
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
        <button class="btn-ghost" id="imp-pg-prev" type="button" ${importPage <= 1 ? "disabled" : ""}>${escHtml(t("common.prev_page"))}</button>
        <span class="item-sub mono-num">${escHtml(t("common.page_of_count", { page: importPage, total: totalPages, count: visibleAll.length }))}</span>
        <button class="btn-ghost" id="imp-pg-next" type="button" ${importPage >= totalPages ? "disabled" : ""}>${escHtml(t("common.next_page"))}</button>
      </div>
    ` : "";

    region.innerHTML = `${listBodyHtml}${pagerHtml}`;
    syncOriginCheckboxes(container);
    updateStickyBar(container, visibleAll);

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
    region.querySelectorAll(".imp-group-repo").forEach((btn) => {
      btn.onclick = () => {
        const key = btn.dataset.origin;
        const origLabel = origins.find((o) => o.key === key)?.label || key;
        const sampleRepo = items.find((it) => (it.origin_group || "local_files") === key && it.kind === "plugin" && it.repo_url)?.repo_url || "";
        openModal(`
          <h3>${escHtml(t("import.group_repo_title"))}</h3>
          <p class="item-sub" style="margin-bottom:10px">${escHtml(t("import.group_repo_desc", { origin: origLabel }))}</p>
          <input id="grp-repo-inp" class="mono-num" placeholder="${escHtml(t("plugins.bind_url_ph"))}" value="${escHtml(sampleRepo)}" style="width:100%" />
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
            <button class="btn-ghost" id="m-cancel" type="button">${escHtml(t("common.cancel"))}</button>
            <button class="btn-primary" id="m-ok" type="button">${escHtml(t("import.group_repo_ok"))}</button>
          </div>
        `);
        document.getElementById("m-cancel").onclick = closeModal;
        document.getElementById("m-ok").onclick = () => {
          const val = document.getElementById("grp-repo-inp").value.trim();
          closeModal();
          let cnt = 0;
          items.forEach((it) => {
            if ((it.origin_group || "local_files") === key && it.kind === "plugin" && it.status !== "error") {
              it.repo_url = val;
              it.repo_source = val ? "user" : "none";
              cnt += 1;
            }
          });
          renderImportListRegion();
          toast(val ? t("import.group_repo_set_toast", { count: cnt }) : t("import.group_repo_clr_toast", { count: cnt }), "ok");
        };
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
          toast(t("import.group_author_toast", { val: preset }), "ok");
          return;
        }
        const origLabel = origins.find((o) => o.key === key)?.label || key;
        openModal(`
          <h3>${escHtml(t("import.group_author_title"))}</h3>
          <p class="item-sub" style="margin-bottom:10px">${escHtml(t("import.group_author_desc", { origin: origLabel }))}</p>
          <input id="grp-author-inp" placeholder="${escHtml(t("import.group_author_placeholder"))}" style="width:100%" />
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
            <button class="btn-ghost" id="m-cancel" type="button">${escHtml(t("common.cancel"))}</button>
            <button class="btn-primary" id="m-ok" type="button">${escHtml(t("import.group_author_ok"))}</button>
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
          toast(t("import.group_author_toast", { val }), "ok");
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
        updateStickyBar(container, getVisibleAll());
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
    region.querySelectorAll("[data-plugin-rel-id]").forEach((inp) => {
      inp.onchange = () => {
        const it = items.find((x) => x.id === inp.dataset.pluginRelId);
        if (it) {
          const v = inp.value.trim().replace(/\\/g, "/").replace(/^\/+/, "");
          it.plugin_rel_path = v || `plugins/${it.name}`;
          it.folder = it.plugin_rel_path;
        }
      };
    });
    region.querySelectorAll("[data-plugin-repo-id]").forEach((inp) => {
      inp.onchange = () => {
        const it = items.find((x) => x.id === inp.dataset.pluginRepoId);
        if (it) {
          it.repo_url = inp.value.trim();
          it.repo_source = it.repo_url ? "user" : "none";
        }
      };
    });
    region.querySelectorAll("[data-open-repo]").forEach((btn) => {
      btn.onclick = () => {
        const url = btn.dataset.openRepo;
        if (!url) return;
        api("/api/shell/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "open_url", target: url }),
        }).catch((err) => toast(err.message, "err"));
      };
    });
    region.querySelectorAll("[data-miss]").forEach((el) => {
      el.onclick = () => {
        const it = items.find((x) => x.id === el.dataset.miss);
        if (!it) return;
        openModal(`
          <h3>${escHtml(t("import.missing_modal_title", { name: it.display_name, count: it.missing_count }))}</h3>
          <div style="max-height:320px;overflow:auto">
            ${it.missing_mods.map((g) => `<div class="item-sub" style="padding:5px 0;border-bottom:1px solid var(--pe-rule)"><code>${escHtml(g)}</code></div>`).join("")}
          </div>
          <div style="text-align:right;margin-top:14px"><button class="btn-primary" id="m-close" type="button">${escHtml(t("common.close"))}</button></div>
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
    toast(t("import.batch_author_toast", { val }), "ok");
  };
  async function cancelImportSession() {
    const { epoch } = getViewSession();
    const sid = currentSession?.session_id;
    if (!sid || cancelingSessionId === sid) return;
    cancelingSessionId = sid;
    const resetBtn = document.getElementById("btn-reset-import");
    const cancelBtn = document.getElementById("btn-cancel-import");
    const confirmBtn = document.getElementById("btn-confirm-import");
    if (resetBtn) resetBtn.disabled = true;
    if (cancelBtn) cancelBtn.disabled = true;
    if (confirmBtn) confirmBtn.disabled = true;
    let deleted = false;
    try {
      await api(`/api/import/session/${sid}`, { method: "DELETE" });
      deleted = true;
    } catch (e) {
      if (e?.status === 404) {
        deleted = true;
      } else {
        toast(t("import.fail_toast", { msg: e.message }), "err");
      }
    } finally {
      if (cancelingSessionId === sid) cancelingSessionId = null;
    }
    if (!deleted) {
      if (isViewActive("import", epoch) && currentSession?.session_id === sid) {
        if (resetBtn) resetBtn.disabled = false;
        if (cancelBtn) cancelBtn.disabled = false;
        updateStickyBar(container, getVisibleAll());
      }
      return;
    }
    if (currentSession?.session_id === sid) {
      currentSession = null;
      resetImportFilters();
    }
    if (isViewActive("import", epoch)) renderImportView(container);
  }
  document.getElementById("btn-reset-import").onclick = cancelImportSession;
  document.getElementById("btn-cancel-import").onclick = cancelImportSession;
  document.getElementById("btn-confirm-import").onclick = async () => {
    const { epoch } = getViewSession();
    const sid = currentSession?.session_id;
    if (!sid || cancelingSessionId === sid) return;
    const decisions = items.map((it) => ({
      id: it.id,
      selected: it.selected,
      folder: it.folder,
      ...(it.kind === "plugin" ? { plugin_rel_path: it.plugin_rel_path || it.folder, repo_url: it.repo_url || "" } : {}),
    }));
    try {
      const { job_id } = await api("/api/import/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid, decisions }),
      });
      const res = await runJob(job_id);
      const parts = [t("import.done_imported", { count: res.imported_count })];
      if (res.upgraded_count) parts.push(t("import.done_upgraded", { count: res.upgraded_count }));
      if (res.bound_links?.length) parts.push(t("import.done_bound", { count: res.bound_links.length }));
      if (res.skipped_downgrades?.length) parts.push(t("import.done_downgrades", { count: res.skipped_downgrades.length }));
      if (res.failed_count) parts.push(t("import.done_failed", { count: res.failed_count }));
      toast(t("import.done_toast", { summary: parts.join(", ") }), res.failed_count ? "info" : "ok");
      if (currentSession?.session_id === sid) currentSession = null;
      if (isViewActive("import", epoch)) renderImportView(container);
    } catch (e) {
      toast(t("import.fail_toast", { msg: e.message }), "err");
    }
  };
}
