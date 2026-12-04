<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Delete, Edit, Plus, RefreshRight } from "@element-plus/icons-vue";

import { booksApi, type Book } from "@/api/books";
import {
  usageApi,
  type Budget,
  type BudgetIn,
  type BudgetStatus,
} from "@/api/usage";

/**
 * 预算策略：日/周/月 × 全库/单本 × 三种超限动作。
 * 超限只暂停任务、不删除；「恢复」按当前策略重新判一次。
 */
const budgets = ref<Budget[]>([]);
const status = ref<BudgetStatus | null>(null);
const books = ref<Book[]>([]);
const loading = ref(false);
const saving = ref(false);
const dialogOpen = ref(false);
const editing = ref<Budget | null>(null);

const PERIODS = [
  { value: "day", label: "每日" },
  { value: "week", label: "每周" },
  { value: "month", label: "每月" },
];
const ACTIONS = [
  { value: "free_only", label: "仅保留免费（默认）" },
  { value: "pause_paid_jobs", label: "暂停所有付费后台任务" },
  { value: "pause_kinds", label: "自定义暂停哪几类" },
];
const KIND_OPTIONS = [
  { value: "summary", label: "章节摘要" },
  { value: "book_summary", label: "全书梗概" },
  { value: "embed", label: "向量化" },
  { value: "image", label: "插图" },
  { value: "tts", label: "朗读" },
];

const form = reactive({
  name: "",
  scope: "global" as "global" | "book",
  book_id: undefined as number | undefined,
  period: "month" as "day" | "week" | "month",
  amount: 10,
  on_exceed: "free_only" as "free_only" | "pause_paid_jobs" | "pause_kinds",
  paused_kinds: [] as string[],
  enabled: true,
});

const pausedText = computed(() => {
  const paused = status.value?.paused_jobs ?? {};
  const parts = Object.entries(paused).map(([kind, count]) => `${kind} × ${count}`);
  return parts.length ? parts.join("、") : "无";
});

const exceeded = computed(() => Boolean(status.value?.guard?.blocked));

function periodLabel(value: string) {
  return PERIODS.find((item) => item.value === value)?.label ?? value;
}
function actionLabel(value: string) {
  return ACTIONS.find((item) => item.value === value)?.label ?? value;
}

async function load() {
  loading.value = true;
  try {
    const [list, snapshot, shelf] = await Promise.all([
      usageApi.budgets(),
      usageApi.status(),
      books.value.length ? Promise.resolve(books.value) : booksApi.list(),
    ]);
    budgets.value = list;
    status.value = snapshot;
    books.value = shelf;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取预算失败");
  } finally {
    loading.value = false;
  }
}

function resetForm() {
  form.name = "";
  form.scope = "global";
  form.book_id = undefined;
  form.period = "month";
  form.amount = 10;
  form.on_exceed = "free_only";
  form.paused_kinds = [];
  form.enabled = true;
}

function openCreate() {
  editing.value = null;
  resetForm();
  dialogOpen.value = true;
}

function openEdit(item: Budget) {
  editing.value = item;
  form.name = item.name ?? "";
  form.scope = item.scope === "book" ? "book" : "global";
  form.book_id = item.book_id ?? undefined;
  form.period = (item.period as "day" | "week" | "month") ?? "month";
  form.amount = item.amount ?? 0;
  form.on_exceed = (item.on_exceed as typeof form.on_exceed) ?? "free_only";
  form.paused_kinds = [...(item.paused_kinds ?? [])];
  form.enabled = item.enabled ?? true;
  dialogOpen.value = true;
}

async function save() {
  if (form.scope === "book" && !form.book_id) {
    ElMessage.warning("单本预算要选一本书");
    return;
  }
  if (form.on_exceed === "pause_kinds" && !form.paused_kinds.length) {
    ElMessage.warning("自定义暂停至少要勾选一类任务");
    return;
  }
  const payload: BudgetIn = {
    name: form.name.trim() || `${periodLabel(form.period)}预算`,
    scope: form.scope,
    book_id: form.scope === "book" ? (form.book_id ?? null) : null,
    period: form.period,
    amount: form.amount,
    on_exceed: form.on_exceed,
    paused_kinds: form.on_exceed === "pause_kinds" ? form.paused_kinds : [],
    enabled: form.enabled,
  };
  saving.value = true;
  try {
    if (editing.value) {
      await usageApi.update(editing.value.id, payload);
    } else {
      await usageApi.create(payload);
    }
    dialogOpen.value = false;
    ElMessage.success("已保存");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}

async function remove(item: Budget) {
  const label = item.name || `${periodLabel(item.period)}预算`;
  try {
    await ElMessageBox.confirm(`删除「${label}」？已经花掉的钱不会退。`, "确认删除", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  await usageApi.remove(item.id);
  ElMessage.success("已删除");
  await load();
}

async function resume() {
  try {
    const result = await usageApi.resume();
    ElMessage.success(result.resumed ? `恢复了 ${result.resumed} 个任务` : "没有可恢复的任务");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "恢复失败");
  }
}

onMounted(() => void load());

defineExpose({ load });
</script>

<template>
  <section v-loading="loading" class="bp">
    <header class="bp-head">
      <div class="bp-intro">
        <h2>预算</h2>
        <p class="bp-sub">
          超限只暂停任务、不删除；恢复后接着跑。当前暂停：{{ pausedText }}
        </p>
      </div>
      <div class="bp-actions">
        <button class="ghost" @click="resume">
          <el-icon><RefreshRight /></el-icon>
          一键恢复
        </button>
        <button class="ghost" @click="openCreate">
          <el-icon><Plus /></el-icon>
          新增预算
        </button>
      </div>
    </header>

    <p v-if="exceeded" class="bp-alert">
      已超限：{{ (status?.guard?.reasons ?? []).join("；") || "有预算策略被触发" }}
    </p>

    <table class="bp-table">
      <thead>
        <tr>
          <th>名称</th>
          <th>周期</th>
          <th>范围</th>
          <th>上限</th>
          <th>已花</th>
          <th>剩余</th>
          <th>超限动作</th>
          <th>状态</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in budgets" :key="item.id" :class="{ off: !item.enabled }">
          <td>{{ item.name || "未命名" }}</td>
          <td>{{ periodLabel(item.period) }}</td>
          <td>
            {{ item.scope === "book" ? `单本 #${item.book_id}` : "全库" }}
          </td>
          <td>¥{{ item.amount.toFixed(2) }}</td>
          <td>¥{{ item.spent.toFixed(4) }}</td>
          <td :class="{ warn: item.remaining <= 0 }">¥{{ item.remaining.toFixed(4) }}</td>
          <td>{{ actionLabel(item.on_exceed) }}</td>
          <td>
            <span :class="['bp-state', item.enabled ? (item.exceeded ? 'bad' : 'ok') : 'off']">
              {{ item.enabled ? (item.exceeded ? "已超限" : "正常") : "已停用" }}
            </span>
          </td>
          <td class="bp-ops">
            <button class="ghost" @click="openEdit(item)">
              <el-icon><Edit /></el-icon>
              编辑
            </button>
            <button class="ghost danger" @click="remove(item)">
              <el-icon><Delete /></el-icon>
              删除
            </button>
          </td>
        </tr>
        <tr v-if="!budgets.length">
          <td colspan="9" class="bp-empty">
            还没有预算。默认不限制；建议先设一条「每月」的，防止 TTS 和生图把额度用超。
          </td>
        </tr>
      </tbody>
    </table>

    <el-dialog
      v-model="dialogOpen"
      :title="editing ? '编辑预算' : '新增预算'"
      width="560px"
      :close-on-click-modal="false"
    >
      <el-form label-width="96px">
        <el-form-item label="名称">
          <el-input v-model="form.name" placeholder="例如：每月总预算" />
        </el-form-item>
        <el-form-item label="周期">
          <el-radio-group v-model="form.period">
            <el-radio-button v-for="item in PERIODS" :key="item.value" :value="item.value">
              {{ item.label }}
            </el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="范围">
          <el-radio-group v-model="form.scope">
            <el-radio-button value="global">全库</el-radio-button>
            <el-radio-button value="book">单本</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.scope === 'book'" label="哪本书">
          <el-select v-model="form.book_id" placeholder="选一本书" filterable>
            <el-option
              v-for="book in books"
              :key="book.id"
              :label="book.title"
              :value="book.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="上限（元）">
          <el-input-number v-model="form.amount" :min="0" :step="1" :precision="2" />
          <span class="bp-hint">0 = 一分钱都不许花</span>
        </el-form-item>
        <el-form-item label="超限动作">
          <el-select v-model="form.on_exceed">
            <el-option
              v-for="item in ACTIONS"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.on_exceed === 'pause_kinds'" label="暂停哪几类">
          <el-checkbox-group v-model="form.paused_kinds">
            <el-checkbox v-for="item in KIND_OPTIONS" :key="item.value" :value="item.value">
              {{ item.label }}
            </el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <button class="ghost" @click="dialogOpen = false">取消</button>
        <button class="ghost primary" :disabled="saving" @click="save">
          {{ saving ? "保存中…" : "保存" }}
        </button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.bp-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
  margin-bottom: var(--sp-4);
}

.bp-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.3rem;
  letter-spacing: 0.05em;
}

/* 标题块允许被压窄：不然它把「一键恢复」挤成竖排 */
.bp-intro {
  min-width: 0;
  flex: 1 1 auto;
}

.bp-sub {
  margin: var(--sp-1) 0 0;
  color: var(--fg-3);
  font-size: 0.86rem;
}

.bp-actions {
  display: flex;
  gap: var(--sp-2);
}

.bp-alert {
  margin: 0 0 var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--accent);
  background: var(--bg-2);
  color: var(--accent);
  font-size: 0.88rem;
}

.bp-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.9rem;
}

.bp-table th,
.bp-table td {
  padding: var(--sp-2) var(--sp-3);
  text-align: left;
  border-bottom: 1px solid var(--hair);
  vertical-align: middle;
}

.bp-table th {
  color: var(--fg-3);
  font-weight: normal;
  font-size: var(--fs-micro);
  letter-spacing: 0.1em;
}

.bp-table tr.off {
  opacity: 0.55;
}

.bp-table td.warn {
  color: var(--accent);
}

/* 手机/窄屏：页眉按钮另起一行。
   断点用 900 而不是 720：内容溢出时手机浏览器会把 innerWidth 撑大，
   ≤720 的规则会因此失效，导致「表格撑宽 → 规则失效」的死循环。
   横滑容器与 nowrap 由 app.css 的「宽表」一节统一提供。 */
@media (max-width: 900px) {
  .bp-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }
  .bp-actions {
    flex-wrap: wrap;
  }
}

.bp-state {
  padding: 1px 8px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--hair);
  font-size: var(--fs-micro);
}

.bp-state.ok {
  color: var(--accent-2);
  border-color: var(--accent-2);
}

.bp-state.bad {
  color: var(--accent);
  border-color: var(--accent);
}

.bp-ops {
  display: flex;
  gap: var(--sp-2);
  white-space: nowrap;
}

.bp-empty {
  padding: var(--sp-5);
  color: var(--fg-3);
  text-align: center;
  line-height: 1.8;
}

.bp-hint {
  margin-left: var(--sp-2);
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.ghost.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--bg);
}
</style>
