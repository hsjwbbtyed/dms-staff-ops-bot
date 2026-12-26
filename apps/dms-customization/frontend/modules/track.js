/* 功能模块：运单轨迹（只读）。依赖 core.js 里的 $ / esc / api / toast / parseWaybills / missingNotice。 */
(function () {
let st = {waybills: "", results: []};

async function render(root) {
  root.innerHTML = `
    <div class="card">
      <div class="filters">
        <label class="f" style="grid-column:1/-1">运单号（多个用逗号、空格或换行分隔，最多 20 个）
          <textarea id="tWb" rows="3" placeholder="GFUS0104...">${esc(st.waybills)}</textarea></label>
      </div>
      <div id="tMiss"></div>
      <div class="toolbar"><button class="btn primary" id="tSearch">查轨迹</button><button class="btn" id="tReset">清空</button></div>
    </div>
    <div id="tOut"></div>`;
  $("#tSearch").onclick = () => { st.waybills = $("#tWb").value; load(); };
  $("#tReset").onclick = () => { st = {waybills: "", results: []}; render(root); };
  if (st.waybills) draw();
}

async function load() {
  $("#tOut").innerHTML = `<div class="card empty">查询中…</div>`;
  try {
    st.results = await api("/track?waybills=" + encodeURIComponent(st.waybills));
    $("#tMiss").innerHTML = missingNotice(parseWaybills(st.waybills), st.results.filter(r => r.found).map(r => r.waybill_no), "");
    draw();
  } catch (e) { $("#tOut").innerHTML = ""; toast(e.message, true); }
}

function draw() {
  $("#tOut").innerHTML = st.results.map(r => {
    const head = `<div class="toolbar"><b>${esc(r.waybill_no)}</b>
      ${Object.entries(r.summary || {}).map(([k, v]) => `<span class="muted">${esc(k)}：${esc(v)}</span>`).join("　")}
      ${r.note ? `<span class="muted">（${esc(r.note)}）</span>` : ""}</div>`;
    if (!r.found) return `<div class="card">${head}</div>`;
    return `<div class="card tablewrap">${head}<table>
      <thead><tr><th>时间（站点当地）</th><th>站点</th><th>操作码</th><th>内部描述</th><th>对客户的文案</th><th>操作人</th></tr></thead>
      <tbody>${r.events.map((e, i) => `<tr class="${i === 0 ? "sel" : ""}"><td>${esc(e.time)}</td><td>${esc(e.location ?? "—")}</td>
        <td>${esc(e.code ?? "—")}</td><td>${esc(e.internal ?? "—")}</td><td>${esc(e.public ?? "")}</td><td>${esc(e.operator ?? "—")}</td></tr>`).join("")}</tbody>
      </table><small class="muted">第一行是最新的一条；共 ${r.events.length} 条</small></div>`;
  }).join("");
}

Modules.register("track", render);
})();
