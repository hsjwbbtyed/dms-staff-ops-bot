<script setup>
// 知识库（图 1~4）：分类 tab、标签、学习状态筛选（待学习 / 学习中 / 已完成）、仅必学、搜索；点卡片进入左右分栏详情。
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api } from "../api.js";
import { t } from "../i18n.js";
import ProgressCards from "../components/ProgressCards.vue";
import CourseCard from "../components/CourseCard.vue";
import CourseDetail from "../components/CourseDetail.vue";

const route = useRoute(), router = useRouter();
const meta = ref(null), items = ref([]), summary = ref(null), loading = ref(true), err = ref("");
const f = reactive({ category: route.query.category || "", tag: route.query.tag || "", status: route.query.status || "",
                     q: route.query.q || "", required_only: route.query.required_only === "1" });
const qDraft = ref(f.q);
// 选中大类时显示它的子类，可再细分
const activeTop = computed(() => (meta.value?.categories || []).find((c) => c.code === f.category || c.children.some((x) => x.code === f.category)));
const selected = computed(() => (route.params.id ? Number(route.params.id) : null));

async function load() {
  loading.value = true; err.value = "";
  try {
    [items.value, summary.value] = await Promise.all([api.courses({ ...f, required_only: f.required_only }), api.summary()]);
  } catch (e) { err.value = e.message; }
  loading.value = false;
}
function setF(k, v) { f[k] = v; }
watch(f, () => {
  router.replace({ query: Object.fromEntries(Object.entries({ ...f, required_only: f.required_only ? "1" : "" }).filter(([, v]) => v)), params: route.params });
  load();
});
function open(id) { router.push({ name: "course", params: { id }, query: route.query }); }
function close() { router.push({ name: "knowledge", query: route.query }); }
async function onState(s) {
  const it = items.value.find((x) => x.id === s.id);
  if (it) Object.assign(it, { status: s.status, progress: s.progress, minutes: Math.round(s.seconds / 60), last_at: s.last_at });
  summary.value = await api.summary().catch(() => summary.value);
}
onMounted(async () => { meta.value = await api.meta().catch((e) => { err.value = e.message; }); load(); });
</script>

<template>
  <div class="page kb">
    <div class="head">
      <div class="cats" role="tablist">
        <button class="cat" :class="{ on: !f.category }" @click="setF('category', '')">{{ t("all") }}</button>
        <button v-for="c in meta?.categories || []" :key="c.id" class="cat" :class="{ on: activeTop?.code === c.code }"
                @click="setF('category', c.code)">{{ c.name }}</button>
      </div>
      <ProgressCards :summary="summary" />
    </div>

    <div class="filters card">
      <div v-if="activeTop?.children.length" class="row">
        <div class="chips">
          <button class="chip" :class="{ on: f.category === activeTop.code }" @click="setF('category', activeTop.code)">{{ t("all") }}{{ activeTop.name }}</button>
          <button v-for="c in activeTop.children" :key="c.id" class="chip" :class="{ on: f.category === c.code }" @click="setF('category', c.code)">{{ c.name }}</button>
        </div>
      </div>
      <div class="row">
        <div class="chips">
          <button class="chip" :class="{ on: !f.tag }" @click="setF('tag', '')">{{ t("allTags") }}</button>
          <button v-for="g in meta?.tags || []" :key="g.id" class="chip" :class="{ on: f.tag === g.code }"
                  @click="setF('tag', f.tag === g.code ? '' : g.code)">#{{ g.name }}</button>
        </div>
        <input class="search" v-model="qDraft" :placeholder="t('search')" @keyup.enter="setF('q', qDraft.trim())" />
      </div>
      <div class="row">
        <div class="chips">
          <button class="chip" :class="{ on: !f.status }" @click="setF('status', '')">{{ t("all") }}</button>
          <button v-for="s in ['todo', 'in_progress', 'done']" :key="s" class="chip" :class="{ on: f.status === s }"
                  @click="setF('status', s)">{{ t("st_" + s) }}</button>
        </div>
        <label class="toggle"><span>{{ t("requiredOnly") }}</span>
          <input type="checkbox" :checked="f.required_only" @change="setF('required_only', $event.target.checked)" /><i /></label>
      </div>
    </div>

    <p v-if="err" class="empty">⚠ {{ err }}</p>
    <div v-else-if="selected" class="split">
      <div class="list">
        <div class="muted small">{{ t("all") }} · {{ items.length }}</div>
        <CourseCard v-for="it in items" :key="it.id" :item="it" compact :active="it.id === selected" @click="open(it.id)" />
      </div>
      <CourseDetail :id="selected" @state="onState" @close="close" />
    </div>
    <template v-else>
      <p v-if="!loading && !items.length" class="empty">{{ t("empty") }}</p>
      <div class="grid">
        <CourseCard v-for="it in items" :key="it.id" :item="it" @click="open(it.id)" />
      </div>
    </template>
  </div>
</template>

<style scoped>
.head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; margin-bottom: 14px; }
.cats { display: flex; gap: 4px; flex-wrap: wrap; }
.cat { border: 0; background: none; font: inherit; color: var(--text); padding: 8px 12px; cursor: pointer; border-bottom: 2px solid transparent; }
.cat:hover { color: var(--brand); } .cat.on { color: var(--brand); border-bottom-color: var(--brand); font-weight: 600; }
.filters { padding: 14px 16px; display: grid; gap: 12px; margin-bottom: 16px; }
.row { display: flex; gap: 12px; justify-content: space-between; align-items: center; flex-wrap: wrap; }
.chips { display: flex; gap: 6px; flex-wrap: wrap; }
.search { font: inherit; color: var(--text); background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 6px 12px; min-width: 240px; }
.toggle { display: inline-flex; align-items: center; gap: 8px; cursor: pointer; position: relative; }
.toggle input { position: absolute; opacity: 0; }
.toggle i { width: 36px; height: 20px; border-radius: 10px; background: var(--line); position: relative; transition: background .15s; }
.toggle i::after { content: ""; position: absolute; left: 2px; top: 2px; width: 16px; height: 16px; border-radius: 50%; background: #fff; transition: left .15s; }
.toggle input:checked + i { background: var(--brand); } .toggle input:checked + i::after { left: 18px; }
.toggle input:focus-visible + i { outline: 2px solid var(--brand); outline-offset: 2px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 16px; }
.split { display: grid; grid-template-columns: minmax(280px, 360px) 1fr; gap: 16px; align-items: start; }
.list { display: grid; gap: 10px; max-height: calc(100vh - 230px); overflow-y: auto; padding-right: 4px; position: sticky; top: 72px; }
.small { font-size: 12px; }
@media (max-width: 860px) {
  .split { grid-template-columns: 1fr; } .list { position: static; max-height: 260px; order: 2; }
  .search { min-width: 0; width: 100%; }
}
</style>
