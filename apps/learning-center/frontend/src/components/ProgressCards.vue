<script setup>
// 整体 / 必学进度。原「学习记录」菜单入口已隐藏：这里悬停提示，点击进入学习记录。
import { t } from "../i18n.js";
defineProps({ summary: Object, asLink: { type: Boolean, default: true } });
</script>

<template>
  <component :is="asLink ? 'router-link' : 'div'" v-if="summary" :to="asLink ? { name: 'records' } : undefined"
             class="pcards" :class="{ static: !asLink }" :title="asLink ? t('viewRecords') : undefined">
    <div class="pc card">
      <div class="lbl">{{ t("overall") }}</div>
      <div><b>{{ summary.overall.done }}</b> <span class="muted">/ {{ summary.overall.total }} · {{ summary.overall.pct }}%</span></div>
      <div class="bar ok"><i :style="{ width: summary.overall.pct + '%' }" /></div>
    </div>
    <div class="pc card">
      <div class="lbl">{{ t("required") }}</div>
      <div><b>{{ summary.required.done }}</b> <span class="muted">/ {{ summary.required.total }} · {{ t("remaining", summary.required.remaining) }}</span></div>
      <div class="bar warn"><i :style="{ width: summary.required.total ? (100 * summary.required.done / summary.required.total) + '%' : 0 }" /></div>
    </div>
    <span v-if="asLink" class="tip" role="tooltip">{{ t("viewRecords") }} →</span>
  </component>
</template>

<style scoped>
.pcards { position: relative; display: flex; gap: 10px; text-decoration: none; }
.pc { padding: 10px 14px; min-width: 170px; display: grid; gap: 4px; transition: border-color .15s; }
.pcards:not(.static):hover .pc { border-color: var(--brand); }
.lbl { font-size: 12px; color: var(--muted); } b { font-size: 22px; }
.tip { position: absolute; right: 0; top: calc(100% + 6px); background: #1f2329; color: #fff; font-size: 12px; padding: 5px 10px;
       border-radius: 6px; opacity: 0; pointer-events: none; transition: opacity .15s; white-space: nowrap; z-index: 3; }
.pcards:hover .tip, .pcards:focus-visible .tip { opacity: 1; }
@media (max-width: 860px) { .pc { min-width: 0; flex: 1; } }
</style>
