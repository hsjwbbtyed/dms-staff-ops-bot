/* 功能模块：派送任务列表。依赖 core.js 里的 $ / esc / api / toast / showResults / closeModal。 */
(function () {
/* ---------------- 派送任务列表 ---------------- */
const TASK_COLS = [
  ["code", "任务编码"], ["station", "站点"], ["dispatcher", "派送方"], ["area_name", "快递员区域名称"],
  ["route_name", "快递员路线"], ["gen_mode", "生成方式"], ["split_mode", "拆分模式"], ["dispatch_mode", "派送模式"],
  ["dispatch_date", "派送日期"], ["waybill_count", "运单数量"], ["status", "任务状态"], ["pre_courier", "预分快递员"],
];
const ACTION_BTNS = [
  ["merge", "合并"], ["route_plan", "路线规划", "primary"], ["split", "拆分", "primary"], ["confirm", "确认", "primary"],
  ["push", "推送", "primary"], ["revoke", "撤回", "danger"],
];
let taskState = {rows: [], selected: new Set(), filters: {station: "CNO01"}};

async function renderTasks(root) {
  const meta = await api("/tasks/meta");
  const f = taskState.filters;
  root.innerHTML = `
    <div class="card">
      <div class="filters">
        <label class="f">站点<select id="fStation">${meta.stations.map(s => `<option ${f.station === s ? "selected" : ""}>${s}</option>`).join("")}</select></label>
        <label class="f">任务状态<select id="fStatus"><option value="">全部</option>${meta.statuses.map(s => `<option ${f.status === s ? "selected" : ""}>${s}</option>`).join("")}</select></label>
        <label class="f">派送方<input id="fDisp" placeholder="如 CNO-self" value="${esc(f.dispatcher || "")}"></label>
        <label class="f">任务编码 / 路线<input id="fKey" placeholder="关键词" value="${esc(f.keyword || "")}"></label>
      </div>
      <div class="toolbar">
        <button class="btn primary" id="btnSearch">查询</button>
        <button class="btn" id="btnReset">重置</button>
        <span style="flex:1"></span>
        ${ACTION_BTNS.map(([a, n, k]) => `<button class="btn ${k || ""}" data-act="${a}">${n}</button>`).join("")}
        <button class="btn" id="btnExport">导出</button>
      </div>
    </div>
    <div class="card tablewrap"><table>
      <thead><tr><th><input type="checkbox" id="chkAll"></th><th>序号</th>${TASK_COLS.map(c => `<th>${c[1]}</th>`).join("")}<th>操作</th></tr></thead>
      <tbody id="taskBody"></tbody></table><div id="taskEmpty" class="empty" hidden>没有符合条件的任务</div></div>`;
  $("#btnSearch").onclick = () => { readFilters(); loadTasks(); };
  $("#btnReset").onclick = () => { taskState.filters = {station: meta.stations[0]}; renderTasks(root); };
  $("#btnExport").onclick = exportCsv;
  root.querySelectorAll("[data-act]").forEach(b => b.onclick = () => doAction(b.dataset.act, b.textContent));
  $("#chkAll").onchange = e => {
    taskState.selected = e.target.checked ? new Set(taskState.rows.map(r => r.code)) : new Set(); drawRows();
  };
  loadTasks();
}
function readFilters() {
  taskState.filters = {station: $("#fStation").value, status: $("#fStatus").value,
    dispatcher: $("#fDisp").value.trim(), keyword: $("#fKey").value.trim()};
}
async function loadTasks() {
  const q = new URLSearchParams(Object.entries(taskState.filters).filter(([, v]) => v)).toString();
  try {
    taskState.rows = await api("/tasks?" + q);
    taskState.selected = new Set([...taskState.selected].filter(c => taskState.rows.some(r => r.code === c)));
    drawRows();
  } catch (e) { toast(e.message, true); }
}
function drawRows() {
  const rows = taskState.rows;
  $("#taskEmpty").hidden = rows.length > 0;
  $("#taskBody").innerHTML = rows.map((r, i) => `
    <tr class="${taskState.selected.has(r.code) ? "sel" : ""}">
      <td><input type="checkbox" data-code="${r.code}" ${taskState.selected.has(r.code) ? "checked" : ""}></td>
      <td>${i + 1}</td>
      ${TASK_COLS.map(([k]) => k === "status" ? `<td><span class="st s-${esc(r.status)}">${esc(r.status)}</span></td>` : `<td>${esc(r[k] ?? "—")}</td>`).join("")}
      <td><button class="link" data-edit="${r.code}">编辑</button></td></tr>`).join("");
  $("#taskBody").querySelectorAll("[data-code]").forEach(c => c.onchange = () => {
    c.checked ? taskState.selected.add(c.dataset.code) : taskState.selected.delete(c.dataset.code); drawRows();
  });
  $("#taskBody").querySelectorAll("[data-edit]").forEach(b => b.onclick = () => openEdit(b.dataset.edit));
  $("#chkAll").checked = rows.length > 0 && taskState.selected.size === rows.length;
}

async function doAction(action, label) {
  const ids = [...taskState.selected];
  if (!ids.length) return toast("请先勾选任务", true);
  if (["revoke", "push"].includes(action) && !confirm(`确认对 ${ids.length} 个任务执行「${label}」？`)) return;
  try {
    const res = await api("/tasks/actions/" + action, {method: "POST", body: JSON.stringify({ids})});
    showResults(label, res);
    taskState.selected = new Set(); loadTasks();
  } catch (e) { toast(e.message, true); }
}
async function openEdit(code) {
  const t = taskState.rows.find(r => r.code === code);
  let opts;
  try { opts = await api("/tasks/options?station=" + encodeURIComponent(t.station)); } catch (e) { return toast(e.message, true); }
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>编辑</h3>
    <div class="field"><span>任务编码</span><input disabled value="${esc(t.code)}"></div>
    <div class="field"><span>邮编</span><input disabled value="${esc(t.zipcodes.join(","))}"></div>
    <div class="field"><span>原派送方</span><input disabled value="${esc(t.dispatcher)}"></div>
    <div class="field"><span class="req">新派送方</span><select id="eDisp">${opts.dispatchers.map(d => `<option ${d === t.dispatcher ? "selected" : ""}>${esc(d)}</option>`).join("")}</select></div>
    <div class="field"><span>预分快递员</span><select id="eCour"><option value="">请选择</option>${opts.couriers.map(c => `<option ${c === t.pre_courier ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></div>
    <div class="actions"><button class="btn" id="eCancel">取消</button><button class="btn primary" id="eOk">确定</button></div></div></div>`;
  $("#eCancel").onclick = closeModal;
  $("#eOk").onclick = async () => {
    try {
      await api(`/tasks/${encodeURIComponent(code)}/edit`, {method: "POST",
        body: JSON.stringify({new_dispatcher: $("#eDisp").value, pre_courier: $("#eCour").value || null})});
      closeModal(); toast("已保存"); loadTasks();
    } catch (e) { toast(e.message, true); }
  };
}

function exportCsv() {
  const head = TASK_COLS.map(c => c[1]).join(",");
  const lines = taskState.rows.map(r => TASK_COLS.map(([k]) => `"${String(r[k] ?? "").replace(/"/g, '""')}"`).join(","));
  const blob = new Blob(["﻿" + [head, ...lines].join("\n")], {type: "text/csv;charset=utf-8"});
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "派送任务.csv"; a.click();
}

Modules.register("tasks", renderTasks);
})();
