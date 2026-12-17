/* 站点运营台 —— 前端公共部分：工具函数、模块注册、按 DMS 菜单层级渲染的侧边导航、路由。
 * 每个功能是 modules/<id>.js，调用 Modules.register(id, render) 注册自己；导航结构由后端 /api/nav 提供。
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

function showResults(label, res) {
  const items = Object.entries(res).map(([c, m]) => `<li class="${/^(失败|未实现)/.test(m) ? "bad" : ""}">${esc(c)}：${esc(m)}</li>`).join("");
  $("#modalRoot").innerHTML = `<div class="overlay"><div class="drawer"><h3>「${esc(label)}」执行结果</h3><ul class="result-list">${items}</ul>
    <div class="actions"><button class="btn primary" id="mClose">知道了</button></div></div></div>`;
  $("#mClose").onclick = closeModal;
}
function closeModal() { $("#modalRoot").innerHTML = ""; }

/* ---------------- 模块注册 ---------------- */
const Modules = {
  _r: {},
  register(id, render) { this._r[id] = render; },
  get(id) { return this._r[id]; },
};

/* ---------------- 导航（DMS 层级） ---------------- */
let NAV = [], LEAVES = {};

function collectLeaves(nodes) {
  for (const n of nodes) n.children ? collectLeaves(n.children) : (LEAVES[n.feature] = n);
}

function renderNav(current) {
  const tree = (nodes, depth) => nodes.map(n => n.children
    ? `<details class="nav-group d${depth}" open><summary title="${esc(n.code)}">${esc(n.label)}</summary>${tree(n.children, depth + 1)}</details>`
    : `<a class="nav-leaf ${n.feature === current ? "active" : ""} ${n.implemented ? "" : "soon"}" href="#/${esc(n.feature)}" title="${esc(n.dms_route || "DMS 路由待确认")}">${esc(n.label)}</a>`
  ).join("");
  $("#nav").innerHTML = tree(NAV, 0);
}

function crumb(leaf) {
  const route = leaf.dms_route
    ? `<code>${esc(leaf.dms_route)}</code>` : `<span class="muted">DMS 路由待确认</span>`;
  const verify = leaf.names_verified ? "" : `<span class="tag">名称待核对</span>`;
  return `<div class="crumb"><span>${leaf.path.map(esc).join(" › ")}</span>${verify}<span class="route">DMS 路由：${route}</span></div>`;
}

function go() {
  const id = (location.hash.match(/^#\/([\w-]+)/) || [])[1];
  const first = Object.values(LEAVES).find(l => l.implemented);
  const leaf = LEAVES[id] || first;
  if (!leaf) return;
  renderNav(leaf.feature);
  const view = $("#view");
  const render = Modules.get(leaf.feature);
  view.innerHTML = crumb(leaf) + `<div id="page"></div>`;
  if (leaf.implemented && render) render($("#page"));
  else $("#page").innerHTML = `<div class="card empty">「${esc(leaf.title)}」功能待接入。<br>新建 <code>ops_console/features/${esc(leaf.feature)}/</code> 和 <code>frontend/modules/${esc(leaf.feature)}.js</code> 即可。</div>`;
}

(async function init() {
  try {
    const m = await api("/meta");
    const b = $("#adapterBadge");
    b.textContent = m.adapter === "mock" ? "演示数据" : "已连接 DMS";
    b.className = "badge " + (m.adapter === "mock" ? "mock" : "live");
  } catch {}
  try { NAV = await api("/nav"); } catch (e) { return toast(e.message, true); }
  collectLeaves(NAV);
  window.addEventListener("hashchange", go);
  go();
})();
