<script setup>
// 学习记录（图 6）：随时可查每门课的状态、累计时长、完成时间，可重新学习。下载记录按要求不在前台显示。
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { api } from "../api.js";
import { fmtDate, t } from "../i18n.js";
import ProgressCards from "../components/ProgressCards.vue";

const router = useRouter();
const rows = ref([]), summary = ref(null), err = ref("");
async function load() {
  try { [rows.value, summary.value] = await Promise.all([api.records(), api.summary()]); } catch (e) { err.value = e.message; }
}
async function restart(r) {
  if (!confirm(t("restartConfirm"))) return;
  await api.event(r.id, { type: "restart" });
  router.push({ name: "course", params: { id: r.id } });
}
onMounted(load);
</script>

<template>
  <div class="page">
    <div class="head">
      <div class="tabs"><span class="tab on">{{ t("tabProgress") }}</span>
        <router-link class="back" :to="{ name: 'knowledge' }">← {{ t("back") }}</router-link></div>
      <ProgressCards :summary="summary" :as-link="false" />
    </div>
    <p v-if="err" class="empty">⚠ {{ err }}</p>
    <div v-else class="card tw">
      <table>
        <thead><tr>
          <th>{{ t("content") }}</th><th>{{ t("type") }}</th><th>{{ t("version") }}</th><th>{{ t("required_") }}</th>
          <th>{{ t("status") }}</th><th>{{ t("duration") }}</th><th>{{ t("completedAt") }}</th><th></th>
        </tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id">
            <td><router-link :to="{ name: 'course', params: { id: r.id } }">{{ r.title }}</router-link></td>
            <td>{{ r.kind_label }}</td><td>{{ r.version }}</td>
            <td><span v-if="r.required" class="pill plain">{{ t("required_") }}</span><span v-else class="muted">—</span></td>
            <td><span class="pill" :class="r.status">{{ t("st_" + r.status) }}</span></td>
            <td>{{ t("minutes", r.minutes) }}</td>
            <td>{{ r.status === "done" ? fmtDate(r.completed_at) : "—" }}</td>
            <td><button v-if="r.status !== 'todo'" class="btn sm" @click="restart(r)">↻ {{ t("restart") }}</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; margin-bottom: 16px; }
.tabs { display: flex; gap: 18px; align-items: center; }
.tab { padding: 8px 2px; border-bottom: 2px solid var(--brand); color: var(--brand); font-weight: 600; }
.back { color: var(--muted); text-decoration: none; } .back:hover { color: var(--brand); }
.tw { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; white-space: nowrap; }
th, td { text-align: left; padding: 12px 16px; border-bottom: 1px solid var(--line); }
th { background: var(--brand-soft); color: var(--muted); font-weight: 600; font-size: 13px; }
td a { text-decoration: none; } td a:hover { color: var(--brand); }
.btn.sm { padding: 4px 10px; font-size: 12px; }
</style>
