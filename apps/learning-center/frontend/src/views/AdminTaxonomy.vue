<script setup>
// 分类（大类 → 子类，两级）与标签：后台自定义，可新增、改名（三语）、停用、删除。
import { onMounted, ref } from "vue";
import { admin } from "../api.js";

const cats = ref([]), tags = ref([]), err = ref(""), edit = ref(null);   // edit: {type, id?, parent_id?, code, zh, en, es, sort, active}

async function load() { [cats.value, tags.value] = await Promise.all([admin.categories(), admin.tags()]); }
function open(type, item = null, parent_id = null) {
  edit.value = { type, id: item?.id, parent_id: item ? item.parent_id : parent_id, code: item?.code || "",
                 zh: item?.names?.zh || "", en: item?.names?.en || "", es: item?.names?.es || "",
                 sort: item?.sort ?? 0, active: item ? item.active : true };
}
async function save() {
  const e = edit.value; err.value = "";
  const body = { code: e.code.trim() || `c${Date.now().toString(36)}`, names: { zh: e.zh, en: e.en, es: e.es }, sort: Number(e.sort) || 0,
                 active: e.active, parent_id: e.type === "cat" ? e.parent_id : undefined };
  try { e.type === "cat" ? await admin.saveCategory(body, e.id) : await admin.saveTag(body, e.id); edit.value = null; load(); }
  catch (x) { err.value = x.message; }
}
async function del(type, item) {
  if (!confirm(`删除「${item.name}」？`)) return;
  try { type === "cat" ? await admin.deleteCategory(item.id) : await admin.deleteTag(item.id); load(); } catch (x) { alert(x.message); }
}
onMounted(load);
</script>

<template>
  <div class="page">
    <div class="head"><router-link :to="{ name: 'admin' }" class="muted back">← 返回内容管理</router-link></div>
    <div class="cols">
      <section class="card box">
        <div class="bh"><h3>分类（大类 → 子类）</h3><button class="btn primary" @click="open('cat')">＋ 大类</button></div>
        <div v-for="top in cats" :key="top.id" class="top">
          <div class="row"><b :class="{ off: !top.active }">{{ top.name }}</b><small class="muted">{{ top.code }}</small><span class="grow" />
            <a @click="open('cat', null, top.id)">＋ 子类</a><a @click="open('cat', top)">编辑</a><a class="bad" @click="del('cat', top)">删除</a></div>
          <div v-for="c in top.children" :key="c.id" class="row sub"><span :class="{ off: !c.active }">{{ c.name }}</span><small class="muted">{{ c.code }}</small><span class="grow" />
            <a @click="open('cat', c)">编辑</a><a class="bad" @click="del('cat', c)">删除</a></div>
        </div>
      </section>
      <section class="card box">
        <div class="bh"><h3>标签</h3><button class="btn primary" @click="open('tag')">＋ 标签</button></div>
        <div class="tagwrap"><span v-for="g in tags" :key="g.id" class="tg" :class="{ off: !g.active }">#{{ g.name }}
          <a @click="open('tag', g)">✎</a><a class="bad" @click="del('tag', g)">✕</a></span></div>
      </section>
    </div>
    <div v-if="edit" class="overlay" @click.self="edit = null">
      <div class="card dlg">
        <h3>{{ edit.id ? "编辑" : "新增" }}{{ edit.type === "cat" ? (edit.parent_id ? "子类" : "大类") : "标签" }}</h3>
        <label>中文名 *<input v-model="edit.zh" /></label><label>English<input v-model="edit.en" /></label><label>Español<input v-model="edit.es" /></label>
        <label>编码（英文，唯一；留空自动生成）<input v-model="edit.code" :disabled="!!edit.id" /></label>
        <label>排序<input type="number" v-model="edit.sort" /></label>
        <label class="ck"><input type="checkbox" v-model="edit.active" /> 启用（停用后学员端不显示）</label>
        <p v-if="err" class="bad">⚠ {{ err }}</p>
        <div class="acts"><button class="btn" @click="edit = null">取消</button><button class="btn primary" :disabled="!edit.zh.trim()" @click="save">保存</button></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.head { margin-bottom: 12px; } .back { text-decoration: none; }
.cols { display: grid; grid-template-columns: 1.2fr 1fr; gap: 16px; align-items: start; }
.box { padding: 16px; } .bh { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; } h3 { margin: 0; }
.top { border-top: 1px solid var(--line); padding: 6px 0; }
.row { display: flex; gap: 10px; align-items: center; padding: 6px 4px; } .row.sub { padding-left: 22px; }
.row a, .tg a { color: #2563eb; cursor: pointer; font-size: 13px; } .bad, .row a.bad, .tg a.bad { color: #dc2626; }
.off { color: var(--muted); text-decoration: line-through; }
.tagwrap { display: flex; flex-wrap: wrap; gap: 8px; } .tg { border: 1px solid var(--line); border-radius: 6px; padding: 4px 8px; display: inline-flex; gap: 6px; }
.overlay { position: fixed; inset: 0; background: rgba(0,0,0,.4); display: grid; place-items: center; z-index: 30; padding: 16px; }
.dlg { width: min(420px, 100%); padding: 18px; display: grid; gap: 10px; }
.dlg label { display: grid; gap: 4px; font-size: 13px; color: var(--muted); } .dlg .ck { display: flex; gap: 6px; align-items: center; }
.dlg input:not([type=checkbox]) { font: inherit; color: var(--text); background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 7px 10px; }
.acts { display: flex; justify-content: flex-end; gap: 8px; }
@media (max-width: 860px) { .cols { grid-template-columns: 1fr; } }
</style>
