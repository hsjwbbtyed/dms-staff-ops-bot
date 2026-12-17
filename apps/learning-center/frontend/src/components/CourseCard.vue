<script setup>
import { fmtDate, t } from "../i18n.js";
defineProps({ item: Object, compact: Boolean, active: Boolean });
const pad = (n) => String(n).padStart(2, "0");
</script>

<template>
  <button class="cc card" :class="{ compact, active }" type="button">
    <div class="cover">
      <!-- 封面非必填：没传就留空 -->
      <img v-if="item.cover_url" :src="item.cover_url" alt="" />
      <span class="pill kind">{{ item.kind_label }}</span>
      <span class="pill st" :class="item.status">{{ t("st_" + item.status) }}</span>
      <span class="num">{{ pad(item.number) }}</span>
    </div>
    <div class="body">
      <div v-if="!compact" class="src muted">{{ item.source || [item.category?.parent?.name, item.category?.name].filter(Boolean).join(" · ") }}</div>
      <div class="title">{{ item.title }}</div>
      <div v-if="!compact && item.summary" class="sum muted">{{ item.summary }}</div>
      <div class="meta muted" v-if="compact">{{ item.category?.name }} · {{ item.minutes ? t("total", item.minutes, item.est_minutes) : t("about", item.est_minutes) }}</div>
      <div class="tags">
        <span v-if="item.required" class="pill req">{{ t("required_") }}</span>
        <span v-if="item.is_new" class="pill new">{{ t("new_") }}</span>
        <span v-for="g in item.tags" :key="g.id" class="tagtxt">#{{ g.name }}</span>
      </div>
      <div v-if="!compact" class="foot muted">
        <span>{{ item.minutes ? t("total", item.minutes, item.est_minutes) : t("about", item.est_minutes) }}</span>
        <span>{{ item.last_at ? t("recent") + " " + fmtDate(item.last_at) : fmtDate(item.published_at) }}</span>
      </div>
    </div>
  </button>
</template>

<style scoped>
.cc { display: flex; flex-direction: column; text-align: left; padding: 0; overflow: hidden; cursor: pointer; font: inherit; color: inherit; width: 100%; transition: border-color .15s, transform .15s; }
.cc:hover { border-color: var(--brand); }
.cc.active { border-color: var(--brand); background: var(--brand-soft); box-shadow: inset 3px 0 0 var(--brand); }
.cover { position: relative; height: 120px; background: var(--soft); }
.cover img { width: 100%; height: 100%; object-fit: cover; }
.cover .kind { position: absolute; left: 12px; top: 12px; }
.cover .st { position: absolute; right: 12px; top: 12px; }
.num { position: absolute; right: 14px; bottom: 6px; font-size: 34px; font-weight: 300; color: var(--muted); opacity: .55; }
.body { padding: 12px 14px 14px; display: grid; gap: 6px; }
.src { font-size: 12px; } .title { font-weight: 600; font-size: 16px; line-height: 1.35; }
.sum { font-size: 13px; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.foot { display: flex; justify-content: space-between; font-size: 12px; margin-top: 4px; }
.meta { font-size: 12px; }
.compact { flex-direction: row; }
.compact .cover { width: 92px; height: auto; min-height: 96px; flex: none; }
.compact .cover .st { display: none; } .compact .cover .kind { left: 8px; top: 8px; font-size: 11px; }
.compact .num { font-size: 26px; right: 8px; }
.compact .body { flex: 1; } .compact .title { font-size: 14px; }
</style>
