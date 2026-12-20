<script setup>
// 上传框：选文件 → init 拿直传地址 → 浏览器直接 PUT（带进度）→ complete 校验。大视频不经过后端。
import { ref } from "vue";
import { admin, putFile } from "../api.js";

const props = defineProps({ kind: String, label: String, accept: String, modelValue: Object, hint: String });
const emit = defineEmits(["update:modelValue"]);
const pct = ref(0), busy = ref(false), err = ref(""), input = ref(null);

async function hints(file) {
  if (props.kind === "video") {                       // 从视频元数据读时长（S3 模式后端拿不到文件）
    return new Promise((res) => {
      const v = document.createElement("video"), url = URL.createObjectURL(file);
      v.preload = "metadata"; v.src = url;
      v.onloadedmetadata = () => { URL.revokeObjectURL(url); res({ duration_s: Math.round(v.duration) || null }); };
      v.onerror = () => res({});
    });
  }
  if (props.kind === "pdf") {
    try {
      const pdfjs = await import("pdfjs-dist");
      const worker = (await import("pdfjs-dist/build/pdf.worker.min.mjs?url")).default;
      pdfjs.GlobalWorkerOptions.workerSrc = worker;
      const doc = await pdfjs.getDocument({ data: await file.arrayBuffer() }).promise;
      return { pages: doc.numPages };
    } catch { return {}; }
  }
  return {};
}

async function pick(e) {
  const file = e.target.files?.[0];
  if (!file) return;
  err.value = ""; busy.value = true; pct.value = 0;
  try {
    const target = await admin.uploadInit({ kind: props.kind, filename: file.name, size: file.size });
    const h = await hints(file);
    await putFile(target, file, (p) => (pct.value = p));
    const done = await admin.uploadDone({ kind: props.kind, key: target.key, ...h });
    emit("update:modelValue", { ...done, name: file.name, size: file.size });
  } catch (x) { err.value = x.message; }
  busy.value = false; input.value.value = "";
}
const mb = (n) => (n / 1024 / 1024).toFixed(1) + " MB";
</script>

<template>
  <div class="up" :class="{ has: modelValue }">
    <label class="drop">
      <input ref="input" type="file" :accept="accept" :disabled="busy" @change="pick" />
      <template v-if="busy"><b>上传中 {{ pct }}%</b><div class="bar"><i :style="{ width: pct + '%' }" /></div></template>
      <template v-else-if="modelValue">
        <img v-if="kind === 'cover' && modelValue.url" :src="modelValue.url" alt="" />
        <span v-else class="file">📄 {{ modelValue.name || modelValue.key?.split("/").pop() }}</span>
        <small class="muted">
          {{ modelValue.size ? mb(modelValue.size) : "" }}
          {{ modelValue.pages ? `· ${modelValue.pages} 页` : "" }}
          {{ modelValue.duration_s ? `· ${modelValue.duration_s < 60 ? modelValue.duration_s + " 秒" : Math.round(modelValue.duration_s / 60) + " 分钟"}` : "" }}
          {{ modelValue.processing === "transcoding" ? "· 正在转成分片格式（可先保存）" : "" }}
          {{ modelValue.processing === "not_transcoded" ? "· S3 模式未自动转码，见说明" : "" }}
          {{ modelValue.processing === "failed" ? "· ⚠ 转码失败，请重新上传" : "" }}
        </small>
        <small class="link">点击更换</small>
      </template>
      <template v-else><span class="ico">⬆</span><span>{{ label }}</span><small v-if="hint" class="muted">{{ hint }}</small></template>
    </label>
    <button v-if="modelValue && !busy && kind === 'cover'" type="button" class="clear" @click="emit('update:modelValue', null)">移除</button>
    <p v-if="err" class="err">⚠ {{ err }}</p>
  </div>
</template>

<style scoped>
.drop { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; min-height: 110px; padding: 14px;
        border: 1px dashed var(--line); border-radius: 10px; background: var(--soft); cursor: pointer; text-align: center; position: relative; }
.drop:hover { border-color: var(--brand); }
.drop input { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
.drop img { max-height: 120px; max-width: 100%; border-radius: 6px; }
.ico { font-size: 20px; color: var(--muted); } .file { font-weight: 600; word-break: break-all; }
.link { color: var(--brand); } .bar { width: 70%; }
.clear { margin-top: 6px; border: 0; background: none; color: var(--muted); cursor: pointer; font: inherit; font-size: 12px; }
.err { color: #dc2626; font-size: 12px; margin: 6px 0 0; }
</style>
