// 后端接口。身份：开发阶段用 X-User（顶栏可切换），接入 DSP 登录后由网关/会话提供。
import { lang } from "./i18n.js";
import { reactive } from "vue";

export const session = reactive({ user: localStore("lc_user") || "demo-dsp", role: localStore("lc_role") || "dsp" });

function localStore(k, v) {
  try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch { return null; }
}
export function setUser(u) { session.user = u || "demo-dsp"; localStore("lc_user", session.user); }
export function setRole(r) { session.role = r === "driver" ? "driver" : "dsp"; localStore("lc_role", session.role); }

async function call(method, path, body, params = {}) {
  const qs = new URLSearchParams({ lang: lang.value, ...Object.fromEntries(Object.entries(params).filter(([, v]) => v !== "" && v != null && v !== false)) });
  const res = await fetch(`/api/v1${path}?${qs}`, {
    method,
    headers: { "Content-Type": "application/json", "X-User": session.user, "X-Role": session.role },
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

// 后台（DSP 系统 › 学习中心 › 内容管理）
export const admin = {
  categories: () => call("GET", "/admin/categories"),
  tags: () => call("GET", "/admin/tags"),
  saveCategory: (b, id) => (id ? call("PUT", `/admin/categories/${id}`, b) : call("POST", "/admin/categories", b)),
  deleteCategory: (id) => call("DELETE", `/admin/categories/${id}`),
  saveTag: (b, id) => (id ? call("PUT", `/admin/tags/${id}`, b) : call("POST", "/admin/tags", b)),
  deleteTag: (id) => call("DELETE", `/admin/tags/${id}`),
  courses: (p) => call("GET", "/admin/courses", null, p),
  course: (id) => call("GET", `/admin/courses/${id}`),
  saveCourse: (b, id) => (id ? call("PUT", `/admin/courses/${id}`, b) : call("POST", "/admin/courses", b)),
  publish: (id, published) => call("POST", `/admin/courses/${id}/publish`, { published }),
  deleteCourse: (id) => call("DELETE", `/admin/courses/${id}`),
  uploadInit: (b) => call("POST", "/admin/uploads/init", b),
  uploadDone: (b) => call("POST", "/admin/uploads/complete", b),
  job: (key) => call("GET", "/admin/uploads/job", null, { key }),
};

// 浏览器直传（S3 预签名地址或本地接口），带进度
export function putFile(target, file, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open(target.method || "PUT", target.url);
    Object.entries(target.headers || {}).forEach(([k, v]) => x.setRequestHeader(k, v));
    x.upload.onprogress = (e) => e.lengthComputable && onProgress?.(Math.round((100 * e.loaded) / e.total));
    x.onload = () => (x.status >= 200 && x.status < 300 ? resolve() : reject(new Error(`上传失败 HTTP ${x.status}`)));
    x.onerror = () => reject(new Error("上传失败（网络或 S3 CORS 未配置）"));
    x.send(file);
  });
}
