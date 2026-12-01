import { onBeforeUnmount, ref } from "vue";

const STORAGE_KEY = "novel:follow";

/**
 * 「歌词式」跟随：播放时让当前句停在可视区中间。
 *
 * 为什么不直接用 `scrollIntoView({ block: "center" })`：
 * 1. 顶栏是 sticky、底部播放条是 fixed，浏览器的「视口中心」正好压在播放条上；
 * 2. 用户想回看上一句时会被每句话强行拽回去，很难受。
 *
 * 所以这里自己算偏移（扣掉顶栏与播放条），并且：
 * - 用户一旦自己滚动，跟随就**粘性暂停**（不自动恢复，必须点按钮或点章节名才恢复）。
 *   之前是停手 4 秒自动回中，结果正在读的段落被拽走——这比「不跟」更烦人。
 * - 用户手动暂停的状态记进 localStorage，下次打开还是这个偏好。
 */
export function useAutoCenter() {
  const following = ref(localStorage.getItem(STORAGE_KEY) !== "0");

  function persist(): void {
    localStorage.setItem(STORAGE_KEY, following.value ? "1" : "0");
  }

  function usableCenterY(): number | null {
    const header = document.querySelector<HTMLElement>(".reader-head")?.offsetHeight ?? 0;
    const player = document.querySelector<HTMLElement>(".player")?.offsetHeight ?? 0;
    const top = header + 24;
    const bottom = window.innerHeight - player - 24;
    return bottom > top ? (top + bottom) / 2 : null;
  }

  function centerCurrent(behavior: ScrollBehavior = "smooth"): void {
    const el = document.querySelector<HTMLElement>("[data-utt].cur");
    if (!el) return;
    const centerY = usableCenterY();
    if (centerY === null) return;

    const rect = el.getBoundingClientRect();
    const delta = rect.top + rect.height / 2 - centerY;
    // 已经在中间附近就别动，否则每句话都轻微抖一下
    if (Math.abs(delta) < 16) return;

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollBy({ top: delta, behavior: reduceMotion ? "auto" : behavior });
  }

  /** 用户自己滚了：立刻交还控制权，且不再自动抢回来。 */
  function pause(): void {
    if (!following.value) return;
    following.value = false;
    persist();
  }

  function resume(): void {
    if (!following.value) {
      following.value = true;
      persist();
    }
    requestAnimationFrame(() => centerCurrent());
  }

  function toggle(): void {
    if (following.value) pause();
    else resume();
  }

  const onKey = (event: KeyboardEvent) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End"].includes(event.key)) {
      pause();
    }
  };

  // 只监听「用户发起」的动作，不监听 scroll 事件本身，否则会把自己也当成人
  window.addEventListener("wheel", pause, { passive: true });
  window.addEventListener("touchmove", pause, { passive: true });
  window.addEventListener("keydown", onKey);

  onBeforeUnmount(() => {
    window.removeEventListener("wheel", pause);
    window.removeEventListener("touchmove", pause);
    window.removeEventListener("keydown", onKey);
  });

  return { following, centerCurrent, pause, resume, toggle };
}
