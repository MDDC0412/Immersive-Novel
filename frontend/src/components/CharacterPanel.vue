<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";

import { charactersApi, type Character } from "@/api/characters";

/**
 * 角色卡：一个角色一条「英文外貌描述 + 固定 seed」。
 *
 * 用途是选「角色卡」档位生图时，把这一幕出场角色的外貌拼进提示词；
 * seed 不填就按「书名 + 角色名」稳定派生，换角色才不会是一张脸。
 */
const props = defineProps<{ bookId: number }>();

const items = ref<Character[]>([]);
const loading = ref(false);
const query = ref("");
const drafts = ref<Record<number, { appearance: string; seed: number | null }>>({});
const savingId = ref<number | null>(null);

const filtered = computed(() => {
  const keyword = query.value.trim().toLowerCase();
  if (!keyword) return items.value;
  return items.value.filter(
    (item) =>
      item.name.toLowerCase().includes(keyword) ||
      (item.aliases ?? []).some((alias) => alias.toLowerCase().includes(keyword)),
  );
});

function resetDraft(item: Character) {
  drafts.value[item.id] = {
    appearance: item.appearance,
    seed: item.seed_locked ? item.seed : null,
  };
}

async function load() {
  loading.value = true;
  try {
    const data = await charactersApi.list(props.bookId);
    items.value = data.items ?? [];
    drafts.value = {};
    for (const item of items.value) resetDraft(item);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取角色卡失败");
  } finally {
    loading.value = false;
  }
}

function randomSeed(): number {
  return Math.floor(Math.random() * 2_000_000_000);
}

async function save(item: Character) {
  const draft = drafts.value[item.id];
  if (!draft) return;
  savingId.value = item.id;
  try {
    const updated = await charactersApi.update(item.id, {
      appearance: draft.appearance,
      seed: draft.seed,
    });
    const index = items.value.findIndex((row) => row.id === item.id);
    if (index >= 0) items.value[index] = updated;
    resetDraft(updated);
    ElMessage.success(`已保存「${item.name}」`);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    savingId.value = null;
  }
}

onMounted(load);
</script>

<template>
  <div v-loading="loading" class="cast">
    <div class="cast-head">
      <input v-model="query" type="search" placeholder="搜索角色名 / 别名" />
      <span class="muted">{{ filtered.length }} / {{ items.length }} 个角色</span>
    </div>

    <p class="hint">
      外貌描述用英文写（图像模型对英文更稳），例如
      <code>a young man in a worn grey robe, short black hair</code>。
      seed 留空 = 按名字自动派生；同一角色会一直用同一个 seed。
    </p>

    <div class="cards">
      <article v-for="item in filtered" :key="item.id" class="card">
        <header>
          <b>{{ item.name }}</b>
          <span v-if="(item.aliases ?? []).length" class="aliases">
            又名：{{ (item.aliases ?? []).join(" / ") }}
          </span>
        </header>
        <p v-if="item.description" class="desc">{{ item.description }}</p>

        <label class="field">
          <span>外貌描述（英文）</span>
          <textarea
            v-model="drafts[item.id].appearance"
            rows="3"
            spellcheck="false"
            placeholder="a young man in a worn grey robe, short black hair, calm eyes"
          ></textarea>
        </label>

        <div class="seed-row">
          <label class="seed">
            <span>固定 seed</span>
            <input v-model.number="drafts[item.id].seed" type="number" min="0" placeholder="留空 = 自动" />
          </label>
          <button class="ghost" @click="drafts[item.id].seed = randomSeed()">随机</button>
          <button class="ghost" @click="drafts[item.id].seed = null">按名字派生</button>
          <span v-if="item.seed_locked" class="badge">已固定</span>
        </div>

        <div class="actions">
          <button class="primary" :disabled="savingId === item.id" @click="save(item)">
            {{ savingId === item.id ? "保存中…" : "保存" }}
          </button>
          <button class="ghost" @click="resetDraft(item)">还原</button>
        </div>
      </article>

      <p v-if="!filtered.length" class="empty">
        没有匹配的角色。角色来自入库时的「人物」抽取，先把这本书索引跑完（摘要层）再来。
      </p>
    </div>
  </div>
</template>

<style scoped>
.cast {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.cast-head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}
.cast-head input {
  flex: 1;
  padding: 7px 9px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--fg);
  font-family: var(--font-ui);
  font-size: 13px;
}
.muted {
  color: var(--fg-3);
  font-size: 12px;
}
.hint {
  margin: 0;
  color: var(--fg-3);
  font-size: 12px;
  line-height: 1.8;
}
.hint code {
  background: var(--bg-2);
  padding: 1px 4px;
  border-radius: var(--radius-sm);
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: var(--sp-3);
}
.card {
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  padding: var(--sp-3);
  background: var(--bg);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.card header {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  flex-wrap: wrap;
}
.aliases {
  color: var(--fg-3);
  font-size: 12px;
}
.desc {
  margin: 0;
  color: var(--fg-3);
  font-size: 12px;
  line-height: 1.7;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--fg-2);
}
.field textarea {
  width: 100%;
  resize: vertical;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--fg);
  padding: var(--sp-2);
  font-family: var(--font-ui);
  font-size: 12px;
  line-height: 1.6;
}
.seed-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  font-size: 12px;
}
.seed {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.seed input {
  width: 120px;
  padding: 4px 6px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--fg);
  font-size: 12px;
}
.badge {
  font-size: var(--fs-micro);
  color: var(--accent-2);
  border: 1px solid var(--hair);
  padding: 1px 6px;
  border-radius: var(--radius-pill);
}
.actions {
  display: flex;
  gap: var(--sp-2);
}
.ghost,
.primary {
  border: 1px solid var(--hair);
  background: none;
  color: var(--fg-2);
  font-size: 12px;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  font-family: var(--font-ui);
}
.primary {
  border-color: var(--accent-2);
  color: var(--accent-2);
}
.ghost:hover {
  border-color: var(--accent-2);
  color: var(--fg);
}
.empty {
  color: var(--fg-3);
  font-size: 12px;
  line-height: 1.8;
}
</style>
