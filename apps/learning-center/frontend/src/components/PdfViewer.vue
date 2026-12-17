<script setup>
// 图文（PDF）：逐页渲染，每看一页上报一次；所有页都看过 → 已完成。可见时每 15 秒计一次学习时长。
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { api } from "../api.js";
import { t } from "../i18n.js";
import { useVisibleInterval } from "../composables/useInterval.js";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
const props = defineProps({ courseId: Number, media: Object, seen: { type: String, default: "" } });
const emit = defineEmits(["state"]);
const canvas = ref(null), box = ref(null);
const doc = shallowRef(null), page = ref(1), pages = ref(0), loading = ref(true), error = ref("");
const seenSet = ref(new Set(props.seen ? props.seen.split(",").map(Number) : []));
let task = null;

async function render() {
  if (!doc.value) return;
  const p = await doc.value.getPage(page.value);
  const width = Math.min(box.value.clientWidth, 900);
  const vp1 = p.getViewport({ scale: 1 });
  const scale = width / vp1.width, ratio = window.devicePixelRatio || 1;
  const vp = p.getViewport({ scale: scale * ratio });
  const c = canvas.value;
  c.width = vp.width; c.height = vp.height; c.style.width = `${vp.width / ratio}px`;
  task?.cancel();
  task = p.render({ canvasContext: c.getContext("2d"), viewport: vp });
  await task.promise.catch(() => {});
  if (!seenSet.value.has(page.value)) {
    seenSet.value = new Set([...seenSet.value, page.value]);
    try { emit("state", await api.event(props.courseId, { type: "pdf_page", page: page.value, pages: pages.value })); } catch {}
  }
}
function go(d) { const n = page.value + d; if (n >= 1 && n <= pages.value) { page.value = n; render(); } }
const timer = useVisibleInterval(async (delta) => {
  try { emit("state", await api.event(props.courseId, { type: "heartbeat", delta_s: delta })); } catch {}
});
onMounted(async () => {
  try {
    doc.value = await pdfjs.getDocument({
      url: props.media.pdf_url,                     // 支持 Range，按需取页
      cMapUrl: "/pdfjs/cmaps/", cMapPacked: true,   // 未嵌入的中文字体需要 CMap
      standardFontDataUrl: "/pdfjs/standard_fonts/",
    }).promise;
    pages.value = doc.value.numPages;
    loading.value = false;
    await nextTick(); await render(); timer.start();
  } catch (e) { error.value = String(e.message || e); loading.value = false; }
});
onBeforeUnmount(() => { task?.cancel(); doc.value?.destroy(); });
</script>

<template>
  <div class="pdf" ref="box">
    <div class="pdf-bar">
      <button class="btn" :disabled="page <= 1" @click="go(-1)">‹ {{ t("prev") }}</button>
      <span>{{ t("pageOf", page, pages || "…") }}</span>
      <button class="btn" :disabled="page >= pages" @click="go(1)">{{ t("next") }} ›</button>
      <span class="grow" />
      <span class="muted small">{{ t("progress") }} {{ seenSet.size }}/{{ pages || "…" }}</span>
      <div class="bar seen"><i :style="{ width: pages ? (100 * seenSet.size / pages) + '%' : 0 }" /></div>
    </div>
    <p v-if="loading" class="muted">{{ t("loading") }}</p>
    <p v-if="error" class="muted">⚠ {{ error }}</p>
    <div class="pdf-page"><canvas ref="canvas" /></div>
  </div>
</template>

<style scoped>
.pdf-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.pdf-page { display: flex; justify-content: center; background: var(--soft); border-radius: 10px; padding: 12px; overflow: auto; }
.pdf-page canvas { max-width: 100%; box-shadow: var(--shadow); background: #fff; }
.seen { width: 120px; } .small { font-size: 12px; }
</style>
