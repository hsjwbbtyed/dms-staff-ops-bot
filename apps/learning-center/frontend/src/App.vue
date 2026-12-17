<script setup>
import { computed, ref, watchEffect } from "vue";
import { useRoute } from "vue-router";
import { lang, setLang, LANG_NAMES, t } from "./i18n.js";
import { session, setRole, setUser } from "./api.js";

const route = useRoute();
watchEffect(() => {
  document.documentElement.lang = lang.value === "zh" ? "zh-CN" : lang.value;
  document.title = t("learning");
});
const crumb = computed(() => ({ records: t("records"), admin: "内容管理", taxonomy: "分类与标签" })[route.name] || t("knowledge"));
const isAdmin = computed(() => ["admin", "taxonomy"].includes(route.name));
function applyRole(r) { setRole(r); location.reload(); }
const navOpen = ref(false);
const userDraft = ref(session.user);
function applyUser() { setUser(userDraft.value.trim()); location.reload(); }
</script>

<template>
  <div class="shell">
    <aside class="side" :class="{ open: navOpen }">
      <div class="logo"><span class="logo-dot">◆</span><div><b>{{ t("brand") }}</b><small>{{ t("operations") }}</small></div></div>
      <nav>
        <a v-for="n in t('nav')" :key="n" class="nav-item disabled">{{ n }}</a>
        <div class="nav-group">
          <div class="nav-item active-group">{{ t("learning") }}</div>
          <!-- 原「学习记录」入口按要求隐藏；从进度卡片的提示进入 -->
          <router-link class="nav-sub" :to="{ name: 'knowledge' }" @click="navOpen = false">{{ t("knowledge") }}</router-link>
          <router-link class="nav-sub" :to="{ name: 'admin' }" :class="{ 'router-link-active': isAdmin }" @click="navOpen = false">{{ t("manage") }}</router-link>
        </div>
        <a class="nav-item disabled">{{ t("system") }}</a>
      </nav>
    </aside>
    <div class="main">
      <header class="top">
        <button class="hamburger" @click="navOpen = !navOpen" aria-label="menu">☰</button>
        <div class="crumbs"><span class="muted">{{ t("learning") }}</span> › <b>{{ crumb }}</b></div>
        <span class="grow" />
        <div class="language-options" role="group" :aria-label="t('language')">
          <button v-for="(n, k) in LANG_NAMES" :key="k" type="button" :lang="k"
                  :aria-pressed="lang === k" @click="setLang(k)">{{ n }}</button>
        </div>
        <select v-if="!isAdmin" class="lang" :value="session.role" @change="applyRole($event.target.value)" :aria-label="t('role')">
          <option value="dsp">DSP</option><option value="driver">{{ t("driver") }}</option>
        </select>
        <label class="user" :title="t('user')">👤 <input v-model="userDraft" @keyup.enter="applyUser" @blur="applyUser" /></label>
      </header>
      <router-view :key="(isAdmin ? 'admin' : lang) + session.user + session.role" />
    </div>
  </div>
</template>
