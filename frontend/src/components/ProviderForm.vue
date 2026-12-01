<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";

import { providersApi, type Provider, type ProviderIn, type ProviderUpdate } from "@/api/providers";

/**
 * 供应商表单（新建 / 编辑）。
 *
 * 两条界面规则：
 * 1. **密钥只写不读**：编辑时输入框永远为空，占位提示「已保存（sk-3****aMKG）」；
 *    不填 = 不改，填了才覆盖。这是接口的约定，也是防止密钥在页面上被看走样。
 * 2. **能力上限能识别就自动填**：点「拉模型」后，若网关自报了上下文/最大输出就写进表单；
 *    没自报就留空，提示需要手填——绝不猜数字。
 */
const props = defineProps<{ open: boolean; kind: string; editing: Provider | null }>();
const emit = defineEmits<{ close: []; saved: [] }>();

const PROTOCOLS: Record<string, string[]> = {
  llm: ["openai"],
  embed: ["openai"],
  rerank: ["openai", "siliconflow", "cohere", "dashscope"],
  tts: ["openai"],
  image: ["openai"],
};

const KIND_LABEL: Record<string, string> = {
  llm: "对话模型（LLM）",
  embed: "向量化（Embedding）",
  rerank: "重排（Rerank）",
  tts: "语音合成（TTS）",
  image: "图像生成",
};

/**
 * 计价字段。字段名严格沿用需求 §3.10（`input_per_1m` / `output_per_1m` / `per_1m_tokens` /
 * `per_1k_requests` / `per_1m_chars` / `per_image`），M4 加生图、TTS 计价时直接在这里补一行即可。
 * 留空 = 该项不参与计算（成本预估会把它列进「未计入」，不假装免费）。
 */
const PRICE_FIELDS: Record<string, { key: string; label: string; hint?: string }[]> = {
  llm: [
    { key: "input_per_1m", label: "输入价（元 / 百万 tokens）" },
    { key: "output_per_1m", label: "输出价（元 / 百万 tokens）" },
    { key: "cached_input_per_1m", label: "缓存输入价", hint: "留空 = 同输入价" },
    { key: "cached_output_per_1m", label: "缓存输出价", hint: "留空 = 同输出价" },
  ],
  embed: [{ key: "per_1m_tokens", label: "向量化价（元 / 百万 tokens）" }],
  rerank: [{ key: "per_1k_requests", label: "重排价（元 / 千次请求）" }],
  tts: [{ key: "per_1m_chars", label: "合成价（元 / 百万字符）" }],
  image: [
    { key: "per_image", label: "生图价（元 / 张）" },
    { key: "upscale_per_image", label: "放大价（元 / 张）" },
  ],
};

const form = ref<ProviderIn>({ kind: "llm", name: "", protocol: "openai", base_url: "", model: "" });
const apiKey = ref("");
const models = ref<string[]>([]);
const modelQuery = ref("");
const limitsDetected = ref<boolean | null>(null);
const loadingModels = ref(false);
const saving = ref(false);

/**
 * 图像能力开关（需求 §3.9）。
 * `image_edit`（能改图/图生图）还能从模型名保守推断；
 * `reference_lock`（锁参考图）**探测不出来**，只认这里显式勾选，绝不自动打开。
 */
const caps = ref({ image_edit: false, reference_lock: false });

const MOSS_PRESET = { base_url: "http://127.0.0.1:8188/v1", hint: "本地 MOSS-Image 预设" };

function applyMossPreset() {
  form.value.base_url = MOSS_PRESET.base_url;
  form.value.protocol = "openai";
  if (!form.value.name) form.value.name = "MOSS-Image（本地）";
  ElMessage.info("已填入本地 MOSS 地址：先部署并启动 MOSS，再点「体检」验证连通");
}

/** 当前能力的计价字段，以及用户填的值（空 = 未定价）。 */
const priceFields = computed(() => PRICE_FIELDS[props.kind] ?? []);
const priceValues = ref<Record<string, number | undefined>>({});

const isEdit = computed(() => props.editing !== null);
const protocols = computed(() => PROTOCOLS[props.kind] ?? ["openai"]);

/**
 * 模型过滤：按空格分词，全部命中才算匹配（`qwen 7b` 能同时缩小到 7b 的 qwen）。
 * 有些网关一次返回 190+ 个模型（实测 embedding 那个地址就是），不给搜索等于不能用。
 */
const filteredModels = computed(() => {
  const terms = modelQuery.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return models.value;
  return models.value.filter((name) => {
    const lower = name.toLowerCase();
    return terms.every((term) => lower.includes(term));
  });
});

function pickFirstMatch() {
  const first = filteredModels.value[0];
  if (first) form.value.model = first;
}

watch(
  () => [props.open, props.editing, props.kind] as const,
  ([open, editing, kind]) => {
    if (!open) return;
    apiKey.value = "";
    models.value = [];
    modelQuery.value = "";
    limitsDetected.value = null;
    form.value = editing
      ? {
          kind: kind as ProviderIn["kind"],
          name: editing.name,
          protocol: editing.protocol,
          base_url: editing.base_url,
          model: editing.model,
          context_window: editing.context_window ?? undefined,
          max_output_tokens: editing.max_output_tokens ?? undefined,
          is_default: editing.is_default,
        }
      : { kind: kind as ProviderIn["kind"], name: "", protocol: "openai", base_url: "", model: "" };

    const pricing = (editing?.pricing ?? {}) as Record<string, number>;
    priceValues.value = Object.fromEntries(
      Object.entries(pricing).filter(([, value]) => typeof value === "number"),
    ) as Record<string, number>;

    const capabilities = (editing?.capabilities ?? {}) as Record<string, boolean>;
    caps.value = {
      image_edit: Boolean(capabilities.image_edit),
      reference_lock: Boolean(capabilities.reference_lock),
    };
  },
  { immediate: true },
);

/** 图像能力：text_to_image 只要配了模型就成立，另外两个由用户勾。 */
function buildCapabilities(): Record<string, boolean> {
  if (props.kind !== "image") return {};
  return { text_to_image: true, ...caps.value };
}

/** 只把填了的框放进 pricing，空着的不提交（否则会被当成 0 元）。 */
function buildPricing(): Record<string, number> {
  const pricing: Record<string, number> = {};
  for (const field of priceFields.value) {
    const value = priceValues.value[field.key];
    if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
      pricing[field.key] = value;
    }
  }
  return pricing;
}

async function fetchModels() {
  if (!props.editing) {
    ElMessage.info("先保存一次，再来拉模型列表");
    return;
  }
  loadingModels.value = true;
  try {
    const result = await providersApi.models(props.editing.id);
    models.value = (result.models ?? []).map((item) => item.id);
    limitsDetected.value = result.limits_detected;
    const hit = (result.models ?? []).find((item) => item.id === form.value.model);
    if (hit?.context_window) form.value.context_window = hit.context_window;
    if (hit?.max_output_tokens) form.value.max_output_tokens = hit.max_output_tokens;
    ElMessage.success(`拿到 ${models.value.length} 个模型`);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "拉取模型列表失败");
  } finally {
    loadingModels.value = false;
  }
}

async function save() {
  saving.value = true;
  try {
    if (props.editing) {
      const patch: ProviderUpdate = {
        name: form.value.name,
        protocol: form.value.protocol,
        base_url: form.value.base_url,
        model: form.value.model,
        context_window: form.value.context_window ?? null,
        max_output_tokens: form.value.max_output_tokens ?? null,
        pricing: buildPricing(),
        capabilities: buildCapabilities(),
      };
      // 不填 = 不改密钥；填了才提交
      if (apiKey.value) patch.api_key = apiKey.value;
      await providersApi.update(props.editing.id, patch);
    } else {
      await providersApi.create({
        ...form.value,
        api_key: apiKey.value,
        pricing: buildPricing(),
        capabilities: buildCapabilities(),
      });
    }
    ElMessage.success(isEdit.value ? "已保存" : "已添加");
    emit("saved");
    emit("close");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <el-drawer :model-value="open" :title="isEdit ? '编辑供应商' : `新增${KIND_LABEL[kind]}`" size="460px" @update:model-value="emit('close')">
    <div class="pv-form">
      <label>名称<input v-model="form.name" placeholder="随便起，便于区分" /></label>

      <label v-if="protocols.length > 1">
        协议
        <select v-model="form.protocol">
          <option v-for="item in protocols" :key="item" :value="item">{{ item }}</option>
        </select>
      </label>

      <label>
        base_url
        <input v-model="form.base_url" placeholder="https://网关/v1" />
      </label>

      <div v-if="kind === 'image'" class="pv-models">
        <button type="button" class="ghost" @click="applyMossPreset">{{ MOSS_PRESET.hint }}</button>
        <span class="pv-inline-hint">
          MOSS 不随项目分发（AGENTS.md §2.4），需要你自行部署；地址不通时插图降级成场景卡。
        </span>
      </div>

      <label>
        模型
        <input v-model="form.model" placeholder="模型名" />
      </label>

      <div class="pv-models">
        <button class="ghost" :disabled="loadingModels || !isEdit" @click="fetchModels">
          {{ loadingModels ? "拉取中…" : models.length ? `重新拉取（现有 ${models.length} 个）` : "拉取模型列表" }}
        </button>
        <span v-if="!isEdit" class="pv-inline-hint">先保存一次，才能向这个地址拉模型列表</span>
      </div>

      <!-- 之前用的是 <datalist>：只有打字才弹建议，点一下什么都不出，等于把可选项藏起来了 -->
      <div v-if="models.length" class="pv-model-filter">
        <input
          v-model="modelQuery"
          type="search"
          placeholder="搜索模型名，可空格分词（回车选第一个）"
          @keydown.enter.prevent="pickFirstMatch"
        />
        <span class="pv-inline-hint">匹配 {{ filteredModels.length }} / {{ models.length }}</span>
      </div>

      <ul v-if="filteredModels.length" class="pv-model-list">
        <li
          v-for="item in filteredModels"
          :key="item"
          :class="{ on: item === form.model }"
          @click="form.model = item"
        >
          {{ item }}
        </li>
      </ul>

      <p v-if="models.length && !filteredModels.length" class="pv-hint">
        没有匹配「{{ modelQuery }}」的模型，换个关键词试试。
      </p>
      <p v-else-if="models.length && !modelQuery.trim()" class="pv-hint">
        共 {{ models.length }} 个，点一条即可选中；也可以用上面的搜索框缩小范围。
      </p>
      <p v-else-if="limitsDetected === false" class="pv-hint">
        网关没自报能力上限，下面两项请手动填。
      </p>
      <p v-else-if="limitsDetected" class="pv-hint">已自动填入识别到的上下文 / 输出上限。</p>

      <label>
        最大上下文
        <input v-model.number="form.context_window" type="number" min="1" placeholder="留空 = 未知" />
      </label>
      <label>
        最大输出
        <input v-model.number="form.max_output_tokens" type="number" min="1" placeholder="留空 = 未知" />
      </label>

      <label>
        API Key
        <input
          v-model="apiKey"
          type="password"
          autocomplete="new-password"
          :placeholder="isEdit ? `已保存（${editing?.api_key_masked}），留空不改` : '本地服务可留空'"
        />
      </label>

      <p class="pv-hint">密钥只写不读：这里永远不会显示明文，接口也只回打码值。</p>

      <fieldset v-if="kind === 'image'" class="pv-pricing">
        <legend>能力（决定插图的一致性档位）</legend>
        <label class="pv-check">
          <input v-model="caps.image_edit" type="checkbox" />
          支持改图 / 图生图（image_edit）
        </label>
        <label class="pv-check">
          <input v-model="caps.reference_lock" type="checkbox" />
          允许锁定参考图（reference_lock，强一致）
        </label>
        <p class="pv-hint">
          这项探测不出来，只能手动勾。都不勾 = 氛围插画（不画人脸）；勾得越多越像同一角色，越容易画失败。
        </p>
      </fieldset>

      <fieldset v-if="priceFields.length" class="pv-pricing">
        <legend>计价</legend>
        <div class="pv-pricing-grid">
          <label v-for="field in priceFields" :key="field.key">
            {{ field.label }}
            <input
              v-model.number="priceValues[field.key]"
              type="number"
              min="0"
              step="0.1"
              :placeholder="field.hint ?? '留空 = 未定价'"
            />
          </label>
        </div>
        <p class="pv-hint">
          只用于「成本预估」，不影响真实扣费。填了才会算出金额；没填的项会列进「未计入」。
        </p>
      </fieldset>

      <div class="pv-actions">
        <button class="primary" :disabled="saving" @click="save">{{ saving ? "保存中…" : "保存" }}</button>
        <button class="ghost" @click="emit('close')">取消</button>
      </div>
    </div>
  </el-drawer>
</template>
