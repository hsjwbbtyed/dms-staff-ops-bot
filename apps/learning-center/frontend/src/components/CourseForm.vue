<script setup>
// 新建 / 编辑课程（右侧抽屉，对应原型「新建课程」）。中文必填，英文 / 西语可选（西语可标记机翻）。
import { computed, onMounted, reactive, ref } from "vue";
import { admin } from "../api.js";
import FileUpload from "./FileUpload.vue";

const props = defineProps({ id: Number, categories: Array, tags: Array });
const emit = defineEmits(["close", "saved"]);
const LANGS = [["zh", "中文"], ["en", "English"], ["es", "Español"]];
const blankTr = () => ({ title: "", summary: "", source: "", file: null, external_url: "", machine_translated: false });
const f = reactive({ category_id: "", kind: "video", sort: 0, required: false, downloadable: false, is_new: false,
                     audience: "all", version: "v1", est_minutes: 0, cover: null, tag_ids: [],
                     i18n: { zh: blankTr(), en: blankTr(), es: { ...blankTr(), machine_translated: true } } });
const tab = ref("zh"), err = ref(""), saving = ref(false), loading = ref(!!props.id);
const tr = computed(() => f.i18n[tab.value]);
const accept = computed(() => (f.kind === "pdf" ? ".pdf,application/pdf" : "video/*,.mp4,.mov,.m4v,.webm,.mkv"));
const fileHint = computed(() => (f.kind === "pdf"
  ? "图文只支持 PDF，PPT / Word 请先导出 PDF；上限 300 MB"
  : "mp4 / mov / webm 等，上限 5 GB；上传后自动切成分片，学员无需等整段加载"));

onMounted(async () => {
  if (!props.id) return;
  const c = await admin.course(props.id);
  Object.assign(f, { category_id: c.category_id, kind: c.kind, sort: c.sort, required: c.required, downloadable: c.downloadable,
                     is_new: c.is_new, audience: c.audience, version: c.version, est_minutes: c.est_minutes, tag_ids: c.tag_ids,
                     cover: c.cover_key ? { key: c.cover_key, url: c.cover_url } : null });
  for (const [lg] of LANGS) {
    const x = c.i18n[lg];
    if (!x) continue;
    f.i18n[lg] = { title: x.title, summary: x.summary || "", source: x.source || "", external_url: x.external_url || "",
                   machine_translated: !!x.machine_translated,
                   file: x.asset_key ? { key: x.asset_key, url: x.asset_url, pages: x.pages, duration_s: x.duration_s, processing: x.processing } : null };
  }
  loading.value = false;
});

function toggleTag(id) { f.tag_ids = f.tag_ids.includes(id) ? f.tag_ids.filter((x) => x !== id) : [...f.tag_ids, id]; }

async function save() {
  err.value = "";
  const zh = f.i18n.zh;
  if (!zh.title.trim()) { tab.value = "zh"; return (err.value = "请填写中文标题"); }
  if (!f.category_id) return (err.value = "请选择分类");
  if (f.kind === "link" ? !zh.external_url : !zh.file) { tab.value = "zh"; return (err.value = f.kind === "link" ? "请填写链接地址" : "请上传资料文件"); }
  const i18n = {};
  for (const [lg] of LANGS) {
    const x = f.i18n[lg];
    if (!x.title.trim()) continue;
    i18n[lg] = { title: x.title, summary: x.summary, source: x.source, machine_translated: x.machine_translated,
                 asset_key: x.file?.key || null, pages: x.file?.pages || null, duration_s: x.file?.duration_s || null,
                 external_url: f.kind === "link" ? x.external_url : null };
  }
  const body = { category_id: Number(f.category_id), kind: f.kind, sort: Number(f.sort) || 0, required: f.required,
                 downloadable: f.downloadable, is_new: f.is_new, audience: f.audience, version: f.version || "v1",
                 est_minutes: Number(f.est_minutes) || 0, cover_key: f.cover?.key || null, tag_ids: f.tag_ids, i18n };
  saving.value = true;
  try { await admin.saveCourse(body, props.id); emit("saved"); } catch (e) { err.value = e.message; }
  saving.value = false;
}
</script>

<template>
  <div class="overlay" @click.self="emit('close')">
    <aside class="drawer" role="dialog" aria-label="课程">
      <header><button class="x" @click="emit('close')" aria-label="关闭">✕</button><h3>{{ id ? "编辑课程" : "新建课程" }}</h3></header>
      <p v-if="loading" class="muted body">加载中…</p>
      <div v-else class="body">
        <div class="tabs" role="tablist">
          <button v-for="[k, n] in LANGS" :key="k" type="button" :class="{ on: tab === k }" @click="tab = k">
            {{ n }}<span v-if="k === 'zh'" class="req" /><i v-if="f.i18n[k].title" class="dot" />
          </button>
        </div>
        <label class="fld"><span class="lbl req">标题</span>
          <div class="cnt"><input v-model="tr.title" maxlength="100" :placeholder="tab === 'zh' ? '必填' : '不填 = 不提供该语言'" /><em>{{ tr.title.length }} / 100</em></div></label>
        <div class="two">
          <label class="fld"><span class="lbl req">分类</span>
            <select v-model="f.category_id"><option value="" disabled>请选择</option>
              <optgroup v-for="top in categories" :key="top.id" :label="top.name">
                <option v-for="c in top.children" :key="c.id" :value="c.id">{{ c.name }}</option>
                <option v-if="!top.children.length" :value="top.id">{{ top.name }}</option>
              </optgroup></select></label>
          <label class="fld"><span class="lbl req">类型</span>
            <select v-model="f.kind" :disabled="!!id"><option value="video">视频</option><option value="pdf">PDF</option><option value="link">链接</option></select></label>
        </div>
        <div class="two">
          <label class="fld"><span class="lbl req">展示顺序</span><input type="number" v-model="f.sort" min="0" /></label>
          <label class="fld"><span class="lbl">受众</span>
            <select v-model="f.audience"><option value="all">全部（DSP + 司机）</option><option value="dsp">DSP（车队管理者）</option><option value="driver">司机</option></select></label>
        </div>
        <div class="fld"><span class="lbl">属性</span>
          <div class="checks"><label><input type="checkbox" v-model="f.required" /> 必学</label>
            <label><input type="checkbox" v-model="f.downloadable" :disabled="f.kind === 'link'" /> 可下载</label>
            <label><input type="checkbox" v-model="f.is_new" /> NEW</label></div></div>
        <div class="fld"><span class="lbl">标签</span>
          <div class="chips"><button v-for="g in tags" :key="g.id" type="button" class="chip" :class="{ on: f.tag_ids.includes(g.id) }"
                                     @click="toggleTag(g.id)">#{{ g.name }}</button></div></div>
        <label class="fld"><span class="lbl">简介</span>
          <div class="cnt"><textarea v-model="tr.summary" maxlength="200" rows="3" /><em>{{ tr.summary.length }} / 200</em></div></label>
        <label class="fld"><span class="lbl">来源 <small class="muted">（如「外部学习资料 · 美国国税局 IRS」，选填）</small></span><input v-model="tr.source" /></label>
        <div class="two">
          <div class="fld"><span class="lbl">封面图 <span class="info" title="非必填；不传时前台封面位置留空">ⓘ</span></span>
            <FileUpload kind="cover" accept="image/png,image/jpeg,image/webp" label="封面图" v-model="f.cover" /></div>
          <div class="fld" v-if="f.kind !== 'link'"><span class="lbl req">资料文件 <span class="info" :title="fileHint">ⓘ</span><small class="muted">（{{ tab }}）</small></span>
            <FileUpload :key="tab + f.kind" :kind="f.kind" :accept="accept" :label="f.kind === 'pdf' ? '上传 PDF' : '上传视频'" :hint="fileHint" v-model="tr.file" /></div>
          <label class="fld" v-else><span class="lbl req">链接地址</span><input v-model="tr.external_url" placeholder="https://" />
            <small class="muted">外部内容无法统计进度，学员看完后自行点「我已学完」</small></label>
        </div>
        <div class="two">
          <label class="fld"><span class="lbl">版本</span><input v-model="f.version" /></label>
          <label class="fld"><span class="lbl">预计学习时长（分钟）</span><input type="number" v-model="f.est_minutes" min="0" /></label>
        </div>
        <label v-if="tab === 'es'" class="checks"><input type="checkbox" v-model="tr.machine_translated" /> 西语为机器翻译（前台会提示）</label>
        <p v-if="err" class="err">⚠ {{ err }}</p>
      </div>
      <footer><button class="btn" @click="emit('close')">取 消</button><button class="btn primary" :disabled="saving || loading" @click="save">保 存</button></footer>
    </aside>
  </div>
</template>

<style scoped>
.overlay { position: fixed; inset: 0; background: rgba(0,0,0,.4); z-index: 30; display: flex; justify-content: flex-end; }
.drawer { width: min(860px, 100%); height: 100%; background: var(--panel); display: flex; flex-direction: column; }
header { display: flex; align-items: center; gap: 12px; padding: 16px 20px; border-bottom: 1px solid var(--line); }
header h3 { margin: 0; } .x { border: 0; background: none; font-size: 18px; cursor: pointer; color: var(--muted); }
.body { flex: 1; overflow-y: auto; padding: 16px 20px; display: grid; gap: 14px; align-content: start; }
footer { display: flex; justify-content: flex-end; gap: 10px; padding: 12px 20px; border-top: 1px solid var(--line); }
.tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--line); }
.tabs button { border: 0; background: none; font: inherit; color: var(--muted); padding: 8px 14px; cursor: pointer; border-bottom: 2px solid transparent; }
.tabs button.on { color: var(--brand); border-bottom-color: var(--brand); font-weight: 600; }
.dot { display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: #10b981; margin-left: 5px; vertical-align: middle; }
.fld { display: grid; gap: 6px; } .lbl { font-size: 13px; color: var(--muted); }
.req::after { content: " *"; color: #dc2626; }
.tabs .req::after { content: "*"; }
input:not([type=checkbox]), select, textarea { font: inherit; color: var(--text); background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; width: 100%; }
input:focus, select:focus, textarea:focus { outline: 2px solid color-mix(in srgb, var(--brand) 35%, transparent); border-color: var(--brand); }
.cnt { position: relative; } .cnt em { position: absolute; right: 10px; bottom: 8px; font-style: normal; font-size: 12px; color: var(--muted); }
.cnt input { padding-right: 70px; } .cnt textarea { padding-bottom: 24px; resize: vertical; }
.two { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
.checks { display: flex; gap: 18px; flex-wrap: wrap; } .checks label { display: inline-flex; gap: 6px; align-items: center; }
.chips { display: flex; gap: 6px; flex-wrap: wrap; } .info { cursor: help; }
.err { color: #dc2626; margin: 0; }
@media (max-width: 640px) { .two { grid-template-columns: 1fr; } }
</style>
