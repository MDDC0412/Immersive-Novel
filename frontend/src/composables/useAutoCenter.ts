import { onBeforeUnmount, ref } from "vue";

/**
 * 「歌词式」跟随：播放时让当前句停在可视区中间。
 *
 * 为什么不直接用 `scrollIntoView({ block: "center" })`：
 * 1. 顶栏是 sticky、底部播放条是 fixed，浏览器的「视口中心」正好压在播放条上；
 * 2. 用户想回看上一句时会被每句话强行拽回去，很难受。
 *
 * 所以这里自己算偏移（扣掉顶栏与播放条），并在用户主动滚动后暂停跟随，
 * 停手几秒再自动回到当前句。
 */
export function useAutoCenter(holdMs = 4000) {
  const suspended = ref(false);
  let timer: number | undefined;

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
    // 差得太少就别动，否则每句话都轻微抖一下
    if (Math.abs(delta) < 6) return;

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollBy({ top: delta, behavior: reduceMotion ? "auto" : behavior });
  }

  /** 用户开始自己滚了：先别抢控制权。 */
  function hold(): void {
    suspended.value = true;
    window.clearTimeout(timer);
    timer = window.setTimeout(() => {
      suspended.value = false;
      centerCurrent();
    }, holdMs);
  }

  // 只监听「用户发起」的滚动，不监听 scroll 事件本身，否则会把自己也当成人
  const onKey = (event: KeyboardEvent) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End"].includes(event.key)) {
      hold();
    }
  };

  window.addEventListener("wheel", hold, { passive: true });
  window.addEventListener("touchmove", hold, { passive: true });
  window.addEventListener("keydown", onKey);

  onBeforeUnmount(() => {
    window.clearTimeout(timer);
    window.removeEventListener("wheel", hold);
    window.removeEventListener("touchmove", hold);
    window.removeEventListener("keydown", onKey);
  });

  return { suspended, centerCurrent, hold };
}
