import { api, closeDrawer, escHtml, getViewSession, humanSize, isDrawerActive, isViewActive, navigateToMissing, openDrawer, openShell, syncIndex, toast } from "/web/app.js";
import { attachEditorialCombobox, closeEditorialCombobox, copyText, renderChapterHeader } from "/web/editorial.js";
import { t } from "/web/i18n/index.js";
import { icon } from "/web/icons.js";

const gState = {
  type: "chara_f",
  author: "",
  q: "",
  missing_only: false,
  sort: "mtime_desc",
  page: 1,
  page_size: 48,
};

let lastPageItems = [];
let lastAuthors = [];
let activeGalleryRefresh = null;
let galleryLoadSeq = 0;
let galleryDetailSeq = 0;

export async function renderGalleryView(container) {
  const { epoch } = getViewSession();
  const headerHtml = renderChapterHeader({
    num: "02",
    eyebrow: t("view.gallery.eyebrow"),
    title: t("view.gallery.title"),
    subtitle: t("view.gallery.sub"),
    actionsHtml: `<button class="btn-secondary" id="btn-sync-scenes" type="button">${icon("refresh", "ico-sm")} ${escHtml(t("gallery.sync_scenes"))}</button>`,
  });

  container.innerHTML = `
    ${headerHtml}

    <div class="sticky-toolbar">
      <div class="ed-tabs" style="margin-bottom:10px">
        <button class="ed-tab ${gState.type === "chara_f" ? "active" : ""}" data-gt="chara_f" type="button">${escHtml(t("kind.chara_f"))}</button>
        <button class="ed-tab ${gState.type === "chara_m" ? "active" : ""}" data-gt="chara_m" type="button">${escHtml(t("kind.chara_m"))}</button>
        <button class="ed-tab ${gState.type === "coordinate" ? "active" : ""}" data-gt="coordinate" type="button">${escHtml(t("kind.coordinate"))}</button>
        <button class="ed-tab ${gState.type === "scene" ? "active" : ""}" data-gt="scene" type="button">${escHtml(t("kind.scene"))}</button>
        <span class="item-sub mono-num" id="gal-total" style="margin-left:auto;padding-bottom:6px"></span>
      </div>

      <div class="toolbar">
        <input id="gal-search" data-global-search placeholder="${escHtml(t("gallery.search_placeholder"))}" value="${escHtml(gState.q)}" style="width:240px" />
        <select id="gal-author" style="min-width:170px"><option value="">${escHtml(t("gallery.all_authors"))}</option></select>
        <select id="gal-sort">
          <option value="mtime_desc" ${gState.sort === "mtime_desc" ? "selected" : ""}>${escHtml(t("gallery.sort_mtime"))}</option>
          <option value="name_asc" ${gState.sort === "name_asc" ? "selected" : ""}>${escHtml(t("gallery.sort_name"))}</option>
          <option value="missing_desc" ${gState.sort === "missing_desc" ? "selected" : ""}>${escHtml(t("gallery.sort_missing"))}</option>
        </select>
        <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer">
          <input type="checkbox" id="gal-miss-only" ${gState.missing_only ? "checked" : ""} /> ${escHtml(t("gallery.only_missing"))}
        </label>
      </div>
    </div>

    <div class="gallery-grid" id="gal-grid"></div>
    <div class="toolbar" id="gal-pager" style="margin-top:18px;justify-content:center"></div>
  `;

  container.querySelectorAll("[data-gt]").forEach((b) => {
    b.onclick = () => {
      gState.type = b.dataset.gt;
      gState.author = "";
      gState.page = 1;
      renderGalleryView(container);
    };
  });
  let searchTimer = null;

  document.getElementById("btn-sync-scenes").onclick = () => syncIndex(true);
  document.getElementById("gal-search").oninput = (e) => {
    gState.q = e.target.value;
    gState.page = 1;
    if (searchTimer) window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => {
      loadPage().catch((err) => toast(t("gallery.load_fail", { msg: err.message }), "err"));
    }, 180);
  };
  document.getElementById("gal-author").onchange = (e) => {
    gState.author = e.target.value;
    gState.page = 1;
    loadPage();
  };
  document.getElementById("gal-sort").onchange = (e) => {
    gState.sort = e.target.value;
    gState.page = 1;
    loadPage();
  };
  document.getElementById("gal-miss-only").onchange = (e) => {
    gState.missing_only = e.target.checked;
    gState.page = 1;
    loadPage();
  };

  async function loadPage() {
    const seq = ++galleryLoadSeq;
    const qs = new URLSearchParams({
      type: gState.type,
      author: gState.author,
      q: gState.q,
      missing_only: String(gState.missing_only),
      sort: gState.sort,
      page: String(gState.page),
      page_size: String(gState.page_size),
    });
    const data = await api(`/api/gallery?${qs.toString()}`);
    if (seq !== galleryLoadSeq || !isViewActive("gallery", epoch)) return;
    const totalEl = document.getElementById("gal-total");
    const sel = document.getElementById("gal-author");
    const grid = document.getElementById("gal-grid");
    if (!totalEl || !sel || !grid || !container.isConnected) return;
    lastPageItems = data.items || [];
    lastAuthors = data.authors || [];
    totalEl.textContent = t("gallery.total", { count: data.total });

    const curA = gState.author;
    sel.innerHTML = `<option value="">${escHtml(t("gallery.all_authors_count", { count: data.authors.length }))}</option>` +
      data.authors.map((a) => `<option value="${escHtml(a.name)}" ${a.name === curA ? "selected" : ""}>${escHtml(a.name)} (${a.count})</option>`).join("");

    if (!lastPageItems.length) {
      grid.innerHTML = `<div class="editorial-panel" style="grid-column:1/-1;text-align:center;color:var(--pe-ink-muted)">${escHtml(t("gallery.empty"))}</div>`;
    } else {
      grid.innerHTML = lastPageItems.map((it, idx) => {
        const effTitle = it.effective_name || it.display_name || it.name;
        const showModTag = it.card_type === "coordinate" && it.inferred_name;
        return `
        <button type="button" class="specimen-card" data-idx="${idx}" data-path="${encodeURIComponent(it.path)}">
          <div class="specimen-plate">
            <img loading="lazy" decoding="async" src="/api/thumb?path=${encodeURIComponent(it.path)}&w=320" alt="${escHtml(effTitle)}" />
            <div class="specimen-badges">
              <span class="badge b-indigo">${escHtml(it.game || "KKS")}</span>
              ${showModTag ? `<span class="badge b-green" title="${escHtml(t("gallery.inferred_tip", { name: it.name }))}">${escHtml(t("gallery.inferred_badge"))}</span>` : ""}
              ${it.missing_count > 0 ? `<span class="badge b-amber">${escHtml(t("gallery.missing_short", { count: it.missing_count }))}</span>` : ""}
            </div>
          </div>
          <div class="specimen-caption">
            <div class="specimen-name" title="${escHtml(it.name)}">${escHtml(effTitle)}</div>
            <div class="specimen-meta">
              <span class="specimen-author">${escHtml(it.folder_name || t("common.unclassified"))}</span>
              <span>${it.mod_count || 0} Mod</span>
            </div>
          </div>
        </button>`;
      }).join("");
      grid.onclick = (e) => {
        const card = e.target.closest(".specimen-card");
        if (!card || !grid.contains(card)) return;
        showDetail(decodeURIComponent(card.dataset.path), Number(card.dataset.idx));
      };
    }

    const totalPages = Math.max(1, Math.ceil(data.total / gState.page_size));
    const pager = document.getElementById("gal-pager");
    pager.innerHTML = `
      <button class="btn-ghost" id="pg-prev" type="button" ${gState.page <= 1 ? "disabled" : ""}>${escHtml(t("common.prev_page"))}</button>
      <span class="item-sub mono-num">${escHtml(t("common.page_of", { page: gState.page, total: totalPages }))}</span>
      <button class="btn-ghost" id="pg-next" type="button" ${gState.page >= totalPages ? "disabled" : ""}>${escHtml(t("common.next_page"))}</button>
    `;
    document.getElementById("pg-prev").onclick = () => { gState.page--; loadPage(); };
    document.getElementById("pg-next").onclick = () => { gState.page++; loadPage(); };
  }

  activeGalleryRefresh = loadPage;
  loadPage().catch((e) => toast(t("gallery.load_fail", { msg: e.message }), "err"));
}

async function showDetail(path, idx = -1) {
  const { epoch } = getViewSession();
  const dSeq = ++galleryDetailSeq;
  try {
    const d = await api(`/api/gallery/detail?path=${encodeURIComponent(path)}`);
    if (dSeq !== galleryDetailSeq || !isViewActive("gallery", epoch)) return;
    const missingDeps = d.deps.filter((x) => !x.installed);
    const kkSkippedCount = d.deps.filter((x) => x.status === "kk_skipped").length;
    const kkNote = kkSkippedCount ? t("gallery.deps_kk_note", { count: kkSkippedCount }) : "";
    const statusMap = {
      installed: ["b-green", t("gallery.st_installed")],
      kk_skipped: ["b-amber", t("gallery.st_kk_skipped")],
      disabled: ["b-muted", t("gallery.st_disabled")],
      missing: ["b-red", t("gallery.st_missing")],
    };

    const hasPrev = idx > 0;
    const hasNext = idx >= 0 && idx < lastPageItems.length - 1;
    const curStem = String(d.name || "").replace(/\.png$/i, "");
    const renameSuggestions = [];
    const seenSug = new Set();
    if (d.inferred_name) {
      seenSug.add(d.inferred_name.toLowerCase());
      renameSuggestions.push({ label: d.inferred_name, primary: true });
    }
    for (const c of d.inferred_candidates || []) {
      if (renameSuggestions.length >= 5) break;
      const lbl = String(c.label || "").trim();
      if (!lbl || seenSug.has(lbl.toLowerCase())) continue;
      seenSug.add(lbl.toLowerCase());
      renameSuggestions.push({ label: lbl, primary: false });
    }

    const drToken = openDrawer(`
      <div class="drawer-head">
        <div class="drawer-head-title">${escHtml(d.display_name || d.name)}</div>
        <div class="drawer-head-actions">
          ${idx >= 0 ? `<span class="item-sub mono-num" style="margin-right:4px">${idx + 1} / ${lastPageItems.length}</span>` : ""}
          <button class="btn-ghost btn-sm" id="dr-prev" type="button" title="${escHtml(t("gallery.prev_card_tip"))}" ${hasPrev ? "" : "disabled"}>${icon("arrow-left", "ico-sm")}</button>
          <button class="btn-ghost btn-sm" id="dr-next" type="button" title="${escHtml(t("gallery.next_card_tip"))}" ${hasNext ? "" : "disabled"}>${icon("arrow-right", "ico-sm")}</button>
          <button class="btn-ghost btn-sm" id="dr-close" type="button" title="${escHtml(t("gallery.close_tip"))}">${icon("close", "ico-sm")} ${escHtml(t("common.close"))}</button>
        </div>
      </div>

      <div class="drawer-body">
        <div class="drawer-interlock">
          <div class="drawer-plate">
            <img class="drawer-plate-img" decoding="async" src="/api/thumb?path=${encodeURIComponent(d.path)}" alt="${escHtml(d.display_name || d.name)}" />
            <div style="display:flex;flex-direction:column;gap:6px">
              <button class="btn-primary full-w" id="dr-reveal" type="button">${icon("folder", "ico-sm")} ${escHtml(t("gallery.reveal_file"))}</button>
              <button class="btn-ghost full-w" id="dr-copy-path" type="button">${icon("copy", "ico-sm")} ${escHtml(t("gallery.copy_path"))}</button>
            </div>
          </div>

          <div class="drawer-meta">
            <div class="editorial-panel">
              <div class="meta-kv-grid">
                <span class="meta-k">${escHtml(t("gallery.meta_filename"))}</span><span class="meta-v">${escHtml(d.name)}</span>
                <span class="meta-k">${escHtml(t("gallery.meta_folder"))}</span><span class="meta-v">${escHtml(d.folder_name || t("common.unclassified"))}</span>
                <span class="meta-k">${escHtml(t("gallery.meta_author"))}</span><span class="meta-v">${escHtml(d.author || t("common.none"))}</span>
                <span class="meta-k">${escHtml(t("gallery.meta_ver_size"))}</span><span class="meta-v mono-num">${escHtml(d.game)} · ${humanSize(d.size)}</span>
                <span class="meta-k">${escHtml(t("gallery.meta_path"))}</span><span class="meta-v mono-num" style="font-size:11.5px;color:var(--pe-ink-muted)">${escHtml(d.path)}</span>
              </div>
              <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--pe-rule)">
                <div class="item-sub" style="margin-bottom:5px;font-weight:600;color:var(--pe-ink)">${escHtml(t("gallery.edit_author"))}</div>
                <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                  <input id="dr-author-inp" value="${escHtml(d.author || "")}" placeholder="${escHtml(t("gallery.author_placeholder"))}" style="flex:1;min-width:150px" />
                  <button class="btn-primary btn-sm" id="dr-author-save" type="button">${icon("check", "ico-sm")} ${escHtml(t("gallery.save_author"))}</button>
                </div>
                <label style="display:inline-flex;align-items:center;gap:5px;font-size:11.5px;margin-top:6px;cursor:pointer;color:var(--pe-ink-soft)">
                  <input type="checkbox" id="dr-author-move" checked />
                  <span>${escHtml(t("gallery.move_to_author"))}</span>
                </label>
                ${d.card_type === "scene"
                  ? `<div class="item-sub" style="margin-top:4px">${escHtml(t("gallery.scene_no_block"))}</div>`
                  : `<label style="display:inline-flex;align-items:center;gap:5px;font-size:11.5px;margin-top:4px;cursor:pointer;color:var(--pe-ink-soft)">
                      <input type="checkbox" id="dr-author-write" />
                      <span>${escHtml(t("gallery.write_to_card"))}</span>
                    </label>`
                }
              </div>
              <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--pe-rule)">
                <div class="item-sub" style="margin-bottom:5px;font-weight:600;color:var(--pe-ink)">${escHtml(t("gallery.rename_file"))}</div>
                <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                  <input id="dr-rename-inp" value="${escHtml(curStem)}" placeholder="${escHtml(t("gallery.rename_placeholder"))}" style="flex:1;min-width:150px" />
                  <span class="mono-num item-sub" style="flex-shrink:0">.png</span>
                  <button class="btn-secondary btn-sm" id="dr-rename-save" type="button">${icon("edit", "ico-sm")} ${escHtml(t("gallery.rename_save"))}</button>
                </div>
                ${renameSuggestions.length ? `
                  <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;margin-top:6px">
                    <span class="item-sub" style="font-size:11px">${escHtml(t("gallery.rename_suggestions"))}</span>
                    ${renameSuggestions.map((sg) => `<button type="button" class="btn-ghost btn-sm dr-ren-chip" data-label="${escHtml(sg.label)}" style="padding:2px 8px;font-size:11.5px;${sg.primary ? "border-color:var(--pe-indigo);color:var(--pe-indigo)" : ""}">${escHtml(sg.label)}</button>`).join("")}
                  </div>` : ""}
              </div>
            </div>

            <div>
              <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;gap:8px;flex-wrap:wrap">
                <h4 style="margin:0;font-family:var(--font-serif);font-size:15px">${escHtml(t("gallery.deps_title", { total: d.deps.length, missing: missingDeps.length, kkNote }))}</h4>
              </div>
              <div style="display:flex;flex-direction:column;gap:6px">
                ${d.deps.map((dep) => {
                  const st = dep.status || (dep.installed ? "installed" : "missing");
                  const [cls, txt] = statusMap[st] || ["b-red", t("gallery.st_missing")];
                  const canDiagnose = st === "missing" || st === "kk_skipped";
                  return `
                  <div class="dep-row">
                    <div class="dep-guid">
                      <code>${escHtml(dep.guid)}</code>
                    </div>
                    <div style="display:flex;align-items:center;gap:5px;flex-shrink:0">
                      <button type="button" class="copy-mini-btn dr-copy-guid" data-guid="${escHtml(dep.guid)}" title="${escHtml(t("gallery.copy_guid_tip"))}">${icon("copy", "ico-sm")}</button>
                      <span class="badge ${cls}" title="${escHtml((dep.mod_paths || []).join("\n"))}">${escHtml(txt)}</span>
                      ${canDiagnose ? `<button type="button" class="btn-ghost btn-sm dr-go-missing" data-guid="${escHtml(dep.guid)}" title="${escHtml(t("gallery.diagnose_tip"))}">${escHtml(t("gallery.diagnose_btn"))}</button>` : ""}
                    </div>
                  </div>`;
                }).join("") || `<div class="item-sub">${escHtml(t("gallery.no_deps"))}</div>`}
              </div>
            </div>
          </div>
        </div>
      </div>
    `, {
      wide: true,
      onKeydown: (e) => {
        if (e.key === "ArrowLeft" && hasPrev) {
          e.preventDefault();
          showDetail(lastPageItems[idx - 1].path, idx - 1);
        } else if (e.key === "ArrowRight" && hasNext) {
          e.preventDefault();
          showDetail(lastPageItems[idx + 1].path, idx + 1);
        }
      },
    });

    document.getElementById("dr-close").onclick = () => { closeEditorialCombobox(); closeDrawer(); };
    if (hasPrev) document.getElementById("dr-prev").onclick = () => { closeEditorialCombobox(); showDetail(lastPageItems[idx - 1].path, idx - 1); };
    if (hasNext) document.getElementById("dr-next").onclick = () => { closeEditorialCombobox(); showDetail(lastPageItems[idx + 1].path, idx + 1); };
    const drAuthorEl = document.getElementById("dr-author-inp");
    if (drAuthorEl) attachEditorialCombobox(drAuthorEl, lastAuthors.map((a) => a.name));
    document.getElementById("dr-copy-path").onclick = () => copyText(d.path, t("gallery.file_path_label"), toast);
    document.getElementById("dr-reveal").onclick = () => openShell("reveal", d.path);
    document.querySelectorAll(".dr-copy-guid").forEach((b) => {
      b.onclick = () => copyText(b.dataset.guid, "GUID", toast);
    });
    document.querySelectorAll(".dr-go-missing").forEach((b) => {
      b.onclick = () => {
        closeDrawer();
        navigateToMissing(b.dataset.guid);
      };
    });
    document.querySelectorAll(".dr-ren-chip").forEach((chip) => {
      chip.onclick = () => {
        const inp = document.getElementById("dr-rename-inp");
        if (inp) { inp.value = chip.dataset.label; inp.focus(); }
      };
    });
    const saveRenameBtn = document.getElementById("dr-rename-save");
    if (saveRenameBtn) {
      saveRenameBtn.onclick = async () => {
        const rawStem = (document.getElementById("dr-rename-inp")?.value || "").trim();
        if (!rawStem) { toast(t("gallery.rename_empty"), "err"); return; }
        saveRenameBtn.disabled = true;
        try {
          const res = await api("/api/cards/rename", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: d.path, new_name: `${rawStem}.png` }),
          });
          if (idx >= 0 && lastPageItems[idx]) {
            lastPageItems[idx].path = res.new_path;
            lastPageItems[idx].name = res.new_name;
          }
          toast(t("gallery.rename_ok", { name: res.new_name }), "ok");
          if (isViewActive("gallery", epoch)) {
            if (typeof activeGalleryRefresh === "function") activeGalleryRefresh().catch(() => {});
            if (isDrawerActive(drToken)) showDetail(res.new_path, idx);
          }
        } catch (err) {
          toast(t("gallery.rename_fail", { msg: err.message }), "err");
          saveRenameBtn.disabled = false;
        }
      };
    }
    const saveAuthBtn = document.getElementById("dr-author-save");
    if (saveAuthBtn) {
      saveAuthBtn.onclick = async () => {
        const val = (document.getElementById("dr-author-inp")?.value || "").trim();
        const moveFiles = Boolean(document.getElementById("dr-author-move")?.checked);
        const writeCard = Boolean(document.getElementById("dr-author-write")?.checked);
        if (!val) { toast(t("gallery.enter_author"), "err"); return; }
        saveAuthBtn.disabled = true;
        try {
          const res = await api("/api/cards/set-author", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ paths: [d.path], author: val, move_to_folder: moveFiles, write_to_card: writeCard }),
          });
          if (!res.updated?.length) {
            toast(res.failed?.[0]?.error || t("gallery.save_author_fail"), "err");
            saveAuthBtn.disabled = false;
            return;
          }
          const upd = res.updated[0];
          if (idx >= 0 && lastPageItems[idx]) {
            lastPageItems[idx].path = upd.path;
            lastPageItems[idx].author = upd.author;
            lastPageItems[idx].folder_name = upd.folder;
          }
          const writeTag = upd.written_to_card ? t("gallery.written_tag") : "";
          toast(t("gallery.author_saved", { author: upd.author, folder: upd.folder, writeTag }), "ok");
          if (isViewActive("gallery", epoch)) {
            if (typeof activeGalleryRefresh === "function") activeGalleryRefresh().catch(() => {});
            if (isDrawerActive(drToken)) showDetail(upd.path, idx);
          }
        } catch (err) {
          toast(t("common.save_failed", { msg: err.message }), "err");
          saveAuthBtn.disabled = false;
        }
      };
    }
  } catch (e) {
    toast(t("gallery.detail_fail", { msg: e.message }), "err");
  }
}
