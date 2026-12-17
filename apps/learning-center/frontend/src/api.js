// 后端接口。身份：开发阶段用 X-User（顶栏可切换），接入 DSP 登录后由网关/会话提供。
import { lang } from "./i18n.js";
import { reactive } from "vue";

export const session = reactive({ user: localStore("lc_user") || "demo-dsp" });

function localStore(k, v) {
  try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch { return null; }
}
export function setUser(u) { session.user = u || "demo-dsp"; localStore("lc_user", session.user); }

async function call(method, path, body, params = {}) {
  const qs = new URLSearchParams({ lang: lang.value, ...Object.fromEntries(Object.entries(params).filter(([, v]) => v !== "" && v != null && v !== false)) });
  const res = await fetch(`/api/v1${path}?${qs}`, {
    method,
    headers: { "Content-Type": "application/json", "X-User": session.user },
    body: body ? JSON.stringify(body) : undefined,
    keepalive: method === "POST",           // 关页面时最后一次心跳也能发出去
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

export const api = {
  meta: () => call("GET", "/meta"),
  courses: (filters) => call("GET", "/courses", null, filters),
  course: (id) => call("GET", `/courses/${id}`),
  event: (id, ev) => call("POST", `/courses/${id}/events`, ev),
  summary: () => call("GET", "/progress/summary"),
  records: () => call("GET", "/records"),
  download: (id) => call("POST", `/courses/${id}/download`),
};
