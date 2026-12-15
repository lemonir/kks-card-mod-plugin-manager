import { api, closeDrawer, escHtml, humanSize, navigateToMissing, openDrawer, syncIndex, toast } from "/web/app.js";
import { attachEditorialCombobox, closeEditorialCombobox, copyText, renderChapterHeader } from "/web/editorial.js";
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

export async function renderGalleryView(container) {
  const headerHtml = renderChapterHeader({
    num: "02",
    eyebrow: "ARCHIVE GALLERY",
    title: "卡片画廊",
    subtitle: "无遮挡画册装帧浏览角色卡、服装卡与场景卡，点击打开双栏依赖诊断。",
    actionsHtml: `<button class="btn-secondary" id="btn-sync-scenes" type="button">${icon("refresh", "ico-sm")} 同步场景卡索引</button>`,
  });

  container.innerHTML = `
    ${headerHtml}

    <div class="sticky-toolbar">
      <div class="ed-tabs" style="margin-bottom:10px">
        <button class="ed-tab ${gState.type === "chara_f" ? "active" : ""}" data-gt="chara_f" type="button">女角色卡</button>
        <button class="ed-tab ${gState.type === "chara_m" ? "active" : ""}" data-gt="chara_m" type="button">男角色卡</button>
        <button class="ed-tab ${gState.type === "coordinate" ? "active" : ""}" data-gt="coordinate" type="button">服装卡</button>
        <button class="ed-tab ${gState.type === "scene" ? "active" : ""}" data-gt="scene" type="button">场景卡</button>
        <span class="item-sub mono-num" id="gal-total" style="margin-left:auto;padding-bottom:6px"></span>
      </div>

      <div class="toolbar">
        <input id="gal-search" data-global-search placeholder="搜索卡名 / 文件名 / 作者… (按 / 聚焦)" value="${escHtml(gState.q)}" style="width:240px" />
        <select id="gal-author" style="min-width:170px"><option value="">全部作者目录</option></select>
        <select id="gal-sort">
          <option value="mtime_desc" ${gState.sort === "mtime_desc" ? "selected" : ""}>最新修改</option>
          <option value="name_asc" ${gState.sort === "name_asc" ? "selected" : ""}>名称排序</option>
          <option value="missing_desc" ${gState.sort === "missing_desc" ? "selected" : ""}>缺 Mod 最多</option>
        </select>
        <label style="display:flex;align-items:center;gap:6px;font-size:12.5px;cursor:pointer">
          <input type="checkbox" id="gal-miss-only" ${gState.missing_only ? "checked" : ""} /> 仅看缺 Mod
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
  let loadSeq = 0;

  document.getElementById("btn-sync-scenes").onclick = () => syncIndex(true);
  document.getElementById("gal-search").oninput = (e) => {
    gState.q = e.target.value;
    gState.page = 1;
    if (searchTimer) window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => {
      loadPage().catch((err) => toast(`加载画廊失败：${err.message}`, "err"));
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
    const seq = ++loadSeq;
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
    if (seq !== loadSeq) return;
    const totalEl = document.getElementById("gal-total");
    const sel = document.getElementById("gal-author");
    const grid = document.getElementById("gal-grid");
    if (!totalEl || !sel || !grid || !container.isConnected) return;
    lastPageItems = data.items || [];
    lastAuthors = data.authors || [];
    totalEl.textContent = `共 ${data.total} 项`;

    const curA = gState.author;
    sel.innerHTML = `<option value="">全部作者目录 (${data.authors.length})</option>` +
      data.authors.map((a) => `<option value="${escHtml(a.name)}" ${a.name === curA ? "selected" : ""}>${escHtml(a.name)} (${a.count})</option>`).join("");

    if (!lastPageItems.length) {
      grid.innerHTML = `<div class="editorial-panel" style="grid-column:1/-1;text-align:center;color:var(--pe-ink-muted)">暂无匹配卡片（如刚启动或未扫描场景卡，可点击左侧「本地索引 → 刷新」）</div>`;
    } else {
      grid.innerHTML = lastPageItems.map((it, idx) => `
        <button type="button" class="specimen-card" data-idx="${idx}" data-path="${encodeURIComponent(it.path)}">
          <div class="specimen-plate">
            <img loading="lazy" src="/api/thumb?path=${encodeURIComponent(it.path)}" alt="${escHtml(it.display_name || it.name)}" />
            <div class="specimen-badges">
              <span class="badge b-indigo">${escHtml(it.game || "KKS")}</span>
              ${it.missing_count > 0 ? `<span class="badge b-amber">缺 ${it.missing_count}</span>` : ""}
            </div>
          </div>
          <div class="specimen-caption">
            <div class="specimen-name">${escHtml(it.display_name || it.name)}</div>
            <div class="specimen-meta">
              <span class="specimen-author">${escHtml(it.folder_name || "_未分类")}</span>
              <span>${it.mod_count || 0} Mod</span>
            </div>
          </div>
        </button>
      `).join("");
      grid.querySelectorAll(".specimen-card").forEach((el) => {
        el.onclick = () => showDetail(decodeURIComponent(el.dataset.path), Number(el.dataset.idx));
      });
    }

    const totalPages = Math.max(1, Math.ceil(data.total / gState.page_size));
    const pager = document.getElementById("gal-pager");
    pager.innerHTML = `
      <button class="btn-ghost" id="pg-prev" type="button" ${gState.page <= 1 ? "disabled" : ""}>上一页</button>
      <span class="item-sub mono-num">第 ${gState.page} / ${totalPages} 页</span>
      <button class="btn-ghost" id="pg-next" type="button" ${gState.page >= totalPages ? "disabled" : ""}>下一页</button>
    `;
    document.getElementById("pg-prev").onclick = () => { gState.page--; loadPage(); };
    document.getElementById("pg-next").onclick = () => { gState.page++; loadPage(); };
  }

  activeGalleryRefresh = loadPage;
  loadPage().catch((e) => toast(`加载画廊失败：${e.message}`, "err"));
}

async function showDetail(path, idx = -1) {
  try {
    const d = await api(`/api/gallery/detail?path=${encodeURIComponent(path)}`);
    const missingDeps = d.deps.filter((x) => !x.installed);
    const kkSkippedCount = d.deps.filter((x) => x.status === "kk_skipped").length;
    const kkNote = kkSkippedCount ? `（含仅限 KK 未加载 ${kkSkippedCount}）` : "";
    const statusMap = {
      installed: ["b-green", "已安装"],
      kk_skipped: ["b-amber", "仅限 KK（未加载）"],
      disabled: ["b-muted", "已禁用"],
      missing: ["b-red", "缺失"],
    };

    const hasPrev = idx > 0;
    const hasNext = idx >= 0 && idx < lastPageItems.length - 1;

    openDrawer(`
      <div class="drawer-head">
        <div class="drawer-head-title">${escHtml(d.display_name || d.name)}</div>
        <div class="drawer-head-actions">
          ${idx >= 0 ? `<span class="item-sub mono-num" style="margin-right:4px">${idx + 1} / ${lastPageItems.length}</span>` : ""}
          <button class="btn-ghost btn-sm" id="dr-prev" type="button" title="上一张 (←)" ${hasPrev ? "" : "disabled"}>${icon("arrow-left", "ico-sm")}</button>
          <button class="btn-ghost btn-sm" id="dr-next" type="button" title="下一张 (→)" ${hasNext ? "" : "disabled"}>${icon("arrow-right", "ico-sm")}</button>
          <button class="btn-ghost btn-sm" id="dr-close" type="button" title="关闭 (Esc)">${icon("close", "ico-sm")} 关闭</button>
        </div>
      </div>

      <div class="drawer-body">
        <div class="drawer-interlock">
          <div class="drawer-plate">
            <img class="drawer-plate-img" src="/api/thumb?path=${encodeURIComponent(d.path)}" alt="${escHtml(d.display_name || d.name)}" />
            <div style="display:flex;flex-direction:column;gap:6px">
              <button class="btn-primary full-w" id="dr-reveal" type="button">${icon("folder", "ico-sm")} 在资源管理器定位</button>
              <button class="btn-ghost full-w" id="dr-copy-path" type="button">${icon("copy", "ico-sm")} 复制文件路径</button>
            </div>
          </div>

          <div class="drawer-meta">
            <div class="editorial-panel">
              <div class="meta-kv-grid">
                <span class="meta-k">文件名</span><span class="meta-v">${escHtml(d.name)}</span>
                <span class="meta-k">作者目录</span><span class="meta-v">${escHtml(d.folder_name || "_未分类")}</span>
                <span class="meta-k">卡内标注</span><span class="meta-v">${escHtml(d.author || "无")}</span>
                <span class="meta-k">版本 / 大小</span><span class="meta-v mono-num">${escHtml(d.game)} · ${humanSize(d.size)}</span>
                <span class="meta-k">路径</span><span class="meta-v mono-num" style="font-size:11.5px;color:var(--pe-ink-muted)">${escHtml(d.path)}</span>
              </div>
              <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--pe-rule)">
                <div class="item-sub" style="margin-bottom:5px;font-weight:600;color:var(--pe-ink)">补充 / 修改作者名</div>
                <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                  <input id="dr-author-inp" value="${escHtml(d.author || "")}" placeholder="输入作者名…" style="flex:1;min-width:150px" />
                  <button class="btn-primary btn-sm" id="dr-author-save" type="button">${icon("check", "ico-sm")} 保存作者</button>
                </div>
                <label style="display:inline-flex;align-items:center;gap:5px;font-size:11.5px;margin-top:6px;cursor:pointer;color:var(--pe-ink-soft)">
                  <input type="checkbox" id="dr-author-move" checked />
                  <span>同时安全移入该作者目录（先备份）</span>
                </label>
                ${d.card_type === "scene"
                  ? `<div class="item-sub" style="margin-top:4px">场景卡无通用卡内作者块，将仅更新本地索引与目录</div>`
                  : `<label style="display:inline-flex;align-items:center;gap:5px;font-size:11.5px;margin-top:4px;cursor:pointer;color:var(--pe-ink-soft)">
                      <input type="checkbox" id="dr-author-write" />
                      <span>同时写入卡片内（KKEx / AuthorData，先备份校验）</span>
                    </label>`
                }
              </div>
            </div>

            <div>
              <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;gap:8px;flex-wrap:wrap">
                <h4 style="margin:0;font-family:var(--font-serif);font-size:15px">依赖 Mod（共 ${d.deps.length}，不可用 ${missingDeps.length}${kkNote}）</h4>
              </div>
              <div style="display:flex;flex-direction:column;gap:6px">
                ${d.deps.map((dep) => {
                  const st = dep.status || (dep.installed ? "installed" : "missing");
                  const [cls, txt] = statusMap[st] || ["b-red", "缺失"];
                  const canDiagnose = st === "missing" || st === "kk_skipped";
                  return `
                  <div class="dep-row">
                    <div class="dep-guid">
                      <code>${escHtml(dep.guid)}</code>
                    </div>
                    <div style="display:flex;align-items:center;gap:5px;flex-shrink:0">
                      <button type="button" class="copy-mini-btn dr-copy-guid" data-guid="${escHtml(dep.guid)}" title="复制 GUID">${icon("copy", "ico-sm")}</button>
                      <span class="badge ${cls}" title="${escHtml((dep.mod_paths || []).join("\n"))}">${txt}</span>
                      ${canDiagnose ? `<button type="button" class="btn-ghost btn-sm dr-go-missing" data-guid="${escHtml(dep.guid)}" title="前往缺失诊断检索此 GUID">诊断 →</button>` : ""}
                    </div>
                  </div>`;
                }).join("") || `<div class="item-sub">该卡片未引用外部 zipmod</div>`}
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
    document.getElementById("dr-copy-path").onclick = () => copyText(d.path, "文件路径", toast);
    document.getElementById("dr-reveal").onclick = () => api("/api/shell/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "reveal", target: d.path }),
    });
    document.querySelectorAll(".dr-copy-guid").forEach((b) => {
      b.onclick = () => copyText(b.dataset.guid, "GUID", toast);
    });
    document.querySelectorAll(".dr-go-missing").forEach((b) => {
      b.onclick = () => {
        closeDrawer();
        navigateToMissing(b.dataset.guid);
      };
    });
    const saveAuthBtn = document.getElementById("dr-author-save");
    if (saveAuthBtn) {
      saveAuthBtn.onclick = async () => {
        const val = (document.getElementById("dr-author-inp")?.value || "").trim();
        const moveFiles = Boolean(document.getElementById("dr-author-move")?.checked);
        const writeCard = Boolean(document.getElementById("dr-author-write")?.checked);
        if (!val) { toast("请输入作者名", "err"); return; }
        saveAuthBtn.disabled = true;
        try {
          const res = await api("/api/cards/set-author", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ paths: [d.path], author: val, move_to_folder: moveFiles, write_to_card: writeCard }),
          });
          if (!res.updated?.length) {
            toast(res.failed?.[0]?.error || "保存作者失败", "err");
            saveAuthBtn.disabled = false;
            return;
          }
          const upd = res.updated[0];
          if (idx >= 0 && lastPageItems[idx]) {
            lastPageItems[idx].path = upd.path;
            lastPageItems[idx].author = upd.author;
            lastPageItems[idx].folder_name = upd.folder;
          }
          const writeTag = upd.written_to_card ? " · 已写入卡内" : "";
          toast(`已保存作者「${upd.author}」（目录：${upd.folder}${writeTag}）`, "ok");
          if (typeof activeGalleryRefresh === "function") activeGalleryRefresh().catch(() => {});
          showDetail(upd.path, idx);
        } catch (err) {
          toast(`保存失败：${err.message}`, "err");
          saveAuthBtn.disabled = false;
        }
      };
    }
  } catch (e) {
    toast(`读取详情失败：${e.message}`, "err");
  }
}
