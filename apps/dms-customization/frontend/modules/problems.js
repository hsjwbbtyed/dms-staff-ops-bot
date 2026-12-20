/* 功能模块：问题件工作台（关单）。依赖 core.js 里的 $ / esc / api / toast / showResults / closeModal。 */
(function () {
/* ---------------- 问题件工作台（关单） ---------------- */
let pbState = {rows: [], selected: new Set(), filters: {}, reasons: null, defaults: null};

async function renderProblems(root) {
  const f = pbState.filters;
  root.innerHTML = `
    <div class="card">
      <div class="filters">
        <label class="f" style="grid-column:span 2">运单号（多个用逗号或换行分隔）<textarea id="pWb" rows="4" placeholder="GFUS0108...">${esc(f.waybills || "")}</textarea></label>
        <label class="f">时间范围<select id="pDays">${[[7, "最近 7 天"], [30, "最近 30 天"], [90, "最近 90 天"], [180, "最近 180 天"], [365, "最近 1 年"]].map(([d, n]) => `<option value="${d}" ${(f.days || 30) === d ? "selected" : ""}>${n}</option>`).join("")}</select></label>
        <label class="f">状态<select id="pSt"><option value="">全部</option><option ${f.status === "处理中" ? "selected" : ""}>处理中</option><option ${f.status === "已完结" ? "selected" : ""}>已完结</option></select></label>
      </div>
      <div id="pMiss"></div>
      <div class="toolbar">
        <button class="btn primary" id="pSearch">查询</button><button class="btn" id="pReset">重置</button>
        <span style="flex:1"></span>
        <span class="muted" id="pDefHint" style="font-size:12px"></span>
        <button class="btn" id="pCloseOther" title="选别的关单原因">其他原因…</button>
        <button class="btn danger" id="pClose">关单</button>
      </div>
    </div>
    <div class="card tablewrap"><table>
      <thead><tr><th><input type="checkbox" id="pAll"></th><th>运单号</th><th>问题类型</th><th>子类型</th><th>状态</th><th>处理指令</th><th>创建时间</th><th>问题件 ID</th></tr></thead>
      <tbody id="pBody"></tbody></table><div id="pEmpty" class="empty" hidden>没有符合条件的问题件</div></div>`;
  $("#pSearch").onclick = () => { pbState.filters = {waybills: $("#pWb").value, status: $("#pSt").value, days: Number($("#pDays").value)}; loadProblems(); };
  $("#pReset").onclick = () => { pbState.filters = {}; renderProblems(root); };
  $("#pCloseOther").onclick = openClose;
  $("#pClose").onclick = () => closeWithDefaults();
  api("/close-defaults").then(d => {                       // 一键关单的默认值：错误登记 / 异常件上报错误 / 备注 1
    pbState.defaults = d;
    $("#pDefHint").textContent = d ? `一键关单：${d.label}，备注「${d.remark}」${d.ready ? "" : "（编码未配置，不能提交）"}` : "";
  }).catch(() => {});
  $("#pAll").onchange = e => {
    pbState.selected = e.target.checked ? new Set(pbState.rows.map(r => r.id)) : new Set(); drawProblems();
  };
  loadProblems();
}
async function loadProblems() {
  const f = pbState.filters;
  const q = new URLSearchParams(Object.entries({waybills: f.waybills, status: f.status, days: f.days}).filter(([, v]) => v)).toString();
  try {
    pbState.rows = await api("/problems?" + q);
    $("#pMiss").innerHTML = missingNotice(parseWaybills(f.waybills), pbState.rows.map(r => r.waybill_no),
      `这几个在「${$("#pDays").selectedOptions[0].textContent}」里没有问题件${f.status ? `（状态筛选「${f.status}」也会过滤掉别的状态）` : ""}。可以把「时间范围」调大再查，或到 DMS 里确认单号。`);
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
      <td><input type="checkbox" data-pid="${r.id}" ${pbState.selected.has(r.id) ? "checked" : ""}></td>
      <td>${esc(r.waybill_no)}</td><td>${esc(r.type_name)}</td><td>${esc(r.sub_type_name ?? "—")}</td>
      <td><span class="st ${closed ? "s-已推送" : "s-待确认"}">${esc(r.status_name)}</span></td>
      <td>${esc(r.command_name ?? "—")}</td><td>${esc(r.create_date ?? "—")}</td><td class="muted">${r.id}</td></tr>`;
  }).join("");
  $("#pBody").querySelectorAll("[data-pid]").forEach(c => c.onchange = () => {
    const id = Number(c.dataset.pid); c.checked ? pbState.selected.add(id) : pbState.selected.delete(id); drawProblems();
  });
}

// 一键关单：用默认原因、二级和备注，不弹窗。没勾选 / 没有默认值时退回弹窗。
async function closeWithDefaults() {
  const ids = [...pbState.selected];
  if (!ids.length) return toast("请先勾选要关单的问题件", true);
  const d = pbState.defaults;
  if (!d) return openClose();
  if (!d.ready) return toast(`默认原因「${d.label}」的 DMS 编码还没配置，不能提交`, true);
  const picked = pbState.rows.filter(r => ids.includes(r.id));
  $("#pClose").disabled = true;
  try {
    const res = await api("/problems/close", {method: "POST", body: JSON.stringify({ids, reason: d.reason, sub_reason: d.sub_reason, remark: d.remark})});
    showCloseResults(picked, res, `${d.label}，备注「${d.remark}」`);
    pbState.selected = new Set(); loadProblems();
  } catch (e) { toast(e.message, true); }
  $("#pClose").disabled = false;
}

// 结果列表。DMS 只回「操作成功」，不保证真的关掉了（两份抓包里关单后立刻查询都还是处理中），
// 所以提交后重新查询这些单，逐个确认是不是「已完结」，没完结的明确标出来。
function showCloseResults(picked, res, what) {
  const byId = Object.fromEntries(picked.map(r => [String(r.id), r]));
  const rows = Object.entries(res).map(([id, msg]) => ({id: Number(id), no: (byId[id] || {}).waybill_no || id, msg}));
  const skipped = rows.filter(r => /^已完结，无需操作/.test(r.msg));       // 关单前核对时就已经是已完结：没有动它
  const failed = rows.filter(r => /^失败/.test(r.msg));
  const sent = rows.filter(r => !skipped.includes(r) && !failed.includes(r));   // 这次真正提交关单的
  const group = (title, cls, list, text) => list.length ? `<h4 class="${cls}">${title}（${list.length}）</h4><ul class="result-list">${list.map(r =>
    `<li data-id="${r.id}">${esc(r.no)}：<span>${text(r)}</span></li>`).join("")}</ul>` : "";
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>关单结果</h3>
    <p class="muted" style="margin-top:-8px">${esc(what || "")}</p>
    <p id="cSum"></p>
    ${group("本次关闭", "", sent, () => "已提交，正在向 DMS 确认…")}
    ${group("已完结，无需操作（没有动它）", "muted", skipped, () => "已完结")}
    ${group("失败", "bad", failed, r => esc(r.msg))}
    <div class="actions"><button class="btn primary" id="mClose">知道了</button></div></div></div>`;
  $("#mClose").onclick = closeModal;
  const line = id => document.querySelector(`.result-list li[data-id="${id}"] span`);
  let checking = sent.length > 0;
  const sum = () => {
    const ok = sent.filter(r => r.ok).length, left = sent.length - ok;
    $("#cSum").innerHTML = `共 ${rows.length} 单：<b>本次关闭 ${sent.length}</b>` +
      `${sent.length ? `（${checking ? `已确认 ${ok}，其余正在向 DMS 确认…` : left ? `已确认 ${ok}，<b class="bad">${left} 单 DMS 里还显示处理中</b>` : "全部已确认"}）` : ""}` +
      `，<b>已完结无需操作 ${skipped.length}</b>${failed.length ? `，<b class="bad">失败 ${failed.length}</b>` : ""}`;
  };
  sum();
  if (!sent.length) return;
  (async () => {
    const waybills = [...new Set(sent.map(r => r.no))].join(",");
    for (const wait of [1500, 3000, 5000]) {
      if (sent.every(r => r.ok)) break;
      await new Promise(ok => setTimeout(ok, wait));
      let list;
      try { list = await api("/problems?days=365&waybills=" + encodeURIComponent(waybills)); } catch { continue; }
      for (const r of sent) {
        const hit = list.find(x => x.id === r.id);
        if (hit && hit.status_name === "已完结") { r.ok = true; const el = line(r.id); if (el) el.textContent = "✅ 已完结"; }
      }
      sum();
    }
    for (const r of sent) if (!r.ok) {
      const el = line(r.id);
      if (el) { el.textContent = "⚠ 已提交，但 DMS 里还显示「处理中」：可能有延迟，稍后点查询再看；一直不变就是没关掉，请到 DMS 里确认"; el.parentElement.classList.add("bad"); }
    }
    checking = false; sum(); loadProblems();
  })();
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
      showCloseResults(picked, res, `${val("reason") && reasons.find(x => x.key === val("reason")).label}${sub ? " / " + (reasons.find(x => x.key === val("reason")).children.find(c => c.key === sub) || {}).label : ""}，备注「${remark}」`);
      pbState.selected = new Set(); loadProblems();
    } catch (e) { toast(e.message, true); $("#cOk").disabled = false; }
  };
}

Modules.register("problems", renderProblems);
})();
