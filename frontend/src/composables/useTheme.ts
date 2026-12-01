import { ref, watch } from "vue";

/**
 * 白天 / 黑夜主题：全站共用一个状态，存在 localStorage，切换即时生效。
 *
 * 之前只有阅读器里有一份局部 `skin`，导致书架、供应商页看不到也改不了；
 * 现在模块级单例 + `<html data-skin>`，任何页面切换都会同步。
 */
export type Skin = "read" | "play";

const KEY = "novel:skin";

function initial(): Skin {
  return localStorage.getItem(KEY) === "play" ? "play" : "read";
}

const skin = ref<Skin>(initial());

function apply(value: Skin) {
  document.documentElement.dataset.skin = value;
}

// 模块加载时就应用一次，避免首屏闪一下默认主题
apply(skin.value);

watch(skin, (value) => {
  localStorage.setItem(KEY, value);
  apply(value);
});

export function useTheme() {
  return {
    skin,
    toggle: () => {
      skin.value = skin.value === "read" ? "play" : "read";
    },
    set: (value: Skin) => {
      skin.value = value;
    },
  };
}
