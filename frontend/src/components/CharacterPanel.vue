<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";

import { charactersApi, type Character } from "@/api/characters";

/**
 * 角色库：默认是空的，用户点「导入角色」从摘要抽取的实体里挑人入库。
 *
 * - 导入列表只出现「还没入库、且看起来像人」的候选（可搜索、默认全选）；
 * - 入库后可填英文外貌、固定 seed、上传参考图；
 * - 锁定后不能改/删，避免误删重要角色；解锁要长按 5 秒（按钮上有进度）。
 */
const props = defineProps<{ bookId: number }>();

const items = ref<Character[]>([]);
const loading = ref(false);
const query = ref("");
const drafts = ref<Record<number, { appearance: string; seed: number | null }>>({});
const savingId = ref<number | null>(null);

// 导入
const importOpen = ref(false);
const candidates = ref<Character[]>([]);
const candidateQuery = ref("");
const selected = ref<number[]>([]);
const importing = ref(false);

// 长按解锁
const holdId = ref<number | null>(null);
const holdProgress = ref(0);
let holdStart = 0;
let holdRaf = 0;

const filtered = computed(() => {
  const keyword = query.value.trim().toLowerCase();
  if (!keyword) return items.value;
  return items.value.filter(
    (item) =>
      item.name.toLowerCase().includes(keyword) ||
      (item.aliases ?? []).some((alias) => alias.toLowerCase().includes(keyword)),
  );
});

const filteredCandidates = computed(() => {
  const keyword = candidateQuery.value.trim().toLowerCase();
  if (!keyword) return candidates.value;
  return candidates.value.filter(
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
    ElMessage.error(err instanceof Error ? err.message : "读取角色库失败");
  } finally {
    loading.value = false;
  }
}

async function openImport() {
  try {
    candidates.value = (await charactersApi.candidates(props.bookId)).items ?? [];
    selected.value = candidates.value.map((item) => item.id);
    candidateQuery.value = "";
    importOpen.value = true;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取候选失败");
  }
}

function toggleSelected(id: number) {
  const index = selected.value.indexOf(id);
  if (index >= 0) selected.value.splice(index, 1);
  else selected.value.push(id);
}

function toggleAll() {
  selected.value =
    selected.value.length === filteredCandidates.value.length
      ? []
      : filteredCandidates.value.map((item) => item.id);
}

async function doImport() {
  if (!selected.value.length) {
    ElMessage.info("先勾选要导入的角色。");
    return;
  }
  importing.value = true;
  try {
    await charactersApi.import(props.bookId, selected.value);
    importOpen.value = false;
    ElMessage.success(`已导入 ${selected.value.length} 个角色`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "导入失败");
  } finally {
    importing.value = false;
  }
}

async function save(item: Character) {
  const draft = drafts.value[item.id];
  if (!draft) return;
  savingId.value = item.id;
  try {
    await charactersApi.update(item.id, { appearance: draft.appearance, seed: draft.seed });
    ElMessage.success(`已保存「${item.name}」`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    savingId.value = null;
  }
}

async function lock(item: Character) {
  try {
    await charactersApi.update(item.id, { locked: true });
    ElMessage.success(`「${item.name}」已锁定`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "锁定失败");
  }
}

function startHold(item: Character) {
  if (!item.locked) {
    void lock(item);
    return;
  }
  holdId.value = item.id;
  holdProgress.value = 0;
  holdStart = performance.now();
  const tick = () => {
    const pct = Math.min(100, ((performance.now() - holdStart) / 5000) * 100);
    holdProgress.value = pct;
    if (pct >= 100) {
      void unlock(item);
      endHold();
      return;
    }
    holdRaf = requestAnimationFrame(tick);
  };
  holdRaf = requestAnimationFrame(tick);
}

function endHold() {
  cancelAnimationFrame(holdRaf);
  holdId.value = null;
  holdProgress.value = 0;
}

async function unlock(item: Character) {
  try {
    await charactersApi.update(item.id, { locked: false });
    ElMessage.success(`「${item.name}」已解锁`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "解锁失败");
  }
}

async function remove(item: Character) {
  try {
    await charactersApi.remove(item.id);
    ElMessage.success(`已移出角色库：${item.name}`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "删除失败");
  }
}

async function uploadReference(item: Character, event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  try {
    await charactersApi.uploadReference(item.id, file);
    ElMessage.success("参考图已保存");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "上传失败");
  }
}

async function dropReference(item: Character) {
  try {
    await charactersApi.deleteReference(item.id);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "删除参考图失败");
  }
}

function randomSeed(): number {
  return Math.floor(Math.random() * 2_000_000_000);
}

onMounted(load);
onBeforeUnmount(endHold);
</script>

<template>
  <div v-loading="loading" class="cast">
    <div class="cast-bar">
      <input v-model="query" type="search" placeholder="搜索库里的角色" />
      <span class="muted">{{ filtered.length }} / {{ items.length }} 个角色</span>
      <button class="primary" @click="openImport">＋ 导入角色</button>
    </div>

    <div v-if="!items.length" class="empty-card">
      <h3>角色库还是空的</h3>
      <p>
        点「导入角色」，系统会从摘要抽取的实体里挑出像人物的候选（默认全选），
        你确认后再入库。导入后可以填外貌、固定 seed、上传参考图。
      </p>
      <button class="primary" @click="openImport">＋ 导入角色</button>
    </div>

    <div class="cards">
      <article v-for="item in filtered" :key="item.id" class="card" :class="{ locked: item.locked }">
        <header>
          <b>{{ item.name }}</b>
          <span v-if="item.locked" class="badge">已锁定</span>
          <span v-if="(item.aliases ?? []).length" class="aliases">
            又名：{{ (item.aliases ?? []).join(" / ") }}
          </span>
        </header>
        <p v-if="item.description" class="desc">{{ item.description }}</p>

        <div class="ref-row">
          <div class="ref-thumb" :class="{ empty: !item.reference_url }">
            <img v-if="item.reference_url" :src="item.reference_url" :alt="item.name" />
            <span v-else>无参考图</span>
          </div>
          <div class="ref-actions">
            <label class="ghost" :class="{ disabled: item.locked }">
              上传参考图
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp"
                :disabled="item.locked"
                @change="uploadReference(item, $event)"
              />
            </label>
            <button
              v-if="item.reference_url && !item.locked"
              class="ghost"
              @click="dropReference(item)"
            >
              删除图
            </button>
            <p class="muted tiny">只有选「参考图锁定」档位、且图像服务支持改图时才会参与生成。</p>
          </div>
        </div>

        <label class="field">
          <span>外貌描述（英文）</span>
          <textarea
            v-model="drafts[item.id].appearance"
            rows="3"
            spellcheck="false"
            :disabled="item.locked"
            placeholder="a young man in a worn grey robe, short black hair, calm eyes"
          ></textarea>
        </label>

        <div class="seed-row">
          <label class="seed">
            <span>固定 seed</span>
            <input
              v-model.number="drafts[item.id].seed"
              type="number"
              min="0"
              placeholder="留空 = 自动"
              :disabled="item.locked"
            />
          </label>
          <button class="ghost" :disabled="item.locked" @click="drafts[item.id].seed = randomSeed()">
            随机
          </button>
          <button class="ghost" :disabled="item.locked" @click="drafts[item.id].seed = null">
            按名字派生
          </button>
          <span v-if="item.seed_locked" class="badge">已固定</span>
        </div>

        <div class="actions">
          <button class="primary" :disabled="item.locked || savingId === item.id" @click="save(item)">
            {{ savingId === item.id ? "保存中…" : "保存" }}
          </button>

          <button
            v-if="!item.locked"
            class="ghost"
            @click="lock(item)"
          >
            锁定
          </button>
          <button
            v-else
            class="ghost hold"
            :disabled="holdId !== null && holdId !== item.id"
            @pointerdown="startHold(item)"
            @pointerup="endHold"
            @pointerleave="endHold"
          >
            <span>长按 5 秒解锁</span>
            <i v-if="holdId === item.id" :style="{ width: holdProgress + '%' }"></i>
          </button>

          <button v-if="!item.locked" class="ghost danger" @click="remove(item)">删除</button>
        </div>
      </article>
    </div>

    <el-dialog
      v-model="importOpen"
      title="导入角色"
      width="640px"
      class="import-dialog"
      modal-class="import-overlay"
    >
      <div class="import-head">
        <input v-model="candidateQuery" type="search" placeholder="搜索候选角色" />
        <button class="ghost" @click="toggleAll">
          {{ selected.length ? "取消全选" : "全选" }}
        </button>
        <span class="count">已选 {{ selected.length }} / {{ filteredCandidates.length }}</span>
      </div>
      <div class="import-list">
        <label
          v-for="item in filteredCandidates"
          :key="item.id"
          class="import-item"
          :title="(item.aliases ?? []).join(' / ') || item.name"
        >
          <input
            type="checkbox"
            :checked="selected.includes(item.id)"
            @change="toggleSelected(item.id)"
          />
          <span class="name">{{ item.name }}</span>
        </label>
        <p v-if="!filteredCandidates.length" class="muted empty-note">
          没有可导入的候选了。候选来自入库摘要里的实体；如果还没索引，先去跑「索引 / 入库」。
        </p>
      </div>
      <template #footer>
        <div class="import-footer">
          <button class="ghost" @click="importOpen = false">取消</button>
          <button class="primary" :disabled="importing" @click="doImport">
            {{ importing ? "导入中…" : `导入 ${selected.length} 个` }}
          </button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.cast {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.cast-bar {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}
.cast-bar input,
.import-head input {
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
.tiny {
  font-size: 11px;
  line-height: 1.6;
  margin: 0;
}
.empty-card {
  border: 1px dashed var(--hair);
  border-radius: var(--radius-md);
  padding: var(--sp-6);
  text-align: center;
  color: var(--fg-3);
}
.empty-card h3 {
  margin: 0 0 var(--sp-2);
  color: var(--fg-2);
  font-weight: 400;
}
.empty-card p {
  max-width: 560px;
  margin: 0 auto var(--sp-4);
  line-height: 1.9;
  font-size: 13px;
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
.card.locked {
  background: color-mix(in srgb, var(--bg-2) 45%, transparent);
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
.ref-row {
  display: flex;
  gap: var(--sp-2);
}
.ref-thumb {
  width: 84px;
  height: 84px;
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--bg-2);
  display: grid;
  place-items: center;
  color: var(--fg-3);
  font-size: 11px;
  flex: none;
}
.ref-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.ref-actions {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
}
.ref-actions label.ghost {
  display: inline-block;
}
.ref-actions input[type="file"] {
  display: none;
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
  flex-wrap: wrap;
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
.ghost:disabled,
.ghost.disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.ghost.danger {
  color: var(--accent);
}
.hold {
  position: relative;
  overflow: hidden;
}
.hold i {
  position: absolute;
  inset: auto 0 0 0;
  height: 3px;
  background: var(--accent);
  transition: width 0.05s linear;
}
.import-head {
  display: grid;
  grid-template-columns: 1fr auto auto;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}
.import-head input {
  height: 32px;
  padding: 0 10px;
}
.import-head .ghost {
  height: 32px;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
}
.count {
  color: var(--fg-3);
  font-size: 12px;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.import-list {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 2px var(--sp-3);
  max-height: 320px;
  overflow: auto;
  padding-right: 4px;
}
.import-item {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 13px;
  color: var(--fg-2);
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.import-item:hover {
  background: var(--bg-2);
}
.import-item input[type="checkbox"] {
  width: auto;
  margin: 0;
  flex: none;
}
.import-item .name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.empty-note {
  grid-column: 1 / -1;
}
.import-footer {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
}
.import-footer .ghost,
.import-footer .primary {
  height: 32px;
  padding: 0 16px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

/* 手机：角色卡从两列变一列；导入弹窗里的三列名字改两列，否则每个名字只剩两个字宽
   （断点与 app.css 保持一致） */
@media (max-width: 720px) {
  .cards {
    grid-template-columns: minmax(min(100%, 320px), 1fr);
  }
  .import-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .import-head {
    grid-template-columns: 1fr auto;
  }
  .import-head .count {
    display: none;
  }
}
</style>
