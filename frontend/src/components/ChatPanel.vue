<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";

import { chatApi, type Chat, type ChatStep, type Citation, type Message } from "@/api/chat";
import { useLatest } from "@/composables/useLatest";
import { useCapabilityStore } from "@/stores/capability";

/**
 * 书灵：书架（全局）与阅读器（陪读）共用的对话面板。
 *
 * 四块：① 消息气泡 ② 输入框旁的模式开关 ③ 可展开的执行过程 ④ 历史记录管理。
 */
const props = defineProps<{ bookId?: number | null; open: boolean }>();
const emit = defineEmits<{ close: []; cite: [citation: Citation] }>();

const capability = useCapabilityStore();
const chats = ref<Chat[]>([]);
const chat = ref<Chat | null>(null);
const messages = ref<Message[]>([]);
const steps = ref<ChatStep[]>([]);
const citations = ref<Citation[]>([]);
const question = ref("");
const streaming = ref(false);
const liveText = ref("");
const degraded = ref<string[]>([]);
const scopeText = ref("");
const showSteps = ref(false);
const showHistory = ref(false);
const retrievalOpen = ref(false);
const retrieval = ref({ vector_k: 30, bm25_k: 30, rerank_n: 20 });
const RETRIEVAL_PRESETS = [
  { label: "省额度", vector_k: 10, bm25_k: 10, rerank_n: 5 },
  { label: "标准", vector_k: 30, bm25_k: 30, rerank_n: 20 },
  { label: "深挖", vector_k: 60, bm25_k: 60, rerank_n: 40 },
];
const listRef = ref<HTMLElement | null>(null);

const hasBook = computed(() => typeof props.bookId === "number");
const mode = computed(() => chat.value?.mode ?? (hasBook.value ? "companion" : "global"));
const llmReady = computed(() => capability.snapshot?.providers?.llm?.state === "ready");

// 切会话 / 切书时旧请求可能后到：只让最后一次的结果落地
const chatsLatest = useLatest();
const messagesLatest = useLatest();

/**
 * 抽屉开关用本地 ref + v-model。
 * 踩过：用 `:model-value` 单向绑定时，父组件把 open 置 false、抽屉自己也在关闭，
 * 两边状态对不上，之后再点「书灵」打不开（prop 由 true 变 true，没有变化可监听）。
 */
const visible = ref(props.open);
watch(
  () => props.open,
  (value) => (visible.value = value),
);
watch(visible, (value) => {
  if (!value) emit("close");
});

const STEP_MARK: Record<string, string> = { done: "✓", skipped: "·", failed: "✗", running: "…" };
function mark(status: ChatStep["status"]): string {
  return STEP_MARK[status] ?? "?";
}

/**
 * 降级原因翻成人话。这些代码是给程序看的，直接甩给用户等于没说。
 * `warn` 表示真出了问题（该提示去配置），其余只是「换个办法干」。
 */
const DEGRADED_TEXT: Record<string, { text: string; warn: boolean }> = {
  embed: { text: "没配向量模型，这次只按关键词找", warn: false },
  rerank: { text: "没配重排模型，结果按融合顺序排列", warn: false },
  rerank_failed: { text: "重排服务出错了，已退回融合顺序", warn: true },
  chapter_layer: { text: "章节摘要还不够，这次直接全文检索", warn: false },
  no_progress: { text: "这本书还没读，按最开头算（防剧透）", warn: false },
  no_candidate: { text: "这个范围里没有可用段落", warn: false },
  book_route: { text: "没判断出该查哪本书", warn: false },
  empty_query: { text: "问题是空的", warn: false },
  llm: { text: "没配对话模型，只能把原文列给你", warn: true },
  llm_stream_failed: { text: "生成中断了，已保留写出来的部分", warn: true },
};
const degradedLines = computed(() =>
  degraded.value.map((code) => DEGRADED_TEXT[code] ?? { text: code, warn: false }),
);

function when(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/**
 * 只认 `**加粗**`，不做完整 markdown。
 *
 * 不用 v-html：模型输出是不可信内容，塞进 innerHTML 就是 XSS 口子。
 * 用「切段 + 逐段渲染」既能加粗，又保证一切都是文本节点。
 */
function rich(text: string): { bold: boolean; text: string }[] {
  return text.split("**").map((part, index) => ({ bold: index % 2 === 1, text: part }));
}

async function loadChats(): Promise<boolean> {
  const token = chatsLatest.begin();
  const rows = hasBook.value
    ? await chatApi.list({ bookId: props.bookId ?? undefined })
    : await chatApi.list({ globalOnly: true });
  // 切书后旧书的会话列表不能回来盖住新书的
  if (!chatsLatest.isLatest(token)) return false;
  chats.value = rows;
  return true;
}

async function openChat(target: Chat) {
  chat.value = target;
  showHistory.value = false;
  // 上一段会话的在途消息请求整体作废
  messagesLatest.invalidate();
  await reload();
}

async function ensureChat() {
  // 列表被更晚的请求顶掉时直接收手：否则会拿旧书的列表开会话，甚至凭空建一个新会话
  if (!(await loadChats())) return;
  if (chats.value.length) {
    await openChat(chats.value[0]);
    return;
  }
  await createChat();
}

async function createChat() {
  const created = await chatApi.create(
    hasBook.value
      ? { book_id: props.bookId ?? undefined, mode: "companion", title: "陪读" }
      : { book_id: null, mode: "global", title: "全局对话" },
  );
  chats.value = [created, ...chats.value];
  await openChat(created);
}

async function removeChat(target: Chat) {
  try {
    await ElMessageBox.confirm(`删除「${target.title}」以及里面的全部对话？`, "删除会话", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  await chatApi.remove(target.id);
  ElMessage.success("会话已删除");
  if (!(await loadChats())) return;
  if (chat.value?.id === target.id) {
    if (chats.value.length) await openChat(chats.value[0]);
    else await createChat();
  }
}

async function removeMessage(message: Message) {
  const what = message.role === "user" ? "你的这条提问" : "这条回答";
  try {
    await ElMessageBox.confirm(`删除${what}？`, "删除消息", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  await chatApi.deleteMessage(message.chat_id, message.id);
  await reload();
}

async function reload() {
  const id = chat.value?.id;
  if (!id) return;
  const token = messagesLatest.begin();
  const rows = await chatApi.messages(id);
  // 期间切了会话 / 切了书：这批消息不是当前会话的，丢掉
  if (!messagesLatest.isLatest(token) || chat.value?.id !== id) return;
  messages.value = rows;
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

async function setMode(next: "companion" | "global") {
  const target = chat.value;
  if (!target || mode.value === next) return;
  if (next === "companion" && !hasBook.value) {
    ElMessage.info("陪读模式要先打开一本书");
    return;
  }
  const updated = await chatApi.patch(target.id, { mode: next }).catch((err: unknown) => {
    ElMessage.error(err instanceof Error ? err.message : "切换模式失败");
    return null;
  });
  if (!updated || chat.value?.id !== target.id) return;
  chat.value = updated;
  scopeText.value = "";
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
      onStep: (step) => (steps.value = [...steps.value, step]),
      onRetrieval: (meta) => {
        scopeText.value = meta.chapter_limit_text;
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
        await loadChats();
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

/** 召回强度按会话保存：换一本书 / 换一个会话，互不影响。 */
watch(
  () => chat.value?.id,
  () => {
    const config = chat.value?.retrieval;
    if (config) {
      retrieval.value = {
        vector_k: config.vector_k ?? 30,
        bm25_k: config.bm25_k ?? 30,
        rerank_n: config.rerank_n ?? 20,
      };
    }
  },
  { immediate: true },
);

function applyPreset(preset: (typeof RETRIEVAL_PRESETS)[number]) {
  retrieval.value = {
    vector_k: preset.vector_k,
    bm25_k: preset.bm25_k,
    rerank_n: preset.rerank_n,
  };
}

async function saveRetrieval() {
  const target = chat.value;
  if (!target) return;
  try {
    const updated = await chatApi.patch(target.id, { retrieval: retrieval.value });
    if (chat.value?.id !== target.id) return;
    chat.value = updated;
    retrievalOpen.value = false;
    ElMessage.success("召回强度已保存，下一次提问生效");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  }
}

watch(
  () => [props.open, props.bookId] as const,
  ([open]) => {
    if (!open) return;
    void ensureChat().catch((err: unknown) => {
      ElMessage.error(err instanceof Error ? err.message : "打不开书灵");
    });
  },
  { immediate: true },
);
</script>

<template>
  <el-drawer v-model="visible" size="430px" :with-header="false">
    <div class="chat">
      <header class="chat-head">
        <div>
          <b>书灵</b>
          <span class="chat-mode-tag">{{ mode === "global" ? "全局模式" : "陪读模式" }}</span>
        </div>
        <div class="chat-head-actions">
          <button class="ghost tiny" @click="showHistory = !showHistory">
            {{ showHistory ? "关闭记录" : `记录（${chats.length}）` }}
          </button>
          <button class="ghost tiny" @click="emit('close')">收起</button>
        </div>
      </header>

      <!-- 历史记录：切换 / 新建 / 删除会话 -->
      <div v-if="showHistory" class="chat-history">
        <button class="ghost tiny" @click="createChat">＋ 新建对话</button>
        <ul>
          <li v-for="item in chats" :key="item.id" :class="{ on: item.id === chat?.id }">
            <button class="chat-history-open" @click="openChat(item)">
              <span>{{ item.title }}</span>
              <em>{{ when(item.updated_at) }}</em>
            </button>
            <button class="chat-history-del" title="删除这个会话" @click="removeChat(item)">✕</button>
          </li>
        </ul>
        <p v-if="!chats.length" class="chat-history-empty">还没有会话。</p>
      </div>

      <p v-if="!llmReady" class="chat-degraded">
        还没配对话模型，只能把检索到的原文列给你。去「模型供应商」配一个就能正常聊天了。
      </p>

      <ol ref="listRef" class="chat-list">
        <li
          v-for="item in messages"
          :key="item.id"
          :class="['bubble-row', item.role === 'user' ? 'from-user' : 'from-ai']"
        >
          <span v-if="item.role === 'assistant'" class="avatar">书</span>
          <div class="bubble">
            <button
              v-if="item.id > 0"
              class="bubble-del"
              title="删除这条消息"
              @click="removeMessage(item)"
            >
              ✕
            </button>
            <p class="bubble-text">
              <template v-for="(piece, index) in rich(item.content)" :key="index">
                <strong v-if="piece.bold">{{ piece.text }}</strong>
                <template v-else>{{ piece.text }}</template>
              </template>
            </p>
            <div v-if="(item.citations ?? []).length" class="bubble-cites">
              <button
                v-for="citation in item.citations ?? []"
                :key="citation.chunk_id"
                class="cite"
                :title="citation.quote"
                @click="emit('cite', citation)"
              >
                <!-- 全局模式下必须带书名：不然「[2] 第 40 章」看不出是哪本书 -->
                [{{ citation.n }}]
                <template v-if="mode === 'global' && citation.book_title">
                  《{{ citation.book_title }}》第 {{ citation.chapter_idx + 1 }} 章
                </template>
                <template v-else>第 {{ citation.chapter_idx + 1 }} 章</template>
              </button>
            </div>
          </div>
          <span v-if="item.role === 'user'" class="avatar me">我</span>
        </li>

        <li v-if="streaming" class="bubble-row from-ai">
          <span class="avatar">书</span>
          <div class="bubble">
            <p class="bubble-text">{{ liveText || "…" }}</p>
          </div>
        </li>
      </ol>

      <div class="chat-foot">
        <div class="chat-meta">
          <button class="ghost tiny" @click="showSteps = !showSteps">
            {{ showSteps ? "收起执行过程" : `执行过程（${steps.length} 步）` }}
          </button>
          <button class="ghost tiny" @click="retrievalOpen = true">召回强度</button>
          <span v-if="scopeText" class="chat-scope">范围：{{ scopeText }}</span>
        </div>

        <ul v-if="degradedLines.length" class="chat-notes">
          <li v-for="line in degradedLines" :key="line.text" :class="{ warn: line.warn }">
            {{ line.text }}
          </li>
        </ul>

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
            placeholder="问情节、问人物、问「刚才那段什么意思」…（Enter 发送）"
            @keydown="onKeydown"
          />
          <div class="chat-send">
            <div class="mode-switch">
              <button
                :class="{ on: mode === 'companion' }"
                :disabled="!hasBook"
                :title="hasBook ? '只看这本书、只到你读到的地方' : '先打开一本书才能用陪读模式'"
                @click="setMode('companion')"
              >
                陪读
              </button>
              <button
                :class="{ on: mode === 'global' }"
                title="在所有书里找答案，不限章号"
                @click="setMode('global')"
              >
                全局
              </button>
            </div>
            <button class="primary" :disabled="streaming || !question.trim()" @click="send">
              {{ streaming ? "回答中…" : "发送" }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <el-dialog v-model="retrievalOpen" title="召回强度" width="460px">
      <p class="retrieval-hint">
        越大越不容易漏，但更慢、更费：向量路与关键词路决定候选，重排条数决定「精排多少条」。
      </p>
      <div class="retrieval-presets">
        <button
          v-for="preset in RETRIEVAL_PRESETS"
          :key="preset.label"
          class="ghost"
          @click="applyPreset(preset)"
        >
          {{ preset.label }}
        </button>
      </div>
      <el-form label-width="110px">
        <el-form-item label="向量召回">
          <el-input-number v-model="retrieval.vector_k" :min="1" :max="200" />
          <span class="retrieval-unit">条</span>
        </el-form-item>
        <el-form-item label="BM25 召回">
          <el-input-number v-model="retrieval.bm25_k" :min="1" :max="200" />
          <span class="retrieval-unit">条（词级 / bigram 各一路）</span>
        </el-form-item>
        <el-form-item label="重排精排">
          <el-input-number v-model="retrieval.rerank_n" :min="1" :max="100" />
          <span class="retrieval-unit">条</span>
        </el-form-item>
      </el-form>
      <p class="retrieval-hint">
        重排每问只发 1 次请求，调大更准也更贵；没配重排时这个数不生效。保存后下一次提问生效。
      </p>
      <template #footer>
        <button class="ghost" @click="retrievalOpen = false">取消</button>
        <button class="ghost primary" @click="saveRetrieval">保存</button>
      </template>
    </el-dialog>
  </el-drawer>
</template>
