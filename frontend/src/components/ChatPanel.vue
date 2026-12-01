<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { ElMessage } from "element-plus";

import { chatApi, type Chat, type ChatStep, type Citation, type Message } from "@/api/chat";
import { useCapabilityStore } from "@/stores/capability";

/**
 * 右侧对话栏。
 *
 * 三块内容：① 执行轨迹（点一下展开，能看到检索每一步花多久、为什么跳过）
 * ② 消息正文（引用角标可点，跳到原文）③ 模式开关（陪读只看读到的部分）。
 */
const props = defineProps<{ bookId: number; open: boolean }>();
const emit = defineEmits<{ close: []; cite: [citation: Citation] }>();

const capability = useCapabilityStore();
const chat = ref<Chat | null>(null);
const messages = ref<Message[]>([]);
const steps = ref<ChatStep[]>([]);
const citations = ref<Citation[]>([]);
const question = ref("");
const streaming = ref(false);
const liveText = ref("");
const degraded = ref<string[]>([]);
const chapterLimit = ref("");
const showSteps = ref(false);
const listRef = ref<HTMLElement | null>(null);

/**
 * 抽屉的开关用本地 ref + `v-model`，不要用 `:model-value` 单向绑定。
 * 踩过：点引用时父组件把 open 置 false，抽屉自己也在关闭，
 * 两边的状态就对不上了——之后再点「问」打不开（prop 由 true 变 true，没有变化可监听）。
 */
const visible = ref(props.open);
watch(
  () => props.open,
  (value) => (visible.value = value),
);
watch(visible, (value) => {
  if (!value) emit("close");
});

const mode = computed(() => chat.value?.mode ?? "companion");
const llmReady = computed(() => capability.snapshot?.providers?.llm?.state === "ready");

/** 轨迹状态 → 记号。写成函数是因为直接索引会碰到 TS 的隐式 any。 */
const STEP_MARK: Record<string, string> = { done: "✓", skipped: "·", failed: "✗", running: "…" };
function mark(status: ChatStep["status"]): string {
  return STEP_MARK[status] ?? "?";
}

async function ensureChat() {
  const existing = await chatApi.list(props.bookId);
  if (existing.length) {
    chat.value = existing[0];
  } else {
    chat.value = await chatApi.create({ book_id: props.bookId, mode: "companion", title: "陪读" });
  }
  await reload();
}

async function reload() {
  if (!chat.value) return;
  messages.value = await chatApi.messages(chat.value.id);
  const last = [...messages.value].reverse().find((item) => item.role === "assistant");
  steps.value = last?.steps ?? [];
  citations.value = last?.citations ?? [];
  degraded.value = last?.degraded ?? [];
  await scrollToEnd();
}

async function scrollToEnd() {
  await nextTick();
  listRef.value?.scrollTo({ top: listRef.value.scrollHeight, behavior: "smooth" });
}

async function toggleMode() {
  if (!chat.value) return;
  const next = mode.value === "companion" ? "analysis" : "companion";
  chat.value = await chatApi.patch(chat.value.id, { mode: next });
  ElMessage.success(next === "companion" ? "已切换：陪读（只看读到的部分）" : "已切换：分析（可看全书）");
}

async function send() {
  const text = question.value.trim();
  if (!text || streaming.value || !chat.value) return;

  question.value = "";
  streaming.value = true;
  liveText.value = "";
  steps.value = [];
  citations.value = [];
  degraded.value = [];
  messages.value.push({
    id: -1,
    chat_id: chat.value.id,
    role: "user",
    content: text,
    citations: [],
    steps: [],
    degraded: [],
    tokens_in: 0,
    tokens_out: 0,
    model: "",
    created_at: new Date().toISOString(),
  });
  await scrollToEnd();

  try {
    await chatApi.ask(chat.value.id, text, {
      onStep: (step) => steps.value = [...steps.value, step],
      onRetrieval: (meta) => {
        chapterLimit.value = meta.chapter_limit_text;
        degraded.value = meta.degraded;
        void scrollToEnd();
      },
      onDelta: (piece) => {
        liveText.value += piece;
        void scrollToEnd();
      },
      onCitations: (items) => (citations.value = items),
      onDone: async (meta) => {
        degraded.value = meta.degraded;
        await reload();
      },
    });
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "提问失败");
  } finally {
    streaming.value = false;
    liveText.value = "";
    await scrollToEnd();
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    void send();
  }
}

watch(
  () => [props.open, props.bookId] as const,
  ([open]) => {
    if (!open) return;
    void ensureChat().catch((err: unknown) => {
      ElMessage.error(err instanceof Error ? err.message : "对话打不开");
    });
  },
  { immediate: true },
);
</script>

<template>
  <el-drawer v-model="visible" size="400px" :with-header="false" :destroy-on-close="false">
    <div class="chat">
      <header class="chat-head">
        <div>
          <b>问这本书</b>
          <span class="chat-mode" :class="mode === 'companion' ? 'safe' : 'open'" @click="toggleMode">
            {{ mode === "companion" ? "陪读 · 只看读到的部分" : "分析 · 可看全书" }}
          </span>
        </div>
        <button class="ghost" @click="emit('close')">收起</button>
      </header>

      <p v-if="!llmReady" class="chat-degraded">
        未配置对话模型：只能把检索到的原文列给你，不会编答案。到「模型供应商」配一个即可。
      </p>

      <ol ref="listRef" class="chat-list">
        <li v-for="item in messages" :key="item.id" :class="['msg', item.role]">
          <p class="msg-text">{{ item.content }}</p>
          <div v-if="(item.citations ?? []).length" class="msg-cites">
            <button
              v-for="citation in item.citations ?? []"
              :key="citation.chunk_id"
              class="cite"
              :title="citation.quote"
              @click="emit('cite', citation)"
            >
              [{{ citation.n }}] 第 {{ citation.chapter_idx + 1 }} 章
            </button>
          </div>
        </li>

        <li v-if="streaming" class="msg assistant">
          <p class="msg-text">{{ liveText || "…" }}</p>
        </li>
      </ol>

      <div class="chat-steps">
        <button class="ghost" @click="showSteps = !showSteps">
          {{ showSteps ? "收起执行过程" : `执行过程（${steps.length} 步）` }}
        </button>
        <span v-if="chapterLimit" class="chat-limit">范围：{{ chapterLimit }}</span>
        <span v-if="degraded.length" class="chat-limit warn">降级：{{ degraded.join("、") }}</span>
      </div>
      <ol v-if="showSteps" class="step-list">
        <li v-for="(step, index) in steps" :key="index" :class="step.status">
          <span class="step-mark">{{ mark(step.status) }}</span>
          <span class="step-label">{{ step.label }}</span>
          <span class="step-ms">{{ step.elapsed_ms }}ms</span>
          <em>{{ step.detail }}</em>
        </li>
      </ol>

      <div class="chat-input">
        <textarea
          v-model="question"
          rows="2"
          placeholder="问情节、问人物、问「刚才那段什么意思」…（Enter 发送，Shift+Enter 换行）"
          @keydown="onKeydown"
        />
        <button class="primary" :disabled="streaming || !question.trim()" @click="send">
          {{ streaming ? "回答中…" : "发送" }}
        </button>
      </div>
    </div>
  </el-drawer>
</template>
