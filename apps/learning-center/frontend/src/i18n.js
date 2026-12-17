// 界面文字三语。课程内容的语言由后端按 lang 返回（缺失时回退到中文/英文）。
import { ref } from "vue";

const saved = (() => { try { return localStorage.getItem("lc_lang"); } catch { return null; } })();
export const lang = ref(["zh", "en", "es"].includes(saved) ? saved : "zh");
export function setLang(l) { lang.value = l; try { localStorage.setItem("lc_lang", l); } catch {} }
export const LANG_NAMES = { zh: "中文", en: "English", es: "Español" };

const M = {
  zh: {
    language: "语言", driver: "司机", role: "学习身份", brand: "DSP 管理系统", operations: "配送服务运营中心", manage: "内容管理",
    st_todo: "待学习", st_in_progress: "学习中", st_done: "已完成",
    learning: "学习中心", knowledge: "知识库", records: "学习记录", all: "全部", allTags: "全部标签",
    search: "输入标题关键词，按回车查询", requiredOnly: "仅必学", overall: "整体学习进度", required: "必学进度",
    remaining: (n) => `${n} 项未完成`, viewRecords: "点击查看学习记录", required_: "必学", new_: "NEW",
    total: (a, b) => `累计 ${a} / ${b} 分钟`, about: (b) => `约 ${b} 分钟`, recent: "最近", published: "发布于",
    collapse: "收起", openExternal: "打开外部内容", targetSite: "目标网站", markDone: "我已学完",
    linkHint: "外部内容无法自动统计进度，看完后请点「我已学完」。", empty: "没有符合条件的内容",
    mt: "本内容的西语版本为机器翻译，仅供参考。", prev: "上一页", next: "下一页", pageOf: (a, b) => `第 ${a} / ${b} 页`,
    progress: "进度", content: "内容", type: "类型", version: "版本", status: "状态", duration: "累计时长",
    completedAt: "完成时间", restart: "重新学习", back: "返回知识库", minutes: (n) => `${n} 分钟`, tabProgress: "学习进度",
    restartConfirm: "将清空该内容的学习进度并重新开始，完成记录会保留在后台。", download: "下载",
    user: "用户", loading: "加载中…", videoNote: "大视频分片加载，无需等整段下载完即可播放。",
    nav: ["首页", "实时看板", "数据驾驶舱", "运营管理", "服务质量", "团队管理", "财务结算"], system: "系统管理",
  },
  en: {
    language: "Language", driver: "Driver", role: "Learner role", brand: "DSP Portal", operations: "Delivery operations", manage: "Manage content",
    st_todo: "To do", st_in_progress: "In progress", st_done: "Completed",
    learning: "Learning Center", knowledge: "Knowledge Base", records: "Learning Records", all: "All", allTags: "All tags",
    search: "Search titles, press Enter", requiredOnly: "Required only", overall: "Overall progress", required: "Required",
    remaining: (n) => `${n} left`, viewRecords: "Click to view your learning records", required_: "Required", new_: "NEW",
    total: (a, b) => `${a} / ${b} min`, about: (b) => `~${b} min`, recent: "Last", published: "Published",
    collapse: "Close", openExternal: "Open external content", targetSite: "Website", markDone: "I've finished",
    linkHint: "Progress on external sites can't be tracked automatically. Click “I've finished” when done.",
    empty: "No matching content", mt: "The Spanish version is machine-translated.", prev: "Previous", next: "Next",
    pageOf: (a, b) => `Page ${a} / ${b}`, progress: "Progress", content: "Content", type: "Type", version: "Version",
    status: "Status", duration: "Time spent", completedAt: "Completed", restart: "Restart", back: "Back to knowledge base",
    minutes: (n) => `${n} min`, tabProgress: "Progress", restartConfirm: "This resets your progress for this item.",
    download: "Download", user: "User", loading: "Loading…", videoNote: "Large videos stream in segments and start right away.",
    nav: ["Home", "Live board", "Data cockpit", "Operations", "Service quality", "Team", "Finance"], system: "Settings",
  },
  es: {
    language: "Idioma", driver: "Conductor", role: "Perfil de usuario", brand: "Portal DSP", operations: "Operaciones de entrega", manage: "Gestionar contenido",
    st_todo: "Pendiente", st_in_progress: "En curso", st_done: "Completado",
    learning: "Centro de aprendizaje", knowledge: "Base de conocimiento", records: "Historial", all: "Todo", allTags: "Todas",
    search: "Buscar por título y pulsar Enter", requiredOnly: "Solo obligatorios", overall: "Progreso general",
    required: "Obligatorios", remaining: (n) => `${n} pendientes`, viewRecords: "Haz clic para ver tu historial",
    required_: "Obligatorio", new_: "NUEVO", total: (a, b) => `${a} / ${b} min`, about: (b) => `~${b} min`,
    recent: "Último", published: "Publicado", collapse: "Cerrar", openExternal: "Abrir contenido externo",
    targetSite: "Sitio", markDone: "Ya terminé", linkHint: "El progreso en sitios externos no se registra automáticamente.",
    empty: "Sin resultados", mt: "La versión en español es una traducción automática.", prev: "Anterior", next: "Siguiente",
    pageOf: (a, b) => `Página ${a} / ${b}`, progress: "Progreso", content: "Contenido", type: "Tipo", version: "Versión",
    status: "Estado", duration: "Tiempo", completedAt: "Completado", restart: "Repetir", back: "Volver",
    minutes: (n) => `${n} min`, tabProgress: "Progreso", restartConfirm: "Se reiniciará tu progreso en este contenido.",
    download: "Descargar", user: "Usuario", loading: "Cargando…", videoNote: "Los videos grandes se cargan por partes.",
    nav: ["Inicio", "Panel", "Datos", "Operaciones", "Calidad", "Equipo", "Finanzas"], system: "Sistema",
  },
};

export function t(key, ...args) {
  const v = (M[lang.value] || M.zh)[key] ?? M.zh[key] ?? key;
  return typeof v === "function" ? v(...args) : v;
}

export function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return `${String(d.getMonth() + 1).padStart(2, "0")}/${String(d.getDate()).padStart(2, "0")}/${d.getFullYear()}`;
}
