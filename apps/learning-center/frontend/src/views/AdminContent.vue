<script setup>
// DSP 系统 › 学习中心 › 内容管理（原型图 1）：搜索、分类、类型筛选；上架 / 下架、编辑、删除；分页。
import { computed, onMounted, reactive, ref } from "vue";
import { admin } from "../api.js";
import CourseForm from "../components/CourseForm.vue";

const KIND = { video: "视频", pdf: "PDF", link: "链接" };
const AUD = { all: "全部", dsp: "DSP", driver: "司机" };
const f = reactive({ q: "", category_id: "", kind: "", page: 1, size: 20 });
const data = ref({ total: 0, items: [] }), cats = ref([]), tags = ref([]), err = ref(""), editing = ref(null);
const pages = computed(() => Math.max(1, Math.ceil(data.value.total / f.size)));
const qDraft = ref("");

async function load() {
  err.value = "";
  try { data.value = await admin.courses({ ...f }); } catch (e) { err.value = e.message; }
}
async function refreshMeta() { [cats.value, tags.value] = await Promise.all([admin.categories(), admin.tags()]); }
function search() { f.q = qDraft.value.trim(); f.page = 1; load(); }
function go(p) { f.page = Math.min(Math.max(1, p), pages.value); load(); }
async function toggle(row) {
  try { await admin.publish(row.id, !row.published); load(); } catch (e) { alert(e.message); }
}
async function remove(row) {
  if (!confirm(`删除「${row.title}」？学员端将不再显示（学习记录保留在后台）。`)) return;
  await admin.deleteCourse(row.id); load();
}
const fmt = (iso) => { if (!iso) return "—"; const d = new Date(iso); return isNaN(d) ? iso :
  `${d.getMonth() + 1}/${d.getDate()}/${d.getFullYear()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`; };
function saved() { editing.value = null; load(); }
onMounted(() => { refreshMeta(); load(); });
</script>

<template>
  <div class="page">
    <div class="filterbar card">
      <div class="search"><input v-model="qDraft" placeholder="搜索课程标题" @keyup.enter="search" /><button @click="search" aria-label="搜索">🔍</button></div>
      <select v-model="f.category_id" @change="go(1)"><option value="">全部分类</option>
        <optgroup v-for="top in cats" :key="top.id" :label="top.name">
          <option :value="top.id">{{ top.name }}（全部）</option>
          <option v-for="c in top.children" :key="c.id" :value="c.id">　{{ c.name }}</option></optgroup></select>
      <select v-model="f.kind" @change="go(1)"><option value="">全部类型</option><option value="video">视频</option><option value="pdf">PDF</option><option value="link">链接</option></select>
      <span class="grow" />
      <router-link class="btn" :to="{ name: 'taxonomy' }">分类与标签</router-link>
      <button class="btn primary" @click="editing = 0">＋ 新建课程</button>
    </div>
    <p v-if="err" class="empty">⚠ {{ err }}</p>
    <div v-else class="card tw">
      <table>
        <thead><tr><th>标题</th><th>分类</th><th>类型</th><th>受众</th><th>必学</th><th>上架状态</th><th>创建时间</th><th>更新时间</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="r in data.items" :key="r.id">
            <td class="title">{{ r.title }}
              <small v-if="r.processing === 'transcoding'" class="muted"> · 视频转码中</small>
              <small v-if="r.processing === 'failed'" class="bad"> · 转码失败</small>
              <small class="muted langs">{{ r.langs.map((l) => l.toUpperCase()).join(" / ") }}</small></td>
            <td>{{ r.category_label }}</td>
            <td><span class="pill kind">{{ KIND[r.kind] }}</span></td>
            <td>{{ AUD[r.audience] }}</td>
            <td><span v-if="r.required" class="pill req">必学</span><span v-else class="muted">选学</span></td>
            <td><span class="pill" :class="r.published ? 'done' : 'plain'">{{ r.published ? "上架" : "已下架" }}</span></td>
            <td class="time">{{ fmt(r.created_at) }}</td><td class="time">{{ fmt(r.updated_at) }}</td>
            <td class="ops"><a @click="editing = r.id">编辑</a><a @click="toggle(r)">{{ r.published ? "下架" : "上架" }}</a><a class="bad" @click="remove(r)">删除</a></td>
          </tr>
          <tr v-if="!data.items.length"><td colspan="9" class="empty">暂无课程</td></tr>
        </tbody>
      </table>
      <div class="pager">
        <button @click="go(1)" :disabled="f.page <= 1">«</button><button @click="go(f.page - 1)" :disabled="f.page <= 1">‹</button>
        <span>{{ f.page }} / {{ pages }}</span>
        <button @click="go(f.page + 1)" :disabled="f.page >= pages">›</button><button @click="go(pages)" :disabled="f.page >= pages">»</button>
        <select v-model.number="f.size" @change="go(1)"><option :value="20">20条/页</option><option :value="50">50条/页</option></select>
        <span class="muted">共 {{ data.total }} 条记录</span>
      </div>
    </div>
    <CourseForm v-if="editing !== null" :id="editing || undefined" :categories="cats" :tags="tags" @close="editing = null" @saved="saved" />
  </div>
</template>

<style scoped>
.filterbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; padding: 12px 14px; margin-bottom: 14px; }
.filterbar select, .search input { font: inherit; color: var(--text); background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 7px 10px; }
.search { display: flex; } .search input { border-radius: 8px 0 0 8px; min-width: 220px; }
.search button { border: 1px solid var(--line); border-left: 0; background: var(--panel); border-radius: 0 8px 8px 0; padding: 0 10px; cursor: pointer; }
.tw { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; white-space: nowrap; }
th, td { text-align: left; padding: 11px 10px; border-bottom: 1px solid var(--line); font-size: 13px; }
th { color: var(--muted); font-weight: 600; font-size: 13px; background: var(--soft); }
.title { font-weight: 600; white-space: normal; min-width: 200px; }
.time { font-size: 12px; color: var(--muted); } .langs { display: block; font-weight: 400; font-size: 11px; }
.ops a { color: #2563eb; cursor: pointer; margin-right: 10px; } .ops a.bad, .bad { color: #dc2626; }
.pager { display: flex; gap: 8px; align-items: center; justify-content: flex-end; padding: 12px 14px; flex-wrap: wrap; }
.pager button, .pager select { font: inherit; border: 1px solid var(--line); background: var(--panel); color: var(--text); border-radius: 6px; padding: 3px 9px; cursor: pointer; }
.pager button:disabled { opacity: .4; cursor: default; }
@media (max-width: 640px) { .search input { min-width: 0; } }
</style>
