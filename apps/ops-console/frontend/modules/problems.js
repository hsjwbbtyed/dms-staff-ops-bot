/* 功能模块：问题件工作台（关单）。依赖 core.js 里的 $ / esc / api / toast / showResults / closeModal。 */
(function () {
/* ---------------- 问题件工作台（关单） ---------------- */
let pbState = {rows: [], selected: new Set(), filters: {}, reasons: null};

async function renderProblems(root) {
  const f = pbState.filters;
  root.innerHTML = `
    <div class="card">
      <div class="filters">
        <label class="f" style="grid-column:span 2">运单号（多个用逗号或换行分隔）<textarea id="pWb" rows="2" placeholder="GFUS0108...">${esc(f.waybills || "")}</textarea></label>
        <label class="f">状态<select id="pSt"><option value="">全部</option><option ${f.status === "处理中" ? "selected" : ""}>处理中</option><option ${f.status === "已完结" ? "selected" : ""}>已完结</option></select></label>
      </div>
      <div class="toolbar">
        <button class="btn primary" id="pSearch">查询</button><button class="btn" id="pReset">重置</button>
        <span style="flex:1"></span><button class="btn danger" id="pClose">关单</button>
      </div>
    </div>
    <div class="card tablewrap"><table>
      <thead><tr><th><input type="checkbox" id="pAll"></th><th>运单号</th><th>问题类型</th><th>子类型</th><th>状态</th><th>处理指令</th><th>创建时间</th><th>问题件 ID</th></tr></thead>
      <tbody id="pBody"></tbody></table><div id="pEmpty" class="empty" hidden>没有符合条件的问题件</div></div>`;
  $("#pSearch").onclick = () => { pbState.filters = {waybills: $("#pWb").value, status: $("#pSt").value}; loadProblems(); };
  $("#pReset").onclick = () => { pbState.filters = {}; renderProblems(root); };
  $("#pClose").onclick = openClose;
  $("#pAll").onchange = e => {
    pbState.selected = e.target.checked ? new Set(pbState.rows.filter(r => r.status_name !== "已完结").map(r => r.id)) : new Set(); drawProblems();
  };
  loadProblems();
}
async function loadProblems() {
  const f = pbState.filters;
  const q = new URLSearchParams(Object.entries({waybills: f.waybills, status: f.status}).filter(([, v]) => v)).toString();
  try {
    pbState.rows = await api("/problems?" + q);
    pbState.selected = new Set([...pbState.selected].filter(i => pbState.rows.some(r => r.id === i)));
    drawProblems();
  } catch (e) { pbState.rows = []; drawProblems(); toast(e.message, true); }
}
function drawProblems() {
  const rows = pbState.rows;
  $("#pEmpty").hidden = rows.length > 0;
  $("#pBody").innerHTML = rows.map(r => {
    const closed = r.status_name === "已完结";
    return `<tr class="${pbState.selected.has(r.id) ? "sel" : ""}">
      <td><input type="checkbox" data-pid="${r.id}" ${pbState.selected.has(r.id) ? "checked" : ""} ${closed ? "disabled" : ""}></td>
      <td>${esc(r.waybill_no)}</td><td>${esc(r.type_name)}</td><td>${esc(r.sub_type_name ?? "—")}</td>
      <td><span class="st ${closed ? "s-已推送" : "s-待确认"}">${esc(r.status_name)}</span></td>
      <td>${esc(r.command_name ?? "—")}</td><td>${esc(r.create_date ?? "—")}</td><td class="muted">${r.id}</td></tr>`;
  }).join("");
  $("#pBody").querySelectorAll("[data-pid]").forEach(c => c.onchange = () => {
    const id = Number(c.dataset.pid); c.checked ? pbState.selected.add(id) : pbState.selected.delete(id); drawProblems();
  });
}

async function openClose() {
  const ids = [...pbState.selected];
  if (!ids.length) return toast("请先勾选要关单的问题件", true);
  let reasons;
  try { reasons = await api("/close-reasons"); } catch (e) { return toast(e.message, true); }
  const picked = pbState.rows.filter(r => ids.includes(r.id));
  const radios = (name, items) => items.map(r =>
    `<label class="radio"><input type="radio" name="${name}" value="${esc(r.key)}"><span>${esc(r.label)}</span></label>`).join("");
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>关单（${ids.length} 单）</h3>
    <div class="field"><span>运单号</span><div class="chips">${picked.map(r => `<code>${esc(r.waybill_no)}</code>`).join(" ")}</div></div>
    <div class="field"><span class="req">详情</span><div class="radios">${radios("reason", reasons)}</div></div>
    <div id="subBox" class="subbox" hidden><div class="muted">请选择二级分类（必选）</div><div class="radios" id="subRadios"></div></div>
    <div class="field"><span class="req">备注</span><textarea id="cRemark" rows="4" maxlength="300"></textarea><small class="muted" id="cCount">0 / 300</small></div>
    <div id="cWarn" class="notice" hidden></div>
    <div class="actions"><button class="btn" id="cCancel">取消</button><button class="btn primary" id="cOk">确认</button></div></div></div>`;
  const val = name => { const x = document.querySelector(`input[name="${name}"]:checked`); return x ? x.value : null; };
  // 真实 DMS 要的是每个选项的编码；没配编码的选项选中后直接提示，不要等点了确认才被拒绝
  const checkCodes = () => {
    const r = reasons.find(x => x.key === val("reason")), sub = r && (r.children || []).find(c => c.key === val("sub"));
    const miss = r && (!r.code ? r.label : (sub && !sub.code ? `${r.label} / ${sub.label}` : ""));
    $("#cWarn").hidden = !miss; $("#cWarn").textContent = miss ? `⚠「${miss}」的 DMS 编码还没配置（data/close_reasons.json），点确认会被拒绝，不会提交到 DMS。` : "";
    $("#cOk").disabled = !!miss;
  };
  document.querySelectorAll('input[name="reason"]').forEach(r => r.onchange = () => {
    const kids = (reasons.find(x => x.key === r.value).children) || [];
    $("#subBox").hidden = !kids.length;
    $("#subRadios").innerHTML = radios("sub", kids);
    checkCodes();
  });
  $("#subRadios").onchange = checkCodes;
  $("#cRemark").oninput = e => $("#cCount").textContent = `${e.target.value.length} / 300`;
  $("#cCancel").onclick = closeModal;
  $("#cOk").onclick = async () => {
    const reason = val("reason"), sub = val("sub"), remark = $("#cRemark").value.trim();
    if (!reason) return toast("请选择详情", true);
    if (!$("#subBox").hidden && !sub) return toast("请选择二级分类", true);
    if (!remark) return toast("请填写备注", true);
    $("#cOk").disabled = true;
    try {
      const res = await api("/problems/close", {method: "POST", body: JSON.stringify({ids, reason, sub_reason: sub, remark})});
      const byId = Object.fromEntries(picked.map(r => [String(r.id), r.waybill_no]));          // 结果按运单号显示
      showResults("关单", Object.fromEntries(Object.entries(res).map(([k, v]) => [byId[k] || k, v])));
      pbState.selected = new Set(); loadProblems();
    } catch (e) { toast(e.message, true); $("#cOk").disabled = false; }
  };
}

Modules.register("problems", renderProblems);
})();
