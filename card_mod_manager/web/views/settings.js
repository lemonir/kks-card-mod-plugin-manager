import { api, closeModal, escHtml, openModal, state, toast } from "/web/app.js";
import { icon } from "/web/icons.js";

const PATH_FIELDS = [
  ["chara_female_dir", "女角色卡库 (female)"],
  ["chara_male_dir", "男角色卡库 (male)"],
  ["coordinate_dir", "服装卡库 (coordinate)"],
  ["scene_dir", "Studio 场景卡库"],
  ["mods_root", "全局 mods 根（查重范围）"],
  ["mods_import_target", "zipmod 归档目标库"],
  ["backup_root", "安全备份与隔离根目录"],
];

export async function openSettingsModal() {
  const cfg = state.config || (await api("/api/settings"));
  state.config = cfg;

  openModal(`
    <h3>路径与偏好设置</h3>

    <div class="settings-section" style="border-top:none;padding-top:0;margin-top:0">
      <div class="settings-sec-title">01 / PATH DIRECTORIES · 档案库与备份路径</div>
      <div style="display:flex;flex-direction:column;gap:9px">
        ${PATH_FIELDS.map(([k, label]) => `
          <div>
            <div class="item-sub" style="margin-bottom:3px">${label}</div>
            <div style="display:flex;gap:6px">
              <input id="set_${k}" class="mono-num" style="flex:1;font-size:12px" value="${escHtml(cfg.paths[k] || "")}" />
              <button class="btn-ghost" data-pick-key="${k}" type="button">${icon("folder", "ico-sm")} 浏览</button>
            </div>
          </div>
        `).join("")}
      </div>
    </div>

    <div class="settings-section">
      <div class="settings-sec-title">02 / AUTHOR NORMALIZATION · 作者名别名映射</div>
      <div class="item-sub" style="margin-bottom:4px">JSON 格式（原名 → 统一目录名）</div>
      <textarea id="set_aliases" class="mono-num" rows="4" style="width:100%;font-size:12px">${escHtml(JSON.stringify(cfg.authors.aliases || {}, null, 2))}</textarea>
      <div id="set-aliases-err" class="item-sub hidden" style="color:var(--st-red);margin-top:4px"></div>
    </div>

    <div class="settings-section">
      <div class="settings-sec-title">03 / NETWORK & FALLBACK · 下载与兜底</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <div>
          <div class="item-sub" style="margin-bottom:3px">单文件下载总超时（秒）</div>
          <input id="set_deadline" class="mono-num" type="number" min="15" value="${cfg.download.deadline || 120}" style="width:100%" />
        </div>
        <div>
          <div class="item-sub" style="margin-bottom:3px">未分类兜底目录名</div>
          <input id="set_fallback" value="${escHtml(cfg.authors.fallback_dir || "_未分类")}" style="width:100%" />
        </div>
      </div>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;margin-top:18px;padding-top:12px;border-top:1px solid var(--pe-rule)">
      <button class="btn-ghost" id="set-open-bak" type="button">${icon("folder", "ico-sm")} 打开备份目录</button>
      <div style="display:flex;gap:8px">
        <button class="btn-ghost" id="set-cancel" type="button">取消</button>
        <button class="btn-primary" id="set-save" type="button">${icon("check", "ico-sm")} 保存设置</button>
      </div>
    </div>
  `);

  const aliasInp = document.getElementById("set_aliases");
  const aliasErr = document.getElementById("set-aliases-err");
  const saveBtn = document.getElementById("set-save");

  function validateAliases() {
    try {
      const parsed = JSON.parse(aliasInp.value || "{}");
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("必须是 JSON 对象键值对");
      }
      aliasErr.classList.add("hidden");
      aliasErr.textContent = "";
      aliasInp.style.borderColor = "";
      saveBtn.disabled = false;
      return parsed;
    } catch (err) {
      aliasErr.textContent = `JSON 语法错误：${err.message}`;
      aliasErr.classList.remove("hidden");
      aliasInp.style.borderColor = "var(--st-red)";
      saveBtn.disabled = true;
      return null;
    }
  }
  aliasInp.oninput = validateAliases;

  document.querySelectorAll("[data-pick-key]").forEach((b) => {
    b.onclick = async () => {
      const k = b.dataset.pickKey;
      b.disabled = true;
      try {
        const res = await api("/api/dialog/pick", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind: "folder", initial_dir: document.getElementById(`set_${k}`).value }),
        });
        if (res.busy) { toast("系统文件选择框已打开", "info"); return; }
        if (res.paths?.[0]) document.getElementById(`set_${k}`).value = res.paths[0];
      } catch (err) {
        toast(`打开选择框失败：${err.message}`, "err");
      } finally {
        b.disabled = false;
      }
    };
  });

  document.getElementById("set-open-bak").onclick = () => api("/api/shell/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "open_dir", target: document.getElementById("set_backup_root").value }),
  });

  document.getElementById("set-cancel").onclick = closeModal;
  saveBtn.onclick = async () => {
    const aliases = validateAliases();
    if (!aliases) return;
    try {
      const next = structuredClone(cfg);
      for (const [k] of PATH_FIELDS) {
        next.paths[k] = document.getElementById(`set_${k}`).value.trim();
      }
      next.authors.aliases = aliases;
      next.authors.fallback_dir = document.getElementById("set_fallback").value.trim() || "_未分类";
      next.download.deadline = Math.max(15, parseInt(document.getElementById("set_deadline").value || "120", 10));
      state.config = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(next),
      });
      closeModal();
      toast("设置已保存", "ok");
    } catch (e) {
      toast(`保存失败：${e.message}`, "err");
    }
  };
}
