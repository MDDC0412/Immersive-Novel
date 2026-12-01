import { onBeforeUnmount, onMounted, ref } from "vue";

/**
 * 「当前可视段落」的真相源。
 *
 * 插图背景与正文高亮共用同一个映射（设计 §8.2）：取屏幕上方 42% 处那条水平线，
 * 落在它上面的最后一个段落就是「正在读的那一段」。比 IntersectionObserver 简单，
 * 且滚动时不会因为多个段落同时交叉而抖。
 */
export function useActiveScene() {
  const activeSeg = ref(0);
  let raf = 0;

  function measure() {
    raf = 0;
    const nodes = Array.from(document.querySelectorAll<HTMLElement>("[data-seg]"));
    if (!nodes.length) return;
    const line = window.innerHeight * 0.42;
    let current = Number(nodes[0].dataset.seg ?? 0);
    for (const node of nodes) {
      const rect = node.getBoundingClientRect();
      if (rect.top > line) break;
      current = Number(node.dataset.seg ?? current);
    }
    activeSeg.value = current;
  }

  function schedule() {
    if (raf) return;
    raf = requestAnimationFrame(measure);
  }

  onMounted(() => {
    schedule();
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
  });

  onBeforeUnmount(() => {
    if (raf) cancelAnimationFrame(raf);
    window.removeEventListener("scroll", schedule);
    window.removeEventListener("resize", schedule);
  });

  /** 切章后 DOM 变了，立即重算一次（下一帧再算，等新段落渲染完）。 */
  function refresh() {
    requestAnimationFrame(() => {
      requestAnimationFrame(measure);
    });
  }

  return { activeSeg, refresh };
}
