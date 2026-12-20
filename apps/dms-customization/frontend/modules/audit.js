/* 功能模块：操作日志。依赖 core.js 里的 $ / esc / api / toast / showResults / closeModal。 */
(function () {
/* ---------------- 操作日志 ---------------- */
async function renderAudit(root) {
  root.innerHTML = `<div class="card tablewrap"><table><thead><tr><th>时间</th><th>操作人</th><th>来源</th><th>动作</th><th>对象</th><th>结果</th></tr></thead><tbody id="auditBody"></tbody></table><div id="auditEmpty" class="empty" hidden>暂无记录</div></div>`;
  try {
    const rows = await api("/audit?limit=200");
    $("#auditEmpty").hidden = rows.length > 0;
    $("#auditBody").innerHTML = rows.map(r => {
      const bad = Object.values(r.result || {}).some(v => typeof v === "string" && /^(失败|未实现)/.test(v));
      return `<tr><td>${esc(r.ts)}</td><td>${esc(r.operator)}</td><td>${esc(r.source)}</td><td>${esc(r.action)}</td>
        <td>${esc(r.targets.join(", "))}</td><td class="${bad ? "muted" : ""}">${esc(bad ? "部分失败" : "成功")}</td></tr>`;
    }).join("");
  } catch (e) { toast(e.message, true); }
}

Modules.register("audit", renderAudit);
})();
