<script setup>
// 大视频：HLS 分片（hls.js；Safari 原生支持）或 faststart MP4（浏览器按 Range 边下边播），都不需要整段下载完才播放。
// 进度：只统计真正连续播放过的 10 秒段（拖进度条跳过的不算），每 15 秒上报一次。
import { onBeforeUnmount, onMounted, ref } from "vue";
import Hls from "hls.js";
import { api } from "../api.js";
import { t } from "../i18n.js";
import { useVisibleInterval } from "../composables/useInterval.js";

const props = defineProps({ courseId: Number, media: Object });
const emit = defineEmits(["state"]);
const video = ref(null);
const error = ref("");
const BUCKET = 10;
// Keep a one-use playhead only when toggling languages inside this course.
const switchKey = "lc:position:" + props.courseId;
let hls = null, pending = new Set(), played = 0, lastT = null;

function onTime() {
  const v = video.value, now = v.currentTime;
  if (!v.paused && lastT !== null && now - lastT > 0 && now - lastT < 2) {   // 连续播放（不是拖动）
    played += now - lastT;
    pending.add(Math.floor(now / BUCKET));
  }
  lastT = now;
}
async function send() {
  if (!pending.size && played < 1) return;
  const buckets = [...pending], delta = Math.round(played);
  pending = new Set(); played = 0;
  try { emit("state", await api.event(props.courseId, { type: "video_progress", buckets, delta_s: delta, duration_s: Math.round(video.value?.duration || 0) || undefined })); }
  catch (e) { buckets.forEach((b) => pending.add(b)); }
}
const timer = useVisibleInterval(() => send(), 15000);

onMounted(() => {
  const v = video.value, src = props.media.hls_url || props.media.mp4_url;
  if (!src) { error.value = "no video"; return; }
  if (props.media.hls_url && !v.canPlayType("application/vnd.apple.mpegurl") && Hls.isSupported()) {
    hls = new Hls({ maxBufferLength: 30 });                      // 只预取约 30 秒，不会把整段视频拉下来
    hls.on(Hls.Events.ERROR, (_, d) => { if (d.fatal) error.value = d.details; });
    hls.loadSource(src); hls.attachMedia(v);
  } else {
    v.src = src;
  }
  try {
    const pos = JSON.parse(sessionStorage.getItem(switchKey) || "null");
    sessionStorage.removeItem(switchKey);
    if (pos && pos.lang !== props.media.lang && pos.path === location.pathname && Date.now() - pos.time < 15000) {
      v.addEventListener("loadedmetadata", () => {
        lastT = null;
        v.currentTime = Math.max(0, Math.min(pos.at, v.duration));
        v.playbackRate = pos.rate;
        if (pos.play) v.play().catch(() => {});
      }, { once: true });
    }
  } catch {}
  timer.start();
});
onBeforeUnmount(() => {
  const v = video.value;
  try {
    if (v && !v.ended && v.currentTime > 0) sessionStorage.setItem(switchKey, JSON.stringify({
      at: v.currentTime, rate: v.playbackRate, lang: props.media.lang, time: Date.now(), path: location.pathname, play: !v.paused
    }));
    else sessionStorage.removeItem(switchKey);
  } catch {}
  send();
  hls?.destroy();
});
</script>

<template>
  <div class="vp">
    <video ref="video" controls playsinline preload="metadata" @timeupdate="onTime" @seeking="lastT = null"
           @pause="send" @ended="send" />
    <p class="muted small">{{ error ? "⚠ " + error : t("videoNote") }}</p>
  </div>
</template>

<style scoped>
.vp video { width: 100%; max-height: 62vh; background: #000; border-radius: 10px; display: block; }
.small { font-size: 12px; margin: 6px 2px 0; }
</style>
