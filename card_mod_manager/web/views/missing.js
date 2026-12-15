import { api, closeModal, escHtml, openModal, runJob, state, toast, updateStatsUI } from "/web/app.js";
import { copyText, renderChapterHeader } from "/web/editorial.js";
import { icon } from "/web/icons.js";

const mState = {
  includeChara: true,
  includeCoord: true,
  includeScene: false,
  onlyVerified: false,
  q: "",
};

let lastDownloadReport = null;

export function renderMissingView(container) {
  let redirectedFromGallery = false;
  if (typeof state.pendingMissingQuery === "string") {
    mState.q = state.pendingMissingQuery;
    state.pendingMissingQuery = null;
    redirectedFromGallery = true;
  }

  const headerHtml = renderChapterHeader({
    num: "04",
    eyebrow: "DEPENDENCY AUDIT",
    title: "缺失 Mod 诊断",
    subtitle: "离线秒扫全库依赖状态，支持纯 KK 兼容修复、自定义来源与按需联网补齐。",
  });

  container.innerHTML = `
    ${headerHtml}

    <div class="sticky-toolbar">
      <div class="toolbar">
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-chara" ${mState.includeChara ? "checked" : ""} /> 角色卡</label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-coord" ${mState.includeCoord ? "checked" : ""} /> 服装卡</label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-scene" ${mState.includeScene ? "checked" : ""} /> 场景卡</label>
        <label style="display:flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="ms-ver" ${mState.onlyVerified ? "checked" : ""} /> 仅看已核实来源</label>
        <input id="ms-q" data-global-search placeholder="筛选 GUID 或卡名… (按 / 聚焦)" value="${escHtml(mState.q)}" style="width:220px" />
        <button class="btn-primary" id="ms-scan" type="button">${icon("search", "ico-sm")} 扫描缺失</button>
        <button class="btn-secondary" id="ms-online" type="button" style="margin-left:auto">${icon("globe", "ico-sm")} 联网刷新源站</button>
        <button class="btn-secondary" id="ms-export-ids" type="button" disabled>${icon("file", "ico-sm")} 导出 ModID</button>
        <button class="btn-secondary" id="ms-dl-all" type="button" disabled>${icon("download", "ico-sm")} 尝试下载直链项</button>
      </div>
      <div class="item-sub mono-num" id="ms-summary" style="margin-top:8px">离线扫描秒级完成，不会擅自联网；点击「联网刷新源站」可拉取 BetterRepack / KK Archive 索引。</div>
    </div>

    <div id="ms-dl-report"></div>
    <div id="ms-table-wrap"></div>
  `;

  let lastRows = [];

  function renderDownloadReport() {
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
          <b>直链下载结果：成功入库 ${okList.length} 项，失败 ${failList.length} 项</b>
          <button class="btn-ghost btn-sm" id="ms-dl-rep-close" type="button">${icon("close", "ico-sm")} 收起</button>
        </div>
        ${okList.length ? `
          <div style="margin-bottom:6px">
            ${okList.map((d) => `<div class="item-sub" style="color:var(--st-green)">✓ <code>${escHtml(d.guid)}</code> → <code>${escHtml(d.folder)}</code>${d.matched_via === "migration" ? ` （经 manifest migrationInfo 兼容：<code>${escHtml(d.actual_guid || "")}</code>）` : ""}</div>`).join("")}
          </div>
        ` : ""}
        ${failList.length ? `
          <div style="display:flex;flex-direction:column;gap:5px;max-height:200px;overflow:auto">
            ${failList.map((f) => `
              <div class="item-sub" style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-top:1px solid var(--pe-rule)">
                <span><code>${escHtml(f.guid)}</code> — <span style="color:var(--st-red)">${escHtml(f.error)}</span></span>
                ${f.url ? `<button type="button" class="link-chip ms-rep-open" data-url="${encodeURIComponent(f.url)}">${icon("external", "ico-sm")} 浏览器下载</button>` : ""}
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
    if (!types.length) { toast("至少勾选一种卡片类型", "err"); return; }

    const scanBtn = document.getElementById("ms-scan");
    if (refresh && scanBtn) {
      scanBtn.disabled = true;
      scanBtn.textContent = "同步并扫描中…";
    }
    try {
      const qs = new URLSearchParams({
        types: types.join(","),
        only_verified: String(mState.onlyVerified),
        q: mState.q,
        refresh: String(refresh),
      });
      const data = await api(`/api/missing/scan?${qs.toString()}`);
      const summaryEl = document.getElementById("ms-summary");
      const wrap = document.getElementById("ms-table-wrap");
      if (!summaryEl || !wrap || !container.isConnected) return;
      if (data.stats) updateStatsUI(data.stats);
      lastRows = data.rows || [];
      const s = data.summary;
      const kkHint = s.kk_skipped_total ? `（其中 ${s.kk_skipped_total} 个本地已有但因仅限 KK 被跳过）` : "";
      summaryEl.textContent =
        `已检查 ${s.cards_total} 张卡：共引用 ${s.referenced} 个 ModID，本地可用 ${s.present}，不可用 ${s.missing_total}${kkHint}；源站缓存 BR=${data.cache_info.betterrepack} / KA=${data.cache_info.kkarchive}`;

      const expBtn = document.getElementById("ms-export-ids");
      if (expBtn) expBtn.disabled = lastRows.length === 0;

      const directGuids = lastRows.filter((r) => r.can_auto_download).map((r) => r.guid);
      const dlBtn = document.getElementById("ms-dl-all");
      dlBtn.disabled = directGuids.length === 0;
      dlBtn.innerHTML = `${icon("download", "ico-sm")} 尝试下载直链项 (${directGuids.length})`;

      const kkSkippedRows = lastRows.filter((r) => r.status === "kk_skipped" && (r.local_paths || []).length);
      const kkPaths = [...new Set(kkSkippedRows.flatMap((r) => r.local_paths || []))];

      if (!lastRows.length) {
        wrap.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--st-green)">${icon("check-circle", "ico-sm")} 当前筛选下无缺失 Mod</div>`;
        return;
      }

      const kkBanner = kkPaths.length ? `
        <div class="editorial-callout is-amber" style="display:flex;align-items:center;justify-content:space-between;gap:12px">
          <span>${icon("warning", "ico-sm")} 检测到 <b>${kkSkippedRows.length}</b> 个依赖 Mod（共 <b>${kkPaths.length}</b> 个本地压缩包）已在你的 <code>mods/</code> 目录中，但因 <code>manifest.xml</code> 仅标了 <code>Koikatsu</code> 而被 KKS Sideloader 跳过。</span>
          <button class="btn-primary" id="ms-fix-kk-all" type="button" style="white-space:nowrap">${icon("wrench", "ico-sm")} 一键修复这 ${kkPaths.length} 个纯 KK 包</button>
        </div>
      ` : "";

      wrap.innerHTML = `
        ${kkBanner}
        <table class="data-table">
          <thead><tr><th>缺失 GUID</th><th>引用卡数</th><th>状态 / 来源</th><th>可用链接 & 操作</th></tr></thead>
          <tbody>
            ${lastRows.slice(0, 400).map((r) => {
              let statusHtml = `<span class="badge ${r.has_verified ? "b-green" : "b-muted"}">${r.has_verified ? "已核实" : "搜索"}</span>`;
              let extraAction = "";
              if (r.status === "kk_skipped") {
                statusHtml = `<span class="badge b-amber" title="${escHtml((r.local_paths || []).join("\n"))}">仅限 KK（会被跳过）</span>`;
                extraAction = `<button class="btn-primary btn-sm" type="button" data-fix-kk="${encodeURIComponent(JSON.stringify(r.local_paths || []))}">${icon("wrench", "ico-sm")} 补齐 KKS 标签</button>`;
              } else if (r.status === "disabled") {
                statusHtml = `<span class="badge b-muted" title="${escHtml((r.local_paths || []).join("\n"))}">已禁用(.zipmod_)</span>`;
              }
              return `
              <tr>
                <td>
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                    <code>${escHtml(r.guid)}</code>
                    <button type="button" class="copy-mini-btn ms-copy-guid" data-guid="${escHtml(r.guid)}" title="复制 GUID">${icon("copy", "ico-sm")}</button>
                  </div>
                  <div class="item-sub">${escHtml((r.samples || []).slice(0, 2).join("、"))}</div>
                </td>
                <td class="mono-num"><b>${r.cards}</b></td>
                <td>${statusHtml}</td>
                <td>
                  ${extraAction}
                  ${r.links.map((l) => `<button type="button" class="link-chip" data-url="${encodeURIComponent(l.url)}" title="${escHtml(l.label)}">${icon("external", "ico-sm")} ${escHtml(l.badge)}</button>`).join("")}
                  <button type="button" class="btn-ghost btn-sm" data-add-guid="${encodeURIComponent(r.guid)}">+ 添加来源</button>
                </td>
              </tr>`;
            }).join("")}
          </tbody>
        </table>
      `;

      async function fixKkPaths(paths) {
        if (!paths.length) return;
        try {
          const { job_id } = await api("/api/kk-compat/apply", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ paths }),
          });
          const res = await runJob(job_id);
          toast(`修复完成：成功 ${res.patched_count}，失败 ${res.failed_count}（重启游戏后生效）`, res.failed_count ? "err" : "ok");
          doScan(true);
        } catch (e) {
          toast(`修复失败：${e.message}`, "err");
        }
      }

      const fixAllBtn = document.getElementById("ms-fix-kk-all");
      if (fixAllBtn) fixAllBtn.onclick = () => fixKkPaths(kkPaths);
      wrap.querySelectorAll("[data-fix-kk]").forEach((b) => {
        b.onclick = () => fixKkPaths(JSON.parse(decodeURIComponent(b.dataset.fixKk)));
      });

      wrap.querySelectorAll(".ms-copy-guid").forEach((b) => {
        b.onclick = () => copyText(b.dataset.guid, "GUID", toast);
      });

      wrap.querySelectorAll("[data-url]").forEach((b) => {
        b.onclick = () => api("/api/shell/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "open_url", target: decodeURIComponent(b.dataset.url) }),
        });
      });

      wrap.querySelectorAll("[data-add-guid]").forEach((b) => {
        b.onclick = () => {
          const g = decodeURIComponent(b.dataset.addGuid);
          openModal(`
            <h3>添加自定义 Mod 来源</h3>
            <div class="item-sub" style="margin-bottom:10px">GUID：<code>${escHtml(g)}</code>（将保存到 manual_links.json）</div>
            <div style="display:flex;flex-direction:column;gap:8px">
              <input id="ml-label" placeholder="来源说明（如：作者 Patreon 免费帖）" />
              <input id="ml-url" placeholder="https://..." />
            </div>
            <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:14px">
              <button class="btn-ghost" id="ml-cancel" type="button">取消</button>
              <button class="btn-primary" id="ml-save" type="button">保存</button>
            </div>
          `);
          document.getElementById("ml-cancel").onclick = closeModal;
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
              closeModal();
              toast("已保存到 manual_links.json", "ok");
              doScan(false);
            } catch (e) {
              toast(`保存失败：${e.message}`, "err");
            }
          };
        };
      });
    } finally {
      if (scanBtn) {
        scanBtn.disabled = false;
        scanBtn.innerHTML = `${icon("search", "ico-sm")} 扫描缺失`;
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
      toast(`源站刷新完成：BetterRepack ${res.betterrepack}，KK Archive ${res.kkarchive}`, "ok");
      doScan(false);
    } catch (e) {
      toast(`联网刷新失败：${e.message}`, "err");
    }
  };
  document.getElementById("ms-export-ids").onclick = () => {
    if (!lastRows.length) return;
    const statusLabel = { missing: "缺失", kk_skipped: "仅限KK", disabled: "已禁用" };
    openModal(`
      <h3>导出缺失 ModID（共 ${lastRows.length} 项）</h3>
      <p class="item-sub" style="margin-bottom:12px">将导出当前筛选条件下的全部缺失 / 不可用 Mod GUID。</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button class="btn-primary" id="exp-txt" type="button">${icon("download", "ico-sm")} 下载 .txt（每行一个 GUID）</button>
        <button class="btn-secondary" id="exp-csv" type="button">${icon("download", "ico-sm")} 下载 .csv（含引用卡数与样例）</button>
        <button class="btn-ghost" id="exp-copy" type="button">${icon("copy", "ico-sm")} 一键复制全部 GUID</button>
      </div>
      <div style="text-align:right">
        <button class="btn-ghost" id="exp-close" type="button">关闭</button>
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
      toast(`已导出 ${lastRows.length} 个 ModID (.txt)`, "ok");
    };
    document.getElementById("exp-csv").onclick = () => {
      const escCsv = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
      const lines = ["GUID,引用卡数,状态,样例卡名"];
      for (const r of lastRows) {
        lines.push([escCsv(r.guid), r.cards, escCsv(statusLabel[r.status] || r.status), escCsv((r.samples || []).join(" / "))].join(","));
      }
      triggerDownload("missing_modids.csv", "\ufeff" + lines.join("\n"), "text/csv;charset=utf-8");
      toast(`已导出 ${lastRows.length} 条记录 (.csv)`, "ok");
    };
    document.getElementById("exp-copy").onclick = () => copyText(lastRows.map((r) => r.guid).join("\n"), `全部 ${lastRows.length} 个 ModID`, toast);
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
      toast(`下载完成：成功 ${okN}，失败 ${failList.length}`, failList.length && !okN ? "err" : "ok");
      renderDownloadReport();
      if (document.getElementById("ms-chara")) {
        await doScan(true);
      }
    } catch (e) {
      toast(`下载失败：${e.message}`, "err");
    }
  };

  const hasIndex = (state.stats?.mods_total || 0) > 0 || (state.stats?.chara_f || 0) > 0;
  doScan(!redirectedFromGallery && !hasIndex).catch((e) => toast(e.message, "err"));
}
