<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  CopyDocument,
  Download,
  EditPen,
  MagicStick,
  Refresh,
  User,
  View,
} from "@element-plus/icons-vue";

import { imagesApi, type ImageProvider, type ImageStatus, type SceneOut } from "@/api/images";
import { charactersApi, type Character } from "@/api/characters";

/**
 * 场景卡抽屉：把「这一章该画哪几幕」摊开给用户看。
 *
 * 三件事按重要性排序：
 * 1. **能力先说清楚**：没配置图像模型时只出场景卡 + 可复制的提示词，绝不显示「失败」吓人；
 * 2. **额度可控**：默认只跑当前章 + 下一章，每章张数上限 >3 时明确提醒；
 * 3. **失败不阻塞**：占位卡里写清原因，阅读器照常能读。
 */
const props = defineProps<{
  bookId: number;
  chapterIdx: number;
  chapterTitle: string;
  scenes: SceneOut[];
  status: ImageStatus | null;
  provider: ImageProvider | null;
  sceneMeta: { hasSummary: boolean; source: "llm" | "rule" | "none"; charCount: number };
  loading: boolean;
  imageOnly: boolean;
  veil: number;
}>();

const emit = defineEmits<{
  close: [];
  refresh: [];
  "toggle-image-only": [];
  "update:veil": [value: number];
}>();
const router = useRouter();

const STATUS_LABEL: Record<string, string> = {
  pending: "待生成",
  queued: "排队中",
  generating: "生成中",
  ready: "已就绪",
  failed: "生成失败",
};
const TIER_LABEL: Record<string, string> = {
  ambient: "氛围插画（不画人脸）",
  character: "角色卡（固定 seed）",
  reference: "参考图锁定（强一致）",
};

const TIER_KEY = `novel:tier:${props.bookId}`;
const form = reactive({
  scope: "current_next" as "current_next" | "range" | "all",
  min: 0,
  max: 1,
  from: 1,
  to: 1,
  aspect: "16:9" as "16:9" | "3:2" | "1:1" | "2:3",
  upscale: true,
  tier: (localStorage.getItem(TIER_KEY) ?? "auto") as
    | "auto"
    | "ambient"
    | "character"
    | "reference",
});
const busy = ref(false);
const editingId = ref<number | null>(null);
const draft = reactive({ beat: "", prompt: "" });

// ---- 角色卡 / 每幕出场角色 ----
const characters = ref<Character[]>([]);
const castEditingId = ref<number | null>(null);
const castSelection = ref<number[]>([]);
const castQuery = ref("");

const filteredCharacters = computed(() => {
  const keyword = castQuery.value.trim().toLowerCase();
  if (!keyword) return characters.value;
  return characters.value.filter(
    (item) =>
      item.name.toLowerCase().includes(keyword) ||
      (item.aliases ?? []).some((alias) => alias.toLowerCase().includes(keyword)),
  );
});

function openCastEditor(scene: SceneOut) {
  castEditingId.value = scene.id;
  castQuery.value = "";
  castSelection.value = (scene.cast ?? []).map((member) => member.id);
}

function toggleCast(id: number) {
  const index = castSelection.value.indexOf(id);
  if (index >= 0) castSelection.value.splice(index, 1);
  else castSelection.value.push(id);
}

async function saveCast(scene: SceneOut, locked: boolean) {
  try {
    await charactersApi.setCast(scene.id, {
      locked,
      entity_ids: locked ? castSelection.value : [],
    });
    castEditingId.value = null;
    ElMessage.success(locked ? "已按手动名单生成" : "已回到自动识别");
    emit("refresh");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存出场角色失败");
  }
}

async function loadCharacters() {
  try {
    characters.value = (await charactersApi.list(props.bookId)).items ?? [];
  } catch {
    characters.value = [];
  }
}

/** 参考图锁定要服务同时支持改图与锁参考图；做不到就禁用，别让用户选了再降级。 */
const referenceAvailable = computed(
  () => Boolean(props.provider?.capabilities?.image_edit && props.provider?.capabilities?.reference_lock),
);

/** 超分要服务自报 upscale（通常是模型名带 -up）；不支持就不让勾。 */
const upscaleAvailable = computed(() => Boolean(props.provider?.capabilities?.upscale));

watch(
  () => props.provider,
  (provider) => {
    // 换了不支持超分的供应商，把已经勾上的超分取消，避免“勾了却没效果”
    if (provider && !provider.capabilities?.upscale) form.upscale = false;
  },
  { immediate: true },
);

const tierHint = computed(() => {
  if (form.tier === "auto") {
    return `自动：按当前能力取最高（现在是「${TIER_LABEL[props.provider?.tier ?? "ambient"]}」）`;
  }
  if (form.tier === "reference" && !referenceAvailable.value) {
    return "参考图锁定需要服务支持「改图 + 锁参考图」，当前不满足，会退回到能用的最高档。";
  }
  return "只影响之后生成的图，已经画好的不会变。";
});

watch(
  () => form.tier,
  (value) => localStorage.setItem(TIER_KEY, value),
);

const readyCount = computed(() => props.status?.ready ?? 0);
const totalCount = computed(() => props.status?.total ?? 0);
const progress = computed(() =>
  totalCount.value ? Math.round((readyCount.value / totalCount.value) * 100) : 0,
);
const maxWarning = computed(() => form.max > 3);
const providerMissing = computed(() => (props.provider?.state ?? "missing") === "missing");

function statusOf(scene: SceneOut): string {
  return STATUS_LABEL[scene.image_status] ?? scene.image_status;
}

function openEdit(scene: SceneOut) {
  editingId.value = scene.id;
  draft.beat = scene.beat;
  draft.prompt = scene.prompt;
}

async function saveEdit(scene: SceneOut) {
  try {
    await imagesApi.updateScene(scene.id, { beat: draft.beat, prompt: draft.prompt });
    editingId.value = null;
    ElMessage.success("场景已更新");
    emit("refresh");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  }
}

async function copyPrompt(scene: SceneOut) {
  try {
    await navigator.clipboard.writeText(scene.prompt);
    ElMessage.success("提示词已复制，可以贴到任何图像工具里用");
  } catch {
    ElMessage.warning("浏览器不让写剪贴板，请手动选中提示词复制");
  }
}

/** 单场景重画：沿用面板上选的画幅与超分。 */
async function regenerate(scene: SceneOut) {
  // 已经画好还点重画：先提醒会再计费，别让手滑重复花钱
  if (scene.image_status === "ready") {
    try {
      await ElMessageBox.confirm(
        "这一幕已经有插图了。重新生成会再调用一次图像模型并计费（旧图会保留为历史候选）。",
        "已有插图",
        {
          confirmButtonText: "重新生成",
          cancelButtonText: "取消",
          type: "info",
          autofocus: false,
        },
      );
    } catch {
      return;
    }
  }
  try {
    await imagesApi.regenerate(scene.id, {
      aspect_ratio: form.aspect,
      upscale: form.upscale,
      tier: form.tier,
    });
    ElMessage.success("已排队，画完会自动出现");
    emit("refresh");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "排队失败");
  }
}

async function runPrefetch() {
  if (form.max === 0) {
    ElMessage.info("每章张数是 0：不会生成任何图。调大上限再来。");
    return;
  }
  busy.value = true;
  try {
    const result = await imagesApi.prefetch(props.bookId, {
      scope: form.scope,
      chapter_from: Math.max(0, form.from - 1),
      chapter_to: Math.max(0, form.to - 1),
      per_chapter_min: form.min,
      per_chapter_max: form.max,
      aspect_ratio: form.aspect,
      upscale: form.upscale,
      tier: form.tier,
      force: false,
    });
    if (result.enqueued > 0) {
      ElMessage.success(`已排入 ${result.enqueued} 张图（当前章优先，下一章其次）`);
    } else {
      ElMessage.info(result.detail || "没有需要生成的图");
    }
    emit("refresh");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "预生成失败");
  } finally {
    busy.value = false;
  }
}

async function exportZip() {
  try {
    const resp = await fetch(imagesApi.exportUrl(props.bookId));
    if (!resp.ok) {
      const body = (await resp.json().catch(() => null)) as { error?: { message?: string } } | null;
      throw new Error(body?.error?.message ?? "导出失败");
    }
    const disposition = resp.headers.get("content-disposition") ?? "";
    const match = /filename\*=UTF-8''([^;]+)/.exec(disposition);
    const filename = match ? decodeURIComponent(match[1]) : "插图.zip";
    const url = URL.createObjectURL(await resp.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "导出失败");
  }
}

void loadCharacters();
</script>

<template>
  <div class="scene-panel">
    <!-- 能力：先说清楚现在能不能画 -->
    <section class="card banner" :class="provider?.state ?? 'missing'">
      <div class="banner-main">
        <b>{{ providerMissing ? "未配置图像模型" : provider?.label }}</b>
        <span v-if="provider?.tier" class="tier">
          能力默认档位：{{ TIER_LABEL[provider.tier] }}
        </span>
        <p v-if="providerMissing">
          插图会降级成「场景卡 + 可复制的提示词」，阅读不受影响。
        </p>
        <p v-else-if="provider?.detail" class="warn-text">{{ provider.detail }}</p>
      </div>
      <button v-if="providerMissing" class="link" @click="router.push('/providers')">
        去配置 →
      </button>
    </section>

    <!-- 进度 -->
    <section class="card">
      <div class="row-between">
        <b>全书插图进度</b>
        <span class="muted">{{ readyCount }} / {{ totalCount }} 张</span>
      </div>
      <div class="bar"><i :style="{ width: progress + '%' }"></i></div>
      <p class="muted small">
        《{{ chapterTitle }}》有 {{ scenes.length }} 个场景
        <span v-if="sceneMeta.source === 'rule'" class="scene-source">
          · 规则切分（本章还没做摘要）
        </span>
      </p>
      <div class="row-between bg-row">
        <span class="muted small">
          角色卡：{{ characters.length }} 个角色（外貌 + 固定 seed，选「角色卡」档位时用）
        </span>
        <button class="ghost-btn row-btn" @click="router.push(`/books/${bookId}/cast`)">
          <el-icon><User /></el-icon>
          管理角色卡
        </button>
      </div>
      <div class="row-between bg-row">
        <span class="muted small">仅图片背景：打开后才用插图当背景，直到下一个钩子换图</span>
        <button
          class="ghost-btn row-btn"
          :class="{ on: imageOnly }"
          @click="emit('toggle-image-only')"
        >
          <el-icon><View /></el-icon>
          {{ imageOnly ? "已开启" : "已关闭" }}
        </button>
      </div>
      <div class="veil-row">
        <div class="row-between">
          <span class="muted small">背景蒙版：越大图越淡、正文越清楚</span>
          <span class="muted small">{{ veil }}%</span>
        </div>
        <input
          :value="veil"
          type="range"
          min="0"
          max="100"
          step="2"
          @input="emit('update:veil', Number(($event.target as HTMLInputElement).value))"
        />
      </div>
    </section>

    <!-- 预生成：额度旋钮 -->
    <section class="card">
      <div class="row-between">
        <b>预生成</b>
        <span class="muted small">默认只跑当前章 + 下一章</span>
      </div>

      <div class="field-grid">
        <label class="field">
          <span>范围</span>
          <select v-model="form.scope">
            <option value="current_next">当前章 + 下一章</option>
            <option value="range">指定章节</option>
            <option value="all">全书顺序</option>
          </select>
        </label>
        <label class="field">
          <span>章节范围</span>
          <div class="pair">
            <input
              v-model.number="form.from"
              type="number"
              min="1"
              :disabled="form.scope !== 'range'"
              placeholder="从"
            />
            <span class="muted">–</span>
            <input
              v-model.number="form.to"
              type="number"
              min="1"
              :disabled="form.scope !== 'range'"
              placeholder="到"
            />
          </div>
        </label>
        <label class="field">
          <span>每章张数（最少 / 最多）</span>
          <div class="pair">
            <input v-model.number="form.min" type="number" min="0" max="4" />
            <span class="muted">–</span>
            <input v-model.number="form.max" type="number" min="0" max="4" />
          </div>
        </label>
        <label class="field">
          <span>画幅</span>
          <select v-model="form.aspect">
            <option value="16:9">16:9 宽屏</option>
            <option value="3:2">3:2 照片</option>
            <option value="1:1">1:1 方形</option>
            <option value="2:3">2:3 竖幅</option>
          </select>
        </label>
        <label class="field span-2">
          <span>档位</span>
          <select v-model="form.tier">
            <option value="auto">自动（按能力取最高）</option>
            <option value="ambient">氛围插画</option>
            <option value="character">角色卡 + 固定 seed</option>
            <option value="reference" :disabled="!referenceAvailable">参考图锁定（需服务支持）</option>
          </select>
        </label>
        <label class="field span-2">
          <span>其它</span>
          <span class="check-line">
            <input v-model="form.upscale" type="checkbox" :disabled="!upscaleAvailable" />
            生成后超分（4K）
          </span>
          <span v-if="!upscaleAvailable" class="muted tiny">
            当前图像服务不支持超分（需要服务自报 upscale，通常是模型名带 -up）；换支持超分的模型后可勾选。
          </span>
        </label>
      </div>

      <p class="muted small">{{ tierHint }}</p>
      <p v-if="maxWarning" class="warn-text small">
        每章超过 3 张会明显吃 API 额度，确认前先只跑一章看看效果。
      </p>
      <p v-if="form.max === 0" class="muted small">上限为 0 = 关闭生图，只保留场景卡。</p>

      <div class="actions-row">
        <button class="primary" :disabled="busy || providerMissing" @click="runPrefetch">
          <el-icon><MagicStick /></el-icon>
          {{ busy ? "排队中…" : "开始生成" }}
        </button>
        <button class="ghost-btn" @click="exportZip">
          <el-icon><Download /></el-icon>
          导出插图
        </button>
      </div>
    </section>

    <!-- 场景卡 -->
    <section class="cards" :class="{ loading }">
      <article v-for="scene in scenes" :key="scene.id" class="scene-card">
        <div class="thumb" :class="scene.image_status">
          <img v-if="scene.image_url" :src="scene.image_url" :alt="scene.beat" loading="lazy" />
          <div v-else class="placeholder">
            <span>{{ scene.image_status === "failed" ? "这张没画成" : "还没画" }}</span>
          </div>
          <span class="chip" :class="scene.image_status">{{ statusOf(scene) }}</span>
        </div>

        <p class="beat">{{ scene.beat || "（这一幕没有文案）" }}</p>
        <p v-if="scene.error" class="warn-text small">{{ scene.error }}</p>

        <div class="cast-line">
          <span class="muted small">出场：</span>
          <span v-if="!(scene.cast ?? []).length" class="muted small">（自动识别为空）</span>
          <span v-for="member in scene.cast ?? []" :key="member.id" class="cast-chip">
            {{ member.name }}
          </span>
          <span v-if="scene.cast_locked" class="cast-lock">手动</span>
          <button class="ghost-btn" @click="openCastEditor(scene)">调整</button>
        </div>

        <div v-if="castEditingId === scene.id" class="cast-editor">
          <input v-model="castQuery" type="search" placeholder="搜索角色名 / 别名" />
          <div class="cast-list">
            <label v-for="item in filteredCharacters" :key="item.id" class="cast-item">
              <input
                type="checkbox"
                :checked="castSelection.includes(item.id)"
                @change="toggleCast(item.id)"
              />
              <span>{{ item.name }}</span>
              <span v-if="item.appearance" class="muted small">· 已填外貌</span>
            </label>
            <p v-if="!filteredCharacters.length" class="muted small">没有匹配的角色。</p>
          </div>
          <div class="actions">
            <button class="primary" @click="saveCast(scene, true)">按这份名单</button>
            <button class="ghost-btn" @click="saveCast(scene, false)">恢复自动</button>
            <button class="ghost-btn" @click="castEditingId = null">取消</button>
          </div>
        </div>

        <div class="actions">
          <button class="ghost-btn" @click="openEdit(scene)">
            <el-icon><EditPen /></el-icon>
            提示词
          </button>
          <button class="ghost-btn" @click="copyPrompt(scene)">
            <el-icon><CopyDocument /></el-icon>
            复制
          </button>
          <button class="ghost-btn" :disabled="providerMissing" @click="regenerate(scene)">
            <el-icon><Refresh /></el-icon>
            重新生成
          </button>
        </div>

        <div v-if="editingId === scene.id" class="edit">
          <textarea v-model="draft.prompt" rows="4" spellcheck="false"></textarea>
          <div class="actions">
            <button class="primary" @click="saveEdit(scene)">保存</button>
            <button class="ghost-btn" @click="editingId = null">取消</button>
          </div>
        </div>
      </article>

      <p v-if="!scenes.length" class="empty">
        <template v-if="sceneMeta.hasSummary">
          这一章的摘要里没有场景（模型判断为过渡段）。可以到「管理 → 提示词」调整摘要提示词，
          或在书架重新跑一次这一章的摘要。
        </template>
        <template v-else-if="sceneMeta.charCount > 0 && sceneMeta.charCount < 500">
          这一章只有 {{ sceneMeta.charCount }} 字，太短了，切不出场景；短章不配图是正常的。
        </template>
        <template v-else>
          这一章还没做摘要，也没有可切分的段落。到书架「索引 / 入库」为这一章跑一次摘要，
          场景卡就会出来；不跑摘要时，长章会按段落规则先切 2–3 幕。
        </template>
      </p>
    </section>
  </div>
</template>

<style scoped>
.scene-panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.card {
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg);
}
.banner {
  display: flex;
  gap: var(--sp-3);
  align-items: flex-start;
  justify-content: space-between;
}
.banner.missing {
  border-color: color-mix(in srgb, var(--accent) 35%, var(--hair));
}
.banner-main {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}
.banner p {
  margin: 0;
  color: var(--fg-3);
  font-size: 12px;
  line-height: 1.7;
}
.tier {
  font-size: var(--fs-micro);
  letter-spacing: 0.12em;
  color: var(--accent-2);
}
.row-between {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}
.muted {
  color: var(--fg-3);
}
.small {
  font-size: 12px;
  line-height: 1.7;
  margin: var(--sp-1) 0 0;
}
.scene-source {
  color: var(--accent);
}
.warn-text {
  color: var(--accent);
}
.bar {
  height: 4px;
  border-radius: var(--radius-pill);
  background: var(--hair);
  overflow: hidden;
}
.bar i {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width var(--dur-mid) var(--ease-out);
}
/* 预生成：两列字段，标签在上、控件在下，别挤成一行 */
.field-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3) var(--sp-4);
  margin: var(--sp-3) 0 var(--sp-2);
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  font-size: 12px;
  color: var(--fg-3);
}
.field select,
.field input {
  width: 100%;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--fg);
  padding: 6px 8px;
  font-size: 12px;
  font-family: var(--font-ui);
}
.field .pair {
  display: flex;
  align-items: center;
  gap: 6px;
}
.field .pair input {
  min-width: 0;
}
.field .pair .muted {
  flex: none;
}
.field .check-line {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 0;
  color: var(--fg-2);
}
.field .check-line input {
  width: auto;
}
.span-2 {
  grid-column: span 2;
}
.actions-row {
  display: flex;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}
.actions-row .primary {
  flex: 1;
  padding: 8px;
}
.actions-row .ghost-btn {
  padding: 8px 12px;
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: var(--sp-3);
}
.cards.loading {
  opacity: 0.6;
}
.scene-card {
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  padding: var(--sp-2);
  background: var(--bg);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.thumb {
  position: relative;
  aspect-ratio: 16 / 9;
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--bg-2);
}
.thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.placeholder {
  height: 100%;
  display: grid;
  place-items: center;
  color: var(--fg-3);
  font-size: 12px;
  letter-spacing: 0.1em;
  background: repeating-linear-gradient(
    45deg,
    transparent 0 10px,
    color-mix(in srgb, var(--fg-3) 8%, transparent) 10px 20px
  );
}
.thumb.failed {
  border: 1px solid color-mix(in srgb, var(--accent) 40%, transparent);
}
.chip {
  position: absolute;
  right: 6px;
  top: 6px;
  font-size: var(--fs-micro);
  letter-spacing: 0.1em;
  padding: 2px 6px;
  border-radius: var(--radius-pill);
  background: var(--glass);
  color: var(--fg-2);
}
.chip.ready {
  color: var(--accent-2);
}
.chip.failed {
  color: var(--accent);
}
.beat {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--fg-2);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
}
.ghost-btn,
.primary,
.link {
  border: 1px solid var(--hair);
  background: none;
  color: var(--fg-2);
  font-size: 12px;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  font-family: var(--font-ui);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
}
.ghost-btn .el-icon,
.primary .el-icon {
  font-size: 13px;
}
.row-btn {
  min-width: 104px;
  flex: none;
}
.ghost-btn:hover {
  border-color: var(--accent-2);
  color: var(--fg);
}
.ghost-btn.on {
  border-color: var(--accent-2);
  color: var(--accent-2);
}
.bg-row {
  margin-top: var(--sp-2);
  margin-bottom: 0;
}
.veil-row {
  margin-top: var(--sp-2);
}
.veil-row input[type="range"] {
  width: 100%;
  accent-color: var(--accent-2);
}
.cast-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.cast-chip {
  font-size: 12px;
  color: var(--fg-2);
  border: 1px solid var(--hair);
  border-radius: var(--radius-pill);
  padding: 1px 8px;
}
.cast-lock {
  font-size: var(--fs-micro);
  color: var(--accent);
  letter-spacing: 0.1em;
}
.cast-editor {
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  padding: var(--sp-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.cast-editor input[type="search"] {
  width: 100%;
  padding: 5px 8px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--fg);
  font-size: 12px;
}
.cast-list {
  max-height: 180px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.cast-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--fg-2);
  cursor: pointer;
}
.cast-item input[type="checkbox"] {
  width: auto;
}
.primary {
  border-color: var(--accent-2);
  color: var(--accent-2);
}
.primary:disabled,
.ghost-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.link {
  border: none;
  color: var(--accent);
  padding: 0;
}
.edit textarea {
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
.empty {
  margin: var(--sp-4) 0;
  color: var(--fg-3);
  font-size: 12px;
  line-height: 1.8;
}

/* 窄屏：两栏行（说明 + 按钮）改成上下两行。
   否则按钮被挤成一列竖排汉字（「管理角色卡」会竖着排）；
   断点用 900 而不是 720，理由同 app.css「宽表」一节（内容溢出会撑大 innerWidth）。 */
@media (max-width: 900px) {
  .row-between {
    flex-wrap: wrap;
    align-items: flex-start;
  }
  .row-between .row-btn {
    width: 100%;
    min-width: 0;
    justify-content: center;
  }
  .row-between > .muted.small {
    flex: 1 1 100%;
  }
  /* 预生成表单：两列字段改一列。注意 .span-2 必须一起复位——
     单列网格里 `grid-column: span 2` 会撑出第二条隐式轨道，反而更宽。 */
  .field-grid {
    grid-template-columns: 1fr;
  }
  .span-2 {
    grid-column: auto;
  }
  .actions-row .ghost-btn {
    flex: 1;
  }
}
</style>
