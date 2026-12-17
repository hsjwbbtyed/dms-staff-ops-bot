/* 站点运营台 —— 前端框架
 * 加功能 = 在 MODULES 里加一项，并写一个 render 函数。
 * 所有数据都走 /api，前端不知道也不关心后面是 DMS 还是别的系统。
 */
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const OPERATOR = (() => { try { return localStorage.getItem("operator") || "local"; } catch { return "local"; } })();

async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    ...opts,
    headers: {"Content-Type": "application/json", "X-Operator": OPERATOR, "X-Source": "ui", ...(opts.headers || {})},
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || ("请求失败 " + res.status));
  return data;
}

let toastTimer;
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast show" + (err ? " err" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = "toast", 3200);
}

/* ---------------- 模块注册表 ---------------- */
const MODULES = [
  {id: "dashboard", title: "站点看板", soon: true},
  {id: "tasks", title: "派送任务列表", render: renderTasks},
  {id: "pool", title: "任务运单池", soon: true},
  {id: "problem", title: "问题件工作台", render: renderProblems},
  {id: "bag", title: "袋号查询", soon: true},
  {id: "staff-in", title: "内部员工管理", soon: true},
  {id: "staff-out", title: "外部员工管理", soon: true},
  {id: "driver-reg", title: "司机注册申请", soon: true},
  {id: "audit", title: "操作日志", render: renderAudit},
];
let current = "tasks";

function renderTabs() {
  $("#tabs").innerHTML = MODULES.map(m =>
    `<button class="tab ${m.id === current ? "active" : ""} ${m.soon ? "soon" : ""}" data-id="${m.id}">${m.title}</button>`).join("");
  $("#tabs").onclick = e => { const b = e.target.closest(".tab"); if (b) go(b.dataset.id); };
}
function go(id) {
  current = id; renderTabs();
  const m = MODULES.find(x => x.id === id);
  if (m.render) m.render($("#view"));
  else $("#view").innerHTML = `<div class="card empty">「${esc(m.title)}」功能待接入。<br>在 <code>MODULES</code> 中补上 render 函数，并在后端适配器里补对应接口即可。</div>`;
}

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
  const meta = await api("/meta");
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
function showResults(label, res) {
  const items = Object.entries(res).map(([c, m]) => `<li class="${/^(失败|未实现)/.test(m) ? "bad" : ""}">${esc(c)}：${esc(m)}</li>`).join("");
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>「${esc(label)}」执行结果</h3><ul class="result-list">${items}</ul>
    <div class="actions"><button class="btn primary" id="mClose">知道了</button></div></div></div>`;
  $("#mClose").onclick = closeModal;
}
function closeModal() { $("#modalRoot").innerHTML = ""; }

async function openEdit(code) {
  const t = taskState.rows.find(r => r.code === code);
  let opts;
  try { opts = await api("/options?station=" + encodeURIComponent(t.station)); } catch (e) { return toast(e.message, true); }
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
    <div class="actions"><button class="btn" id="cCancel">取消</button><button class="btn primary" id="cOk">确认</button></div></div></div>`;
  const val = name => { const x = document.querySelector(`input[name="${name}"]:checked`); return x ? x.value : null; };
  document.querySelectorAll('input[name="reason"]').forEach(r => r.onchange = () => {
    const kids = (reasons.find(x => x.key === r.value).children) || [];
    $("#subBox").hidden = !kids.length;
    $("#subRadios").innerHTML = radios("sub", kids);
  });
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
      showResults("关单", res); pbState.selected = new Set(); loadProblems();
    } catch (e) { toast(e.message, true); $("#cOk").disabled = false; }
  };
}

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

/* ---------------- 启动 ---------------- */
(async function init() {
  try {
    const m = await api("/meta");
    const b = $("#adapterBadge");
    b.textContent = m.adapter === "mock" ? "演示数据" : "已连接 DMS";
    b.className = "badge " + (m.adapter === "mock" ? "mock" : "live");
  } catch {}
  renderTabs(); go(current);
})();
