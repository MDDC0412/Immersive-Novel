<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { ArrowLeft, Connection, Delete, Edit, Plus } from "@element-plus/icons-vue";

import { providersApi, type Provider } from "@/api/providers";
import CostPanel from "@/components/CostPanel.vue";
import ProviderForm from "@/components/ProviderForm.vue";
import GithubLink from "@/components/GithubLink.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";
import { useCapabilityStore } from "@/stores/capability";

/**
 * 模型供应商配置页。
 *
 * 早期只能靠 `.env` 配、改完还得重启；这个页面把「加/改/删/体检」搬到界面上，
 * 换模型、换思考强度都不用碰文件。
 */
const router = useRouter();
const capability = useCapabilityStore();

const KINDS: { key: string; label: string; hint: string }[] = [
  { key: "llm", label: "对话模型", hint: "章节摘要、问答生成；没有它这些能力整体降级" },
  { key: "embed", label: "向量化", hint: "语义检索；没有它只剩关键词检索" },
  { key: "rerank", label: "重排", hint: "可选；没有它就走 RRF 排序" },
  { key: "tts", label: "语音合成", hint: "朗读；没有它用 Edge-TTS / 浏览器朗读" },
  { key: "image", label: "图像生成", hint: "插图用" },
];

const providers = ref<Provider[]>([]);
const loading = ref(false);
const checking = ref<number | null>(null);
/** 供应商一改（尤其改了单价），成本预估就得重算——用它给子组件发个信号。 */
const priceVersion = ref(0);

const formOpen = ref(false);
const formKind = ref("llm");
const editing = ref<Provider | null>(null);

const groups = computed(() =>
  KINDS.map((kind) => ({
    ...kind,
    items: providers.value.filter((item) => item.kind === kind.key),
    state: capability.snapshot?.providers?.[kind.key],
  })),
);

/** 首页那个「模型配置」按钮进来，先让人一眼看到「已配几类、还缺什么」。 */
const configuredCount = computed(() => groups.value.filter((group) => group.items.length).length);
const missingKinds = computed(() =>
  groups.value.filter((group) => !group.items.length).map((group) => group.label),
);

const PRICE_LABEL: Record<string, string> = {
  input_per_1m: "输入",
  output_per_1m: "输出",
  cached_input_per_1m: "缓存输入",
  cached_output_per_1m: "缓存输出",
  per_1m_tokens: "向量化",
  per_1k_requests: "重排",
  per_1m_chars: "合成",
  per_image: "生图",
  upscale_per_image: "放大",
};
const PRICE_UNIT: Record<string, string> = {
  per_1k_requests: "元 / 千次请求",
  per_1m_chars: "元 / 百万字符",
  per_image: "元 / 张",
  upscale_per_image: "元 / 张",
};

/** 卡片上的一行单价摘要；没填就整行不显示，不留一个空壳。 */
function priceLine(pricing: Record<string, unknown> | undefined): string {
  if (!pricing) return "";
  const filled = Object.entries(pricing).filter(([, value]) => typeof value === "number");
  if (!filled.length) return "";
  const parts = filled.map(
    ([key, value]) => `${PRICE_LABEL[key] ?? key} ¥${value as number}`,
  );
  const unit = filled.map(([key]) => PRICE_UNIT[key]).find(Boolean) ?? "元 / 百万 tokens";
  return `单价 ${parts.join(" / ")}（${unit}）`;
}

async function refresh() {
  loading.value = true;
  try {
    providers.value = await providersApi.list();
    await capability.load();
    priceVersion.value += 1;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取供应商失败");
  } finally {
    loading.value = false;
  }
}

function create(kind: string) {
  formKind.value = kind;
  editing.value = null;
  formOpen.value = true;
}

function edit(provider: Provider) {
  formKind.value = provider.kind;
  editing.value = provider;
  formOpen.value = true;
}

async function check(provider: Provider) {
  checking.value = provider.id;
  try {
    const updated = await providersApi.check(provider.id);
    const result = updated.last_check;
    if (result?.ok) {
      ElMessage.success(`${result.latency_ms ?? "?"} ms · ${result.detail}`);
    } else {
      ElMessage.error(result?.detail ?? "体检未通过");
    }
    await refresh();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "体检失败");
  } finally {
    checking.value = null;
  }
}

async function remove(provider: Provider) {
  try {
    await ElMessageBox.confirm(`删除「${provider.name || provider.model}」？`, "确认删除", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  await providersApi.remove(provider.id);
  ElMessage.success("已删除");
  await refresh();
}

async function makeDefault(provider: Provider) {
  await providersApi.update(provider.id, { is_default: true });
  await refresh();
}

onMounted(() => void refresh());
</script>

<template>
  <div class="providers">
    <header class="shelf-head">
      <div class="brand">
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>模型供应商</h1>
        <p class="sub">密钥加密存库、接口只回打码值；改完立即生效，不用重启。</p>
      </div>
      <div class="tools">
        <GithubLink />
        <ThemeToggle />
        <button class="ghost" @click="router.push({ name: 'shelf' })">
          <el-icon><ArrowLeft /></el-icon>
          书架
        </button>
      </div>
    </header>

    <p class="pv-summary">
      已配置 <b>{{ configuredCount }} / {{ groups.length }}</b> 类
      <template v-if="missingKinds.length">
        · 还缺：{{ missingKinds.join("、") }}
      </template>
    </p>

    <div v-loading="loading" class="pv-groups">
      <section
        v-for="group in groups"
        :key="group.key"
        class="pv-group"
        :class="{ empty: !group.items.length }"
      >
        <div class="pv-group-head">
          <h2>
            {{ group.label }}
            <span class="pv-state" :class="group.state?.state">{{ group.state?.state ?? "missing" }}</span>
          </h2>
          <button class="ghost" @click="create(group.key)">
            <el-icon><Plus /></el-icon>
            新增
          </button>
        </div>
        <p class="pv-hint">{{ group.hint }}</p>

        <article v-for="item in group.items" :key="item.id" class="pv-card">
          <div class="pv-card-head">
            <b>{{ item.name || item.model }}</b>
            <span v-if="item.is_default" class="pv-default">默认</span>
          </div>
          <p class="pv-line">模型 {{ item.model }}</p>
          <p class="pv-line">{{ item.protocol }} · {{ item.base_url }}</p>
          <p class="pv-line">
            密钥 {{ item.api_key_masked || "（未设）" }}
            <template v-if="item.context_window"> · 上下文 {{ item.context_window.toLocaleString() }}</template>
            <template v-if="item.max_output_tokens"> · 最大输出 {{ item.max_output_tokens.toLocaleString() }}</template>
          </p>
          <p v-if="priceLine(item.pricing)" class="pv-line">{{ priceLine(item.pricing) }}</p>
          <p v-if="item.last_check" class="pv-line" :class="{ warn: !item.last_check.ok }">
            体检 {{ item.last_check.ok ? "通过" : "未通过" }} · {{ item.last_check.latency_ms ?? "?" }} ms ·
            {{ item.last_check.detail }}
          </p>
          <div class="pv-card-actions">
            <button class="ghost" :disabled="checking === item.id" @click="check(item)">
              <el-icon><Connection /></el-icon>
              {{ checking === item.id ? "体检中…" : "体检" }}
            </button>
            <button class="ghost" @click="edit(item)">
              <el-icon><Edit /></el-icon>
              编辑
            </button>
            <button v-if="!item.is_default" class="ghost" @click="makeDefault(item)">设为默认</button>
            <button class="ghost danger" @click="remove(item)">
              <el-icon><Delete /></el-icon>
              删除
            </button>
          </div>
        </article>

        <p v-if="!group.items.length" class="pv-empty">
          还没有配置。{{ group.key === "llm" || group.key === "embed" ? "没有它相关能力会降级（不会崩）。" : "" }}
        </p>
      </section>
    </div>

    <ProviderForm
      :open="formOpen"
      :kind="formKind"
      :editing="editing"
      @close="formOpen = false"
      @saved="refresh"
    />

    <CostPanel :refresh-key="priceVersion" />
  </div>
</template>
