<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";

import { booksApi, type Book } from "@/api/books";
import { postJson } from "@/api/http";

/**
 * 成本预估。
 *
 * 2026-12-01 用户反馈后重排：
 * - 按「这本书的全文规模」估，不要求已经入库（旧版用 chunks 表，书刚上架时向量化为 0）；
 * - 控件按「上架入库 / 问答 / 插图」三组归类，每组标明走哪个模型；
 * - 摘要范围、生图范围各自独立，不再用一个「摘要按整本算」管所有事。
 */
interface CostItem {
  name: string;
  quantity: number;
  unit: string;
  tokens_in: number;
  tokens_out: number;
  calls: number;
  cost: number;
  note: string;
}
interface Estimate {
  currency: string;
  items: CostItem[];
  total: number;
  unknown: string[];
  assumptions: string[];
  models: Record<string, string>;
  book_chars: number;
  book_chapters: number;
  estimated_chunks: number;
  indexed_chunks: number;
  summary_chapters: number;
  image_chapters: number;
  tts_chars: number;
}

const books = ref<Book[]>([]);
const bookId = ref<number | null>(null);

// 上架入库
const withEmbedding = ref(true);
const withSummary = ref(true);
const summaryAll = ref(false);
// 问答
const questions = ref(10);
const withRerank = ref(true);
// 插图
const withImages = ref(false);
const imagesAll = ref(false);
const imagesPerChapter = ref(1);
const withUpscale = ref(false);
// 朗读
const withTts = ref(false);
const ttsAll = ref(false);
// 摘要版本：轻量只写梗概，输出费约省 80%
const summaryMode = ref<"full" | "lite">("full");

const estimate = ref<Estimate | null>(null);
const loading = ref(false);

const props = withDefaults(defineProps<{ refreshKey?: number }>(), { refreshKey: 0 });
watch(
  () => props.refreshKey,
  () => void refresh(),
);

const currentBook = computed(() => books.value.find((book) => book.id === bookId.value) ?? null);
const priced = computed(() => (estimate.value?.items ?? []).some((item) => item.cost > 0));

function amount(cost: number): string {
  if (cost <= 0) return "—";
  return cost < 0.01 ? `¥${cost.toFixed(4)}` : `¥${cost.toFixed(2)}`;
}
function num(value: number): string {
  return value ? value.toLocaleString() : "—";
}
function wan(chars: number): string {
  return chars ? `${(chars / 10_000).toFixed(1)} 万字` : "—";
}

async function refresh() {
  loading.value = true;
  try {
    estimate.value = await postJson<Estimate>("/api/cost/estimate", {
      book_id: bookId.value,
      with_embedding: withEmbedding.value,
      with_summary: withSummary.value,
      summary_whole_book: summaryAll.value,
      summary_mode: summaryMode.value,
      questions: questions.value,
      with_rerank: withRerank.value,
      with_images: withImages.value,
      images_whole_book: imagesAll.value,
      images_per_chapter: imagesPerChapter.value,
      with_upscale: withUpscale.value,
      with_tts: withTts.value,
      tts_whole_book: ttsAll.value,
    });
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "预估失败");
  } finally {
    loading.value = false;
  }
}

onMounted(async () => {
  books.value = await booksApi.list();
  bookId.value = books.value[0]?.id ?? null;
  await refresh();
});

watch(
  [
    bookId,
    withEmbedding,
    withSummary,
    summaryAll,
    summaryMode,
    questions,
    withRerank,
    withImages,
    imagesAll,
    imagesPerChapter,
    withUpscale,
    withTts,
    ttsAll,
  ],
  () => void refresh(),
);
</script>

<template>
  <section v-loading="loading" class="cost">
    <header class="cost-head">
      <div>
        <h2>成本预估</h2>
        <p class="cost-sub">
          按这本书的<b>全文规模</b>估：刚上架、还没入库也能算。单价来自「模型供应商」里填的
          pricing，没填的部分会列进「未计入」。
        </p>
      </div>
      <div class="cost-total">
        <span class="cost-total-label">本次估算</span>
        <b v-if="priced">{{ amount(estimate?.total ?? 0) }}</b>
        <b v-else class="unpriced">未定价</b>
      </div>
    </header>

    <div class="cost-book">
      <label class="field">
        <span>书</span>
        <select v-model="bookId">
          <option :value="null">（不指定）</option>
          <option v-for="book in books" :key="book.id" :value="book.id">{{ book.title }}</option>
        </select>
      </label>
      <p v-if="currentBook" class="cost-book-meta">
        《{{ currentBook.title }}》{{ currentBook.chapter_count }} 章 · {{ wan(currentBook.total_chars) }}
        <template v-if="estimate">
          · 全书约 {{ estimate.estimated_chunks.toLocaleString() }} 块
          <em>（已入库 {{ estimate.indexed_chunks.toLocaleString() }} 块，不影响本次预估）</em>
        </template>
      </p>
      <p v-else class="cost-book-meta">不选书时只能估问答与重排；向量化、摘要、插图会按 0 计。</p>
    </div>

    <div class="cost-groups">
      <section class="cost-group">
        <header class="cost-group-head">
          <h3>① 上架入库</h3>
          <span class="cost-badge">Embedding + 摘要 LLM</span>
        </header>
        <p class="cost-models">
          向量化：<b>{{ estimate?.models.embed || "…" }}</b><br />
          章节摘要：<b>{{ estimate?.models.llm || "…" }}</b>
        </p>
        <div class="cost-row">
          <label class="check"><input v-model="withEmbedding" type="checkbox" />建向量索引</label>
          <label class="check"><input v-model="withSummary" type="checkbox" />生成章节摘要</label>
          <label class="field inline">
            <span>摘要范围</span>
            <select v-model="summaryAll" :disabled="!withSummary">
              <option :value="false">前 10 章</option>
              <option :value="true">全书</option>
            </select>
          </label>
          <label class="field inline">
            <span>摘要版本</span>
            <select v-model="summaryMode" :disabled="!withSummary">
              <option value="full">完整（含人物/场景）</option>
              <option value="lite">轻量（只写梗概）</option>
            </select>
          </label>
        </div>
        <p class="cost-note">
          向量化按全书字数估；摘要默认只跑前 10 章，选「全书」才是逐章 LLM 调用。
          轻量版输出按 0.5K tokens/章估，比完整版省约 80% 输出费，但不产出角色卡与场景卡。
        </p>
      </section>

      <section class="cost-group">
        <header class="cost-group-head">
          <h3>② 问答</h3>
          <span class="cost-badge">LLM + 重排</span>
        </header>
        <p class="cost-models">
          回答：<b>{{ estimate?.models.llm || "…" }}</b><br />
          重排：<b>{{ estimate?.models.rerank || "…" }}</b>
        </p>
        <div class="cost-row">
          <label class="field inline">
            <span>问题数</span>
            <input v-model.number="questions" type="number" min="0" max="10000" />
          </label>
          <label class="check"><input v-model="withRerank" type="checkbox" />含重排</label>
        </div>
        <p class="cost-note">每次提问 1 次回答 + 1 次重排（重排按千次请求计价）。</p>
      </section>

      <section class="cost-group">
        <header class="cost-group-head">
          <h3>③ 插图</h3>
          <span class="cost-badge">图像模型 + 可选超分</span>
        </header>
        <p class="cost-models">生图：<b>{{ estimate?.models.image || "…" }}</b></p>
        <div class="cost-row">
          <label class="check"><input v-model="withImages" type="checkbox" />生成插图</label>
          <label class="field inline">
            <span>每章张数</span>
            <input
              v-model.number="imagesPerChapter"
              type="number"
              min="0"
              max="4"
              :disabled="!withImages"
            />
          </label>
          <label class="check">
            <input v-model="withUpscale" type="checkbox" :disabled="!withImages" />超分到 4K
          </label>
          <label class="field inline">
            <span>生图范围</span>
            <select v-model="imagesAll" :disabled="!withImages">
              <option :value="false">前 10 章</option>
              <option :value="true">全书</option>
            </select>
          </label>
        </div>
        <p class="cost-note">张数 = 章数 × 每章张数；不勾就不会产生图像费用。</p>
      </section>

      <section class="cost-group">
        <header class="cost-group-head">
          <h3>④ 朗读</h3>
          <span class="cost-badge">TTS · 按字符</span>
        </header>
        <p class="cost-models">合成：<b>{{ estimate?.models.tts || "…" }}</b></p>
        <div class="cost-row">
          <label class="check"><input v-model="withTts" type="checkbox" />合成朗读音频</label>
          <label class="field inline">
            <span>朗读范围</span>
            <select v-model="ttsAll" :disabled="!withTts">
              <option :value="false">前 10 章</option>
              <option :value="true">全书</option>
            </select>
          </label>
        </div>
        <p class="cost-note">
          按正文字符数 × 元 / 百万字符；只算合成，不含试听与重合成。播放器走 Edge-TTS 时不收费。
        </p>
      </section>
    </div>

    <table v-if="estimate" class="cost-table">
      <thead>
        <tr>
          <th class="col-name">项目</th>
          <th class="col-qty">数量</th>
          <th class="col-tokens">tokens（入 / 出）</th>
          <th class="col-money">金额</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in estimate.items" :key="item.name">
          <td class="col-name">
            <span class="item-name">{{ item.name }}</span>
            <em v-if="item.note">{{ item.note }}</em>
          </td>
          <td class="col-qty">{{ item.quantity.toLocaleString() }} {{ item.unit }}</td>
          <td class="col-tokens">{{ num(item.tokens_in) }} / {{ num(item.tokens_out) }}</td>
          <td class="col-money" :class="{ unpriced: item.cost <= 0 }">{{ amount(item.cost) }}</td>
        </tr>
      </tbody>
      <tfoot>
        <tr>
          <td class="col-name">合计</td>
          <td class="col-qty"></td>
          <td class="col-tokens"></td>
          <td class="col-money" :class="{ unpriced: !priced }">
            {{ priced ? amount(estimate.total) : "未定价" }}
          </td>
        </tr>
      </tfoot>
    </table>

    <div v-if="estimate?.unknown.length" class="cost-unknown">
      <b>未计入 {{ estimate.unknown.length }} 项</b>
      <ul>
        <li v-for="line in estimate.unknown" :key="line">{{ line }}</li>
      </ul>
    </div>

    <details v-if="estimate" class="cost-assumptions">
      <summary>估算口径</summary>
      <ul>
        <li v-for="line in estimate.assumptions" :key="line">{{ line }}</li>
      </ul>
    </details>

    <p class="cost-tip">
      <b>提示</b>
      AI 成本偏高，有条件的话建议改用本地部署的模型。
      只要本地服务提供 OpenAI 兼容接口（例如 Ollama、LM Studio、vLLM 常见的
      <code>http://127.0.0.1:11434/v1</code>），在「模型供应商」里新增一条、把地址填进去即可，
      调用不产生费用、数据也不出本机。
      <em>代价：本地小模型（7B–14B）在中文长文本理解上明显弱于云端大模型，回答会更慢更浅。</em>
    </p>
  </section>
</template>
