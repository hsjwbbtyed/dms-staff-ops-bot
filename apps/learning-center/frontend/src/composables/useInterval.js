// 页面可见时才计时；切到别的标签页 / 最小化时不计学习时长。
import { onBeforeUnmount } from "vue";

export function useVisibleInterval(fn, ms = 15000) {
  let timer = null, last = Date.now();
  const tick = () => {
    const now = Date.now(), delta = Math.round((now - last) / 1000);
    last = now;
    if (document.visibilityState === "visible") fn(delta);
  };
  const onVis = () => { if (document.visibilityState === "visible") last = Date.now(); else tick(); };
  function start() { stop(); last = Date.now(); timer = setInterval(tick, ms); document.addEventListener("visibilitychange", onVis); }
  function stop() { if (timer) clearInterval(timer); timer = null; document.removeEventListener("visibilitychange", onVis); }
  function flush() { tick(); }
  onBeforeUnmount(() => { flush(); stop(); });
  return { start, stop, flush };
}
