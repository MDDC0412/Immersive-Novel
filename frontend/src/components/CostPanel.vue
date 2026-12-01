<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";

import { booksApi, type Book } from "@/api/books";
import { postJson } from "@/api/http";

/** 成本预估面板：开关一变就重算，未计入项必须列出来（AGENTS.md §5）。 */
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
const wholeBook = ref(false);
const estimate = ref<Estimate | null>(null);
const loading = ref(false);

async function refresh() {
  loading.value = true;
  try {
    estimate.value = await postJson<Estimate>("/api/cost/estimate", {
      book_id: bookId.value,
      questions: questions.value,
      with_summary: withSummary.value,
      with_rerank: withRerank.value,
      whole_book: wholeBook.value,
    });
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "预估失败");
  } finally {
    loading.value = false;
  }
}

function money(value: number): string {
  if (!value) return "—";
  return value < 0.01 ? `¥${value.toFixed(4)}` : `¥${value.toFixed(2)}`;
}

onMounted(async () => {
  books.value = await booksApi.list();
  bookId.value = books.value[0]?.id ?? null;
  await refresh();
});

watch([bookId, questions, withSummary, withRerank, wholeBook], () => void refresh());
</script>

<template>
  <section v-loading="loading" class="cost">
    <div class="cost-head">
      <h2>成本预估</h2>
      <span class="cost-total">{{ money(estimate?.total ?? 0) }}</span>
    </div>

    <div class="cost-controls">
      <label>
        书
        <select v-model="bookId">
          <option :value="null">（任意）</option>
          <option v-for="book in books" :key="book.id" :value="book.id">{{ book.title }}</option>
        </select>
      </label>
      <label>
        问题数
        <input v-model.number="questions" type="number" min="0" max="10000" />
      </label>
      <label class="check"><input v-model="withSummary" type="checkbox" /> 含章节摘要</label>
      <label class="check"><input v-model="withRerank" type="checkbox" /> 含重排</label>
      <label class="check"><input v-model="wholeBook" type="checkbox" /> 摘要按整本算</label>
    </div>

    <table v-if="estimate" class="cost-table">
      <thead>
        <tr><th>项目</th><th>数量</th><th>tokens（入 / 出）</th><th>金额</th></tr>
      </thead>
      <tbody>
        <tr v-for="item in estimate.items" :key="item.name">
          <td>{{ item.name }}<em>{{ item.note }}</em></td>
          <td>{{ item.quantity }} {{ item.unit }}</td>
          <td>{{ item.tokens_in.toLocaleString() }} / {{ item.tokens_out.toLocaleString() }}</td>
          <td>{{ money(item.cost) }}</td>
        </tr>
      </tbody>
    </table>

    <div v-if="estimate?.unknown.length" class="cost-unknown">
      <b>未计入</b>
      <ul>
        <li v-for="line in estimate.unknown" :key="line">{{ line }}</li>
      </ul>
    </div>

    <ul v-if="estimate" class="cost-assumptions">
      <li v-for="line in estimate.assumptions" :key="line">{{ line }}</li>
    </ul>
  </section>
</template>
