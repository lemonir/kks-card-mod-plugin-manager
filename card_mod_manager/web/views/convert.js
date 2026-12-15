import { api, closeModal, escHtml, humanSize, openModal, runJob, state, toast } from "/web/app.js";
import { getBackupRoot, renderChapterHeader } from "/web/editorial.js";
import { icon } from "/web/icons.js";

let tab = "kk_compat";
let convPaths = [];
let kkPlan = null;
let kkFilter = "all";
const kkSelected = new Set();

export function renderConvertView(container) {
  const headerHtml = renderChapterHeader({
    num: "05",
    eyebrow: "COMPATIBILITY LAB",
    title: "KK ↔ KKS 兼容与转换",
    subtitle: "纯 KK zipmod 一键补齐 KKS 兼容标签（先备份），以及角色卡头结构转换。",
  });

  container.innerHTML = `
    ${headerHtml}
    <div class="ed-tabs">
      <button class="ed-tab ${tab === "kk_compat" ? "active" : ""}" data-tab="kk_compat" type="button">${icon("wrench", "ico-sm")} 纯 KK Mod 兼容修复</button>
      <button class="ed-tab ${tab === "card_convert" ? "active" : ""}" data-tab="card_convert" type="button">${icon("convert", "ico-sm")} 角色卡 KK ↔ KKS 转换</button>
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
      <b>为什么需要兼容修复：</b>KKS 版 Sideloader 只要检测到 <code>manifest.xml</code> 中仅标了 <code>&lt;game&gt;Koikatsu&lt;/game&gt;</code>，就会在启动时直接跳过该包（即使它在卡里被引用）。本工具会先全量备份原文件到 <code>${escHtml(backupRoot)}</code>，再安全补齐 <code>&lt;game&gt;Koikatsu Sunshine&lt;/game&gt;</code>（不改动任何模型/贴图资产），修复后重启游戏即可生效。
    </div>
    <div class="sticky-toolbar">
      <div class="toolbar">
        <button class="btn-primary" id="kk-scan" type="button">${icon("search", "ico-sm")} 扫描全库纯 KK 包</button>
        <select id="kk-filter">
          <option value="all" ${kkFilter === "all" ? "selected" : ""}>全部候选</option>
          <option value="referenced" ${kkFilter === "referenced" ? "selected" : ""}>仅看被卡片引用</option>
          <option value="safe" ${kkFilter === "safe" ? "selected" : ""}>仅看安全推荐</option>
          <option value="risky" ${kkFilter === "risky" ? "selected" : ""}>仅看谨慎 / 冲突项</option>
        </select>
        <button class="btn-ghost" id="kk-sel-safe" type="button" ${kkPlan ? "" : "disabled"}>仅选安全项</button>
        <button class="btn-ghost" id="kk-sel-all" type="button" ${kkPlan ? "" : "disabled"}>全选当前</button>
        <button class="btn-ghost" id="kk-sel-none" type="button" ${kkPlan ? "" : "disabled"}>清空</button>
        <button class="btn-primary" id="kk-apply" type="button" style="margin-left:auto" disabled>${icon("wrench", "ico-sm")} 修复选中项 (0)</button>
      </div>
      <div class="item-sub mono-num" id="kk-summary" style="margin-top:8px">点击「扫描全库纯 KK 包」检查哪些 zipmod / zip 因仅限 Koikatsu 被 KKS Sideloader 跳过。</div>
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
    btn.innerHTML = `${icon("wrench", "ico-sm")} 修复选中项 (${kkSelected.size})`;
  }

  function renderPlanTable() {
    const resEl = document.getElementById("kk-result");
    if (!kkPlan) return;
    const s = kkPlan.summary;
    document.getElementById("kk-summary").textContent =
      `共发现 ${s.total} 个纯 KK 包（安全 ${s.safe} · 谨慎 ${s.caution} · GUID 冲突 ${s.conflict}），其中 ${s.referenced_mods} 个被本地卡片引用`;

    document.getElementById("kk-sel-safe").disabled = !kkPlan.items.length;
    document.getElementById("kk-sel-all").disabled = !kkPlan.items.length;
    document.getElementById("kk-sel-none").disabled = !kkPlan.items.length;

    const items = getFilteredItems();
    if (!items.length) {
      resEl.innerHTML = `<div class="editorial-panel" style="text-align:center;color:var(--st-green)">${icon("check-circle", "ico-sm")} 当前筛选下没有纯 KK 跳过包</div>`;
      updateApplyBtn();
      return;
    }

    const riskBadge = {
      safe: ["b-green", "安全推荐"],
      caution: ["b-amber", "谨慎"],
      conflict: ["b-red", "GUID 冲突"],
    };

    resEl.innerHTML = `
      <table class="data-table">
        <thead><tr><th style="width:34px"></th><th>包名 / 路径</th><th>GUID</th><th>引用卡数</th><th>风险评估</th><th>当前游戏标签</th></tr></thead>
        <tbody>
          ${items.map((it) => {
            const [rcls, rtxt] = riskBadge[it.risk] || ["b-muted", it.risk];
            const checked = kkSelected.has(it.path) ? "checked" : "";
            const samples = (it.sample_cards || []).join("、");
            return `
            <tr>
              <td><input type="checkbox" class="kk-chk" data-path="${encodeURIComponent(it.path)}" ${checked} /></td>
              <td>
                <div><b>${escHtml(it.name)}</b> <span class="item-sub mono-num">${humanSize(it.size)}</span></div>
                <div class="item-sub mono-num">${escHtml(it.rel_path)}</div>
              </td>
              <td><code>${escHtml(it.guid || "-")}</code></td>
              <td class="mono-num">${it.card_count > 0 ? `<span class="badge b-indigo" title="${escHtml(samples)}">${it.card_count} 张卡</span>` : `<span class="item-sub">0</span>`}</td>
              <td>
                <span class="badge ${rcls}">${rtxt}</span>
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
    try {
      const { job_id } = await api("/api/kk-compat/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ include_disabled: false, refresh: true }),
      });
      kkPlan = await runJob(job_id);
      kkSelected.clear();
      for (const it of kkPlan.items || []) {
        if (it.default_selected) kkSelected.add(it.path);
      }
      renderPlanTable();
    } catch (e) {
      toast(`扫描失败：${e.message}`, "err");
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
      ? `<div class="editorial-callout is-amber" style="margin-bottom:10px">${icon("warning", "ico-sm")} 当前勾选包含 <b>${riskyCount}</b> 个「谨慎/冲突」项（如 KK BetterPenetration、H 动画或地图），请确认你需要启用它们。</div>`
      : "";
    openModal(`
      <h3>确认补齐 KKS 兼容标签</h3>
      ${warnNote}
      <div class="item-sub" style="margin-bottom:14px">
        将为 <b>${paths.length}</b> 个纯 KK 包补齐 <code>&lt;game&gt;Koikatsu Sunshine&lt;/game&gt;</code>。修改前会自动全量备份原文件到 <code>${escHtml(getBackupRoot(state))}</code> 并做写入校验。
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px">
        <button class="btn-ghost" id="kk-m-cancel" type="button">取消</button>
        <button class="btn-primary" id="kk-m-go" type="button">确认备份并修复</button>
      </div>
    `);
    document.getElementById("kk-m-cancel").onclick = closeModal;
    document.getElementById("kk-m-go").onclick = async () => {
      closeModal();
      try {
        const { job_id } = await api("/api/kk-compat/apply", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ paths }),
        });
        const res = await runJob(job_id);
        toast(`修复完成：成功 ${res.patched_count}，跳过 ${res.skipped_count}，失败 ${res.failed_count}`, res.failed_count ? "err" : "ok");
        document.getElementById("kk-result").innerHTML = `
          <div class="editorial-panel">
            <h3 style="margin-top:0;font-family:var(--font-serif)">${icon("check-circle", "ico-sm")} 修复完成：成功 ${res.patched_count}，跳过 ${res.skipped_count}，失败 ${res.failed_count}</h3>
            <div class="item-sub" style="margin-bottom:8px">${escHtml(res.restart_hint)}</div>
            ${res.backup_session ? `
              <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
                <span class="item-sub">备份目录：<code>${escHtml(res.backup_session)}</code></span>
                <button class="btn-secondary" id="kk-open-bk" type="button">${icon("folder", "ico-sm")} 打开备份目录</button>
              </div>` : ""}
            ${(res.failed || []).length ? `
              <div class="editorial-callout is-amber" style="margin-top:8px">
                <b>失败项：</b><br/>
                ${res.failed.map((f) => `${escHtml(f.name)}：${escHtml(f.error)}`).join("<br/>")}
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
        kkPlan = null;
        kkSelected.clear();
        updateApplyBtn();
      } catch (e) {
        toast(`修复失败：${e.message}`, "err");
      }
    };
  };

  if (kkPlan) renderPlanTable();
  else doScan();
}

function renderCardConvertTab(body) {
  body.innerHTML = `
    <div class="editorial-callout is-amber">
      <b>实验性功能提示：</b>KK 与 KKS 卡片内部结构存在差异（KKS 多 About 块与 interest 字段），本工具仅切换卡片头标识与 <code>Parameter.version</code>（0.0.5 ↔ 0.0.6），绝不覆盖原卡，转换结果输出到独立目录并需在游戏内实测验证。
    </div>
    <div class="editorial-panel" style="margin-bottom:14px">
      <div class="toolbar" style="margin-bottom:8px">
        <button class="btn-secondary" id="cv-pick" type="button">${icon("file", "ico-sm")} 选择角色卡…</button>
        <select id="cv-target">
          <option value="KKS">转换为 KKS（Koikatsu Sunshine）</option>
          <option value="KK">转换为 KK（Koikatu）</option>
        </select>
        <button class="btn-primary" id="cv-apply" type="button" ${convPaths.length ? "" : "disabled"}>${icon("convert", "ico-sm")} 开始转换 (${convPaths.length} 张)</button>
      </div>
      <div class="item-sub" id="cv-list">尚未选择角色卡</div>
    </div>
    <div id="cv-result"></div>
  `;

  async function refreshPreview() {
    if (!convPaths.length) return;
    const target = document.getElementById("cv-target").value;
    const res = await api("/api/convert/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths: convPaths, target }),
    });
    document.getElementById("cv-apply").disabled = false;
    document.getElementById("cv-apply").innerHTML = `${icon("convert", "ico-sm")} 开始转换 (${convPaths.length} 张)`;
    document.getElementById("cv-list").textContent = `已选 ${convPaths.length} 张卡片`;
    document.getElementById("cv-result").innerHTML = `
      <table class="data-table">
        <thead><tr><th>文件名</th><th>当前版本</th><th>状态</th><th>说明</th></tr></thead>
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
      if (res.busy) { toast("系统文件选择框已打开", "info"); return; }
      if (res.paths?.length) { convPaths = res.paths; refreshPreview().catch((err) => toast(err.message, "err")); }
    } catch (err) {
      toast(`打开选择框失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  };
  document.getElementById("cv-target").onchange = () => refreshPreview().catch(() => {});

  document.getElementById("cv-apply").onclick = async () => {
    const target = document.getElementById("cv-target").value;
    try {
      const res = await api("/api/convert/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paths: convPaths, target }),
      });
      toast(`转换完成：成功 ${res.converted}，失败 ${res.failed}`, "ok");
      document.getElementById("cv-result").innerHTML = `
        <div class="item-sub" style="margin-bottom:8px">输出目录：<code>${escHtml(res.output_dir)}</code></div>
        <table class="data-table">
          <thead><tr><th>文件名</th><th>方向</th><th>校验结果</th><th>输出路径</th></tr></thead>
          <tbody>
            ${res.results.map((r) => `<tr><td>${escHtml(r.name)}</td><td>${escHtml(r.from || "-")} → ${escHtml(r.target || target)}</td><td><span class="badge ${r.verdict === "pass" ? "b-green" : "b-amber"}">${escHtml(r.verdict)}</span></td><td class="item-sub mono-num">${escHtml(r.output || r.error || "")}</td></tr>`).join("")}
          </tbody>
        </table>
      `;
    } catch (e) {
      toast(`转换失败：${e.message}`, "err");
    }
  };
}
