<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Edit, RefreshLeft, VideoPlay } from "@element-plus/icons-vue";

import { booksApi, type Book } from "@/api/books";
import { promptsApi, type Prompt, type PromptTestOut } from "@/api/prompts";

/**
 * 内置提示词管理：可改、可对比默认、可恢复、可用样章试跑。
 * 改提示词只影响之后新生成的内容；已生成的摘要/场景不会重算。
 */
const items = ref<Prompt[]>([]);
const books = ref<Book[]>([]);
const loading = ref(false);
const saving = ref(false);

const editOpen = ref(false);
const editing = ref<Prompt | null>(null);
const content = ref("");

const testOpen = ref(false);
const testing = ref(false);
const testTarget = ref<Prompt | null>(null);
const testForm = reactive({ book_id: undefined as number | undefined, chapter_idx: 0 });
const testResult = ref<PromptTestOut | null>(null);

async function load() {
  loading.value = true;
  try {
    const [prompts, shelf] = await Promise.all([promptsApi.list(), booksApi.list()]);
    items.value = prompts;
    books.value = shelf;
    testForm.book_id ??= shelf[0]?.id;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取提示词失败");
  } finally {
    loading.value = false;
  }
}

function openEdit(item: Prompt) {
  editing.value = item;
  content.value = item.content;
  editOpen.value = true;
}

async function save() {
  if (!editing.value) return;
  saving.value = true;
  try {
    await promptsApi.save(editing.value.key, content.value);
    editOpen.value = false;
    ElMessage.success("已保存为新版本");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}

async function reset(item: Prompt) {
  try {
    await ElMessageBox.confirm(
      `把「${item.name}」恢复成内置默认？当前改动会被覆盖（版本号继续增加）。`,
      "恢复默认",
      { confirmButtonText: "恢复", cancelButtonText: "取消", autofocus: false },
    );
  } catch {
    return;
  }
  try {
    await promptsApi.reset(item.key);
    ElMessage.success("已恢复默认");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "恢复失败");
  }
}

function openTest(item: Prompt) {
  testTarget.value = item;
  testResult.value = null;
  testOpen.value = true;
}

async function runTest() {
  if (!testTarget.value || !testForm.book_id) {
    ElMessage.warning("先选一本书");
    return;
  }
  testing.value = true;
  try {
    testResult.value = await promptsApi.test(testTarget.value.key, {
      book_id: testForm.book_id,
      chapter_idx: testForm.chapter_idx,
    });
    ElMessage.success("试跑完成（已计费，可在用量页查看）");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "试跑失败");
  } finally {
    testing.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <section v-loading="loading" class="pm">
    <header class="pm-head">
      <div>
        <h2>提示词</h2>
        <p class="pm-sub">
          改完立即生效；内置默认值一直留着，随时可以恢复。试跑会真的调模型并计费。
        </p>
      </div>
    </header>

    <div class="pm-list">
      <article v-for="item in items" :key="item.key" class="pm-card">
        <div class="pm-card-head">
          <b>{{ item.name }}</b>
          <span class="pm-badge">{{ item.category }}</span>
          <span :class="['pm-badge', item.is_builtin ? 'ok' : 'custom']">
            {{ item.is_builtin ? "内置默认" : `已改 · v${item.version}` }}
          </span>
        </div>
        <p class="pm-key">{{ item.key }}</p>
        <pre class="pm-preview">{{ item.content.slice(0, 180) }}{{ item.content.length > 180 ? "…" : "" }}</pre>
        <div class="pm-actions">
          <button class="ghost" @click="openEdit(item)">
            <el-icon><Edit /></el-icon>
            编辑
          </button>
          <button class="ghost" :disabled="item.is_builtin" @click="reset(item)">
            <el-icon><RefreshLeft /></el-icon>
            恢复默认
          </button>
          <button
            v-if="item.key === 'chapter_summary'"
            class="ghost"
            @click="openTest(item)"
          >
            <el-icon><VideoPlay /></el-icon>
            样章试跑
          </button>
        </div>
      </article>
    </div>

    <el-dialog v-model="editOpen" :title="`编辑：${editing?.name ?? ''}`" width="760px">
      <p class="pm-hint">
        <template v-if="editing?.key === 'chat_answer'">
          必须保留 <code>{context}</code>，否则回答时无法填入原文片段。
        </template>
        <template v-else-if="editing?.key === 'query_rewrite'">
          必须保留 <code>{history}</code> 与 <code>{question}</code>。
        </template>
        <template v-else>这是模型必须返回 JSON 的结构约定，改动可能导致解析失败。</template>
      </p>
      <el-input v-model="content" type="textarea" :rows="18" resize="vertical" />
      <template #footer>
        <button class="ghost" @click="editOpen = false">取消</button>
        <button class="ghost primary" :disabled="saving" @click="save">
          {{ saving ? "保存中…" : "保存为新版本" }}
        </button>
      </template>
    </el-dialog>

    <el-dialog v-model="testOpen" title="样章试跑（会计费）" width="620px">
      <el-form label-width="80px">
        <el-form-item label="书">
          <el-select v-model="testForm.book_id" filterable placeholder="选一本">
            <el-option
              v-for="book in books"
              :key="book.id"
              :label="book.title"
              :value="book.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="章号">
          <el-input-number v-model="testForm.chapter_idx" :min="0" />
        </el-form-item>
      </el-form>
      <div v-if="testResult" class="pm-result">
        <p>摘要：{{ testResult.summary || "（空）" }}</p>
        <p>
          人物 {{ testResult.entities }} · 场景 {{ testResult.scenes }} ·
          tokens {{ testResult.tokens_in }} / {{ testResult.tokens_out }}
          <template v-if="testResult.truncated"> · 已截断</template>
        </p>
      </div>
      <template #footer>
        <button class="ghost" @click="testOpen = false">关闭</button>
        <button class="ghost primary" :disabled="testing" @click="runTest">
          {{ testing ? "跑着呢…" : "开始试跑" }}
        </button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.pm-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.3rem;
  letter-spacing: 0.05em;
}

.pm-sub,
.pm-hint {
  margin: var(--sp-1) 0 var(--sp-3);
  color: var(--fg-3);
  font-size: 0.86rem;
  line-height: 1.7;
}

.pm-list {
  display: grid;
  gap: var(--sp-3);
}

.pm-card {
  padding: var(--sp-4);
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.pm-card-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}

.pm-badge {
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--hair);
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.pm-badge.ok {
  color: var(--accent-2);
  border-color: var(--accent-2);
}

.pm-badge.custom {
  color: var(--accent);
  border-color: var(--accent);
}

.pm-key {
  margin: var(--sp-1) 0;
  color: var(--fg-3);
  font-size: var(--fs-micro);
  letter-spacing: 0.08em;
}

.pm-preview {
  margin: var(--sp-2) 0 0;
  padding: var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--bg-2);
  color: var(--fg-2);
  font-size: 0.8rem;
  line-height: 1.7;
  white-space: pre-wrap;
  max-height: 120px;
  overflow: hidden;
}

.pm-actions {
  display: flex;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}

.pm-result {
  margin-top: var(--sp-3);
  padding: var(--sp-3);
  border-radius: var(--radius-md);
  background: var(--bg-2);
  font-size: 0.88rem;
  line-height: 1.8;
}

.pm-result p {
  margin: 0;
}

.ghost.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--bg);
}
</style>
