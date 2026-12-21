/* 功能模块：退回站点管理 · 下达 / 撤回指令（目前只有「重派」）。依赖 core.js。 */
(function () {
let st = {rows: [], selected: new Set(), waybills: "", days: 30, commands: []};

async function render(root) {
  try { st.commands = await api("/redelivery/commands"); } catch (e) { return toast(e.message, true); }
  root.innerHTML = `
    <div class="card">
      <div class="filters">
        <label class="f" style="grid-column:1/-1">运单号（多个用逗号、空格或换行分隔，最多 200 个）
          <textarea id="rWb" rows="4" placeholder="GFUS0108...">${esc(st.waybills)}</textarea></label>
        <label class="f">时间范围<select id="rDays">${[[7, "最近 7 天"], [30, "最近 30 天"], [90, "最近 90 天"], [180, "最近 180 天"], [365, "最近 1 年"]].map(([d, n]) => `<option value="${d}" ${st.days === d ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      </div>
      <div id="rMiss"></div>
      <div class="toolbar">
        <button class="btn primary" id="rSearch">查询</button><button class="btn" id="rReset">清空</button>
        <span style="flex:1"></span>
        <button class="btn" id="rRevoke">撤回指令</button>
        <button class="btn primary" id="rOrder">下达指令</button>
      </div>
    </div>
    <div class="card tablewrap"><table>
      <thead><tr><th><input type="checkbox" id="rAll"></th><th>运单号</th><th>状态</th><th>问题类型</th><th>当前指令</th>
        <th>指令人 / 时间</th><th>站点</th><th>转运中心</th><th>库位</th><th>联系收件人</th><th>收件人反馈</th><th>退回时间</th></tr></thead>
      <tbody id="rBody"></tbody></table><div id="rEmpty" class="empty">输入运单号后查询</div></div>`;
  $("#rSearch").onclick = () => { st.waybills = $("#rWb").value; st.days = Number($("#rDays").value); load(); };
  $("#rReset").onclick = () => { st = {...st, rows: [], selected: new Set(), waybills: ""}; render(root); };
  $("#rOrder").onclick = openOrder;
  $("#rRevoke").onclick = openRevoke;
  $("#rAll").onchange = e => { st.selected = e.target.checked ? new Set(st.rows.map(r => r.id)) : new Set(); draw(); };
  if (st.waybills) load();
}

async function load() {
  try {
    st.rows = await api("/redelivery/stock?days=" + st.days + "&waybills=" + encodeURIComponent(st.waybills));
    $("#rMiss").innerHTML = missingNotice(parseWaybills(st.waybills), st.rows.map(r => r.waybill_no),
      "这页查的是<b>库内的退回件</b>（退回站点管理）：不在库里、或超出时间范围的单号查不到。要查「问题件」请到左边的<b>问题件工作台</b>。");
    st.selected = new Set([...st.selected].filter(i => st.rows.some(r => r.id === i)));
    draw();
    if (!st.rows.length) $("#rEmpty").textContent = "没有查到库内件（默认查近 30 天）";
  } catch (e) { toast(e.message, true); }
}

function draw() {
  $("#rEmpty").hidden = st.rows.length > 0;
  $("#rBody").innerHTML = st.rows.map(r => `
    <tr class="${st.selected.has(r.id) ? "sel" : ""}">
      <td><input type="checkbox" data-id="${esc(r.id)}" ${st.selected.has(r.id) ? "checked" : ""}></td>
      <td>${esc(r.waybill_no)}</td><td>${esc(r.status_name)}</td>
      <td>${esc(r.problem_name ?? "—")}${r.sop_warning ? ` <span class="warn" title="${esc(r.sop_warning)}">⚠</span>` : ""}</td>
      <td>${r.command_name ? `<span class="st s-已推送">${esc(r.command_name)}</span>` : `<span class="muted">未下达</span>`}</td>
      <td>${esc(r.command_by ?? "—")}<br><small class="muted">${esc(r.command_time ?? "")}</small></td>
      <td>${esc(r.station ?? "—")}</td><td>${esc(r.center ?? "—")}</td><td>${esc(r.storage_no ?? "—")}</td>
      <td>${esc(r.contact ?? "—")}</td><td>${esc(r.feedback ?? "—")}</td><td>${esc(r.return_time ?? "—")}</td></tr>`).join("");
  $("#rBody").querySelectorAll("[data-id]").forEach(c => c.onchange = () => {
    c.checked ? st.selected.add(c.dataset.id) : st.selected.delete(c.dataset.id); draw();
  });
  $("#rAll").checked = st.rows.length > 0 && st.selected.size === st.rows.length;
}

function openOrder() {
  const ids = [...st.selected];
  if (!ids.length) return toast("请先勾选库内件", true);
  const picked = st.rows.filter(r => ids.includes(r.id));
  const warned = picked.filter(r => r.sop_warning);
  const already = picked.filter(r => r.command_name);
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>下达指令（${ids.length} 单）</h3>
    <div class="field"><span>运单号</span><div class="chips">${picked.map(r => `<code>${esc(r.waybill_no)}</code>`).join(" ")}</div></div>
    <div class="field"><span class="req">指令</span><div class="radios">
      ${st.commands.map((c, i) => `<label class="radio"><input type="radio" name="cmd" value="${c.code}" ${i === 0 ? "checked" : ""}><span>${esc(c.name)}</span></label>`).join("")}
      <span class="muted">退回客户、销毁等指令待接入</span></div></div>
    ${warned.length ? `<div class="notice">⚠ ${warned.length} 单的问题类型按 SOP 属<b>不可重派</b>（如地址错误）：请确认地址已更正（换地址须先换面单）或已联系收件人。<br><small>${warned.map(r => esc(r.waybill_no) + "：" + esc(r.problem_name)).join("；")}</small></div>` : ""}
    ${already.length ? `<div class="notice">ℹ ${already.length} 单已经有指令（${[...new Set(already.map(r => r.command_name))].map(esc).join("、")}），再次下达会覆盖或被 DMS 拒绝。</div>` : ""}
    <div class="actions"><button class="btn" id="oCancel">取消</button><button class="btn primary" id="oOk">确认下达</button></div></div></div>`;
  $("#oCancel").onclick = closeModal;
  $("#oOk").onclick = async () => {
    const command = Number(document.querySelector('input[name="cmd"]:checked').value);
    $("#oOk").disabled = true;
    try {
      const res = await api("/redelivery/order", {method: "POST", body: JSON.stringify({ids, command})});
      const byId = Object.fromEntries(picked.map(r => [r.id, r.waybill_no]));
      showResults("下达指令", Object.fromEntries(Object.entries(res).map(([k, v]) => [byId[k] || k, v])));
      st.selected = new Set(); load();
    } catch (e) { toast(e.message, true); $("#oOk").disabled = false; }
  };
}

function openRevoke() {
  const picked = st.rows.filter(r => st.selected.has(r.id));
  if (!picked.length) return toast("请先勾选库内件", true);
  const withCmd = picked.filter(r => r.command_name), without = picked.filter(r => !r.command_name);
  if (!withCmd.length) return toast("勾选的库内件都没有指令，没有可撤回的", true);
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>撤回指令（${withCmd.length} 单）</h3>
    <div class="field"><span>运单号 / 当前指令</span><div class="chips">${withCmd.map(r => `<code>${esc(r.waybill_no)}</code> ${esc(r.command_name)}`).join("<br>")}</div></div>
    ${without.length ? `<div class="notice">ℹ ${without.length} 单没有指令，已自动跳过：<small>${without.map(r => esc(r.waybill_no)).join("、")}</small></div>` : ""}
    <div class="notice">撤回后这些单会回到「未下达」状态；之后可以重新下达。</div>
    <div class="actions"><button class="btn" id="cCancel">取消</button><button class="btn primary" id="cOk">确认撤回</button></div></div></div>`;
  $("#cCancel").onclick = closeModal;
  $("#cOk").onclick = async () => {
    $("#cOk").disabled = true;
    const ids = withCmd.map(r => r.id), byId = Object.fromEntries(withCmd.map(r => [r.id, r.waybill_no]));
    try {
      const res = await api("/redelivery/cancel", {method: "POST", body: JSON.stringify({ids})});
      st.selected = new Set(); await load();                       // 回查：以 DMS 现在的「当前指令」为准
      const now = Object.fromEntries(st.rows.map(r => [r.id, r]));
      const shown = {};
      for (const [k, v] of Object.entries(res)) {
        shown[byId[k] || k] = v !== "成功" ? v
          : (now[k] && now[k].command_name ? `DMS 说成功，但当前仍显示「${now[k].command_name}」，稍后刷新再看` : "成功（已回查：当前指令已清空）");
      }
      showResults("撤回指令", shown);
    } catch (e) { toast(e.message, true); $("#cOk").disabled = false; }
  };
}

Modules.register("redelivery", render);
})();
