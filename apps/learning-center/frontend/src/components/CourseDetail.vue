<script setup>
import { defineAsyncComponent, onMounted, ref, watch } from "vue";
import { api } from "../api.js";
import { fmtDate, t } from "../i18n.js";
// 播放器按需加载：打开视频 / PDF 时才下载 hls.js / pdf.js
const VideoPlayer = defineAsyncComponent(() => import("./VideoPlayer.vue"));
const PdfViewer = defineAsyncComponent(() => import("./PdfViewer.vue"));

const props = defineProps({ id: Number });
const emit = defineEmits(["state", "close"]);
const d = ref(null), err = ref("");

async function load() {
  d.value = null; err.value = "";
  try {
    d.value = await api.course(props.id);
    onState(await api.event(props.id, { type: "open" }));            // 打开即「学习中」
  } catch (e) { err.value = e.message; }
}
function onState(s) {
  if (!d.value || !s) return;
  Object.assign(d.value, { status: s.status, progress: s.progress, minutes: Math.round(s.seconds / 60) });
  emit("state", { id: props.id, ...s });
}
async function openExternal() {
  window.open(d.value.media.external_url, "_blank", "noopener");
  onState(await api.event(props.id, { type: "link_open" }));
}
async function markDone() { onState(await api.event(props.id, { type: "mark_done" })); }
async function download() { const r = await api.download(props.id); window.open(r.url, "_blank", "noopener"); }
onMounted(load);
watch(() => props.id, load);
</script>

<template>
  <section class="detail card">
    <p v-if="err" class="empty">⚠ {{ err }}</p>
    <p v-else-if="!d" class="empty">{{ t("loading") }}</p>
    <template v-else>
      <header class="dh">
        <div>
          <h2>{{ d.title }}</h2>
          <p v-if="d.summary" class="muted">{{ d.summary }}</p>
          <div class="chips">
            <span class="pill plain">{{ d.kind_label }}</span><span class="pill plain">{{ d.version }}</span>
            <span class="pill" :class="d.status">{{ t("st_" + d.status) }}</span>
            <span class="muted small">{{ t("published") }} {{ fmtDate(d.published_at) }}</span>
          </div>
        </div>
        <button class="btn" @click="emit('close')">✕ {{ t("collapse") }}</button>
      </header>
      <p v-if="d.machine_translated && d.lang_used === 'es'" class="notice">{{ t("mt") }}</p>

      <VideoPlayer v-if="d.kind === 'video'" :key="'v' + d.id" :course-id="d.id" :media="d.media" @state="onState" />
      <PdfViewer v-else-if="d.kind === 'pdf'" :key="'p' + d.id" :course-id="d.id" :media="d.media" :seen="d.resume?.pages_seen || ''" @state="onState" />
      <div v-else class="ext">
        <div class="ext-ico">↗</div>
        <div class="muted small">{{ d.source }}</div>
        <h3>{{ d.title }}</h3>
        <p class="muted">{{ d.summary }}</p>
        <p class="muted small">{{ t("targetSite") }}：{{ d.media.site }}</p>
        <div class="row">
          <button class="btn primary" @click="openExternal">{{ t("openExternal") }} ↗</button>
          <button class="btn" :disabled="d.status === 'done'" @click="markDone">✓ {{ t("markDone") }}</button>
        </div>
        <p class="muted small">{{ t("linkHint") }}</p>
      </div>

      <footer class="df">
        <span class="tagtxt">{{ d.category?.name }}</span>
        <span v-for="g in d.tags" :key="g.id" class="tagtxt">#{{ g.name }}</span>
        <span class="grow" />
        <button v-if="d.kind === 'pdf'" class="btn" @click="download">⤓ {{ t("download") }}</button>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.detail { padding: 20px; display: grid; gap: 16px; align-content: start; }
.dh { display: flex; gap: 12px; justify-content: space-between; align-items: flex-start; }
h2 { margin: 0 0 6px; font-size: 20px; } h3 { margin: 4px 0; }
.chips { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; } .small { font-size: 12px; }
.ext { border: 1px solid var(--line); border-radius: 12px; padding: 20px; display: grid; gap: 8px; }
.ext-ico { width: 44px; height: 44px; border-radius: 10px; background: var(--brand-soft); color: var(--brand); display: grid; place-items: center; font-size: 22px; }
.row { display: flex; gap: 10px; flex-wrap: wrap; }
.df { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; border-top: 1px solid var(--line); padding-top: 12px; }
.notice { margin: 0; padding: 8px 12px; border-radius: 8px; background: var(--warn-soft); color: var(--warn); font-size: 13px; }
</style>
