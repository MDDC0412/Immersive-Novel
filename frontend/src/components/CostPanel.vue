<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";

import { booksApi, type Book } from "@/api/books";
import { postJson } from "@/api/http";

/**
 * 成本预估。
 *
 * 排版上刻意做成「账单」的样子：项目一栏、数字右对齐且等宽、备注压成灰色小字，
 * 这样一列数字扫下去是齐的。合计单独一行，未计入项用朱色竖线标出来——
 * 「没算进去的钱」比算出来的钱更值得被看见。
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
}

const books = ref<Book[]>([]);
const bookId = ref<number | null>(null);
const questions = ref(10);
const withSummary = ref(true);
const withRerank = ref(true);
const withImages = ref(false);
const imagesPerChapter = ref(1);
const withUpscale = ref(false);
const wholeBook = ref(false);
const estimate = ref<Estimate | null>(null);
const loading = ref(false);

// 供应商那边保存了单价之后要让面板重算：父组件把 refreshKey 加一即可
const props = withDefaults(defineProps<{ refreshKey?: number }>(), { refreshKey: 0 });
watch(
  () => props.refreshKey,
  () => void refresh(),
);

/** 有没有任何一项真的算出钱（都没填单价时是 false）。 */
const priced = computed(() => (estimate.value?.items ?? []).some((item) => item.cost > 0));

function amount(cost: number): string {
  if (cost <= 0) return "—";
  return cost < 0.01 ? `¥${cost.toFixed(4)}` : `¥${cost.toFixed(2)}`;
}

function num(value: number): string {
  return value ? value.toLocaleString() : "—";
}

async function refresh() {
  loading.value = true;
  try {
    estimate.value = await postJson<Estimate>("/api/cost/estimate", {
      book_id: bookId.value,
      questions: questions.value,
      with_summary: withSummary.value,
      with_rerank: withRerank.value,
      with_images: withImages.value,
      images_per_chapter: imagesPerChapter.value,
      with_upscale: withUpscale.value,
      whole_book: wholeBook.value,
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
  [bookId, questions, withSummary, withRerank, withImages, imagesPerChapter, withUpscale, wholeBook],
  () => void refresh(),
);
</script>

<template>
  <section v-loading="loading" class="cost">
    <header class="cost-head">
      <div>
        <h2>成本预估</h2>
        <p class="cost-sub">
          按已索引的内容与当前开关估算一次调用要花多少钱。单价来自「模型供应商」里填的
          pricing，没填的部分会明确列在下面。
        </p>
      </div>
      <div class="cost-total">
        <span class="cost-total-label">本次估算</span>
        <b v-if="priced">{{ amount(estimate?.total ?? 0) }}</b>
        <b v-else class="unpriced">未定价</b>
      </div>
    </header>

    <div class="cost-controls">
      <label class="field">
        <span>书</span>
        <select v-model="bookId">
          <option :value="null">（不指定）</option>
          <option v-for="book in books" :key="book.id" :value="book.id">{{ book.title }}</option>
        </select>
      </label>
      <label class="field narrow">
        <span>问题数</span>
        <input v-model.number="questions" type="number" min="0" max="10000" />
      </label>
      <label class="check"><input v-model="withSummary" type="checkbox" />含章节摘要</label>
      <label class="check"><input v-model="withRerank" type="checkbox" />含重排</label>
      <label class="check"><input v-model="withImages" type="checkbox" />含插图</label>
      <label class="field narrow">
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
        <input v-model="withUpscale" type="checkbox" :disabled="!withImages" />含超分
      </label>
      <label class="check"><input v-model="wholeBook" type="checkbox" />摘要按整本算</label>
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
      </tfoot>    </table>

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
