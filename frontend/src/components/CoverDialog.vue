<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { MagicStick, UploadFilled } from "@element-plus/icons-vue";

import { booksApi, type Book } from "@/api/books";
import { useCapabilityStore } from "@/stores/capability";

/**
 * 封面：从磁盘传一张，或用当前图像模型生成一张。
 *
 * 生成是同步请求（本地模型首次冷启可能 1–3 分钟），所以按钮上要写清楚在等什么；
 * 生成会走预算并记一次 image 用量，失败不落半成品。
 */
const props = defineProps<{ book: Book; open: boolean }>();
const emit = defineEmits<{ close: []; saved: [book: Book] }>();

const capability = useCapabilityStore();

const MAX_BYTES = 8 * 1024 * 1024;
const ACCEPT = "image/png,image/jpeg,image/webp";

const tab = ref<"upload" | "generate">("upload");
const file = ref<File | null>(null);
const previewUrl = ref("");
const prompt = ref("");
const error = ref("");
const uploading = ref(false);
const generating = ref(false);
const removing = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

const imageState = computed(() => capability.snapshot?.providers?.image?.state ?? "missing");
const imageDetail = computed(() => capability.snapshot?.providers?.image?.detail ?? "");
const imageReady = computed(() => imageState.value === "ready");
const shownCover = computed(() => previewUrl.value || props.book.cover_url || "");

function revokePreview() {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value);
  previewUrl.value = "";
}

function reset() {
  tab.value = "upload";
  file.value = null;
  prompt.value = "";
  error.value = "";
  revokePreview();
  if (fileInput.value) fileInput.value.value = "";
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      reset();
      void capability.load();
    } else {
      revokePreview();
    }
  },
);

onBeforeUnmount(revokePreview);

function pickFile() {
  fileInput.value?.click();
}

function onFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const picked = input.files?.[0];
  input.value = "";
  error.value = "";
  if (!picked) return;
  if (!ACCEPT.split(",").includes(picked.type)) {
    error.value = "封面只支持 PNG / JPG / WebP。";
    return;
  }
  if (picked.size > MAX_BYTES) {
    error.value = `封面最大 ${MAX_BYTES / 1024 / 1024} MB。`;
    return;
  }
  revokePreview();
  file.value = picked;
  previewUrl.value = URL.createObjectURL(picked);
}

async function saveUpload() {
  if (!file.value) {
    error.value = "先选一张图片。";
    return;
  }
  uploading.value = true;
  error.value = "";
  try {
    const updated = await booksApi.uploadCover(props.book.id, file.value);
    ElMessage.success("封面已更新");
    emit("saved", updated);
    emit("close");
  } catch (err) {
    error.value = err instanceof Error ? err.message : "上传封面失败";
  } finally {
    uploading.value = false;
  }
}

async function generate() {
  if (!imageReady.value) {
    error.value = imageDetail.value || "还没有可用的图像模型，请先到「模型供应商」配置。";
    return;
  }
  generating.value = true;
  error.value = "";
  try {
    const updated = await booksApi.generateCover(props.book.id, {
      description: prompt.value.trim(),
    });
    ElMessage.success("封面已生成");
    emit("saved", updated);
    emit("close");
  } catch (err) {
    error.value = err instanceof Error ? err.message : "生成封面失败";
  } finally {
    generating.value = false;
  }
}

async function removeCover() {
  // 先记下要删的是哪本书：确认框弹着的时候对话框可能已经切到另一本
  const bookId = props.book.id;
  try {
    await ElMessageBox.confirm("删掉这本书的封面？", "确认删除", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  removing.value = true;
  error.value = "";
  try {
    const updated = await booksApi.deleteCover(bookId);
    // 删除已经在服务端生效：无论对话框现在指着哪本书，都要把结果告诉父组件
    emit("saved", updated);
    if (props.book.id !== bookId) return;
    ElMessage.success("封面已删除");
    emit("close");
  } catch (err) {
    error.value = err instanceof Error ? err.message : "删除封面失败";
  } finally {
    removing.value = false;
  }
}
</script>

<template>
  <el-dialog
    :model-value="open"
    :title="`封面 · 《${book.title}》`"
    width="520px"
    :close-on-click-modal="false"
    @update:model-value="(value: boolean) => !value && emit('close')"
  >
    <div class="cv">
      <div class="cv-preview">
        <img v-if="shownCover" :src="shownCover" :alt="`${book.title} 封面`" />
        <div v-else class="cv-empty">暂无封面</div>
      </div>

      <div class="cv-main">
        <div class="cv-tabs">
          <button class="ghost" :class="{ on: tab === 'upload' }" @click="tab = 'upload'">
            <el-icon><UploadFilled /></el-icon>
            从磁盘上传
          </button>
          <button class="ghost" :class="{ on: tab === 'generate' }" @click="tab = 'generate'">
            <el-icon><MagicStick /></el-icon>
            用图像模型生成
          </button>
        </div>

        <div v-if="tab === 'upload'" class="cv-panel">
          <input ref="fileInput" type="file" :accept="ACCEPT" hidden @change="onFile" />
          <button class="ghost" :disabled="uploading" @click="pickFile">
            {{ file ? "重新选择图片" : "选择图片" }}
          </button>
          <p class="cv-hint">PNG / JPG / WebP，≤ 8 MB；选好后点「保存封面」。</p>
          <p v-if="file" class="cv-file">{{ file.name }}</p>
        </div>

        <div v-else class="cv-panel">
          <p class="cv-hint">
            会调用当前图像模型生成一张竖版封面，并记一次生图用量（可能计费）；
            本地模型首次冷启可能要 1–3 分钟。
          </p>
          <p class="cv-state" :class="{ warn: !imageReady }">
            当前图像模型：{{ imageReady ? imageDetail || "可用" : "未配置" }}
            <span v-if="!imageReady">· 到「模型供应商 → 图像生成」添加一个</span>
          </p>
          <el-input
            v-model="prompt"
            type="textarea"
            :rows="3"
            maxlength="600"
            show-word-limit
            placeholder="可选：描述你想要的画面，例如「雨夜古镇，青石巷，一盏孤灯，水墨感」；不填就按书名生成"
          />
        </div>

        <p v-if="error" class="cv-error">{{ error }}</p>
      </div>
    </div>

    <template #footer>
      <div class="cv-footer">
        <button v-if="book.cover_url" class="ghost danger" :disabled="removing" @click="removeCover">
          {{ removing ? "删除中…" : "删除封面" }}
        </button>
        <span class="cv-spacer" />
        <button class="ghost" @click="emit('close')">取消</button>
        <button
          v-if="tab === 'upload'"
          class="ghost primary"
          :disabled="uploading || !file"
          @click="saveUpload"
        >
          {{ uploading ? "上传中…" : "保存封面" }}
        </button>
        <button
          v-else
          class="ghost primary"
          :disabled="generating || !imageReady"
          @click="generate"
        >
          {{ generating ? "生成中…（首次可能 1–3 分钟）" : "生成封面" }}
        </button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.cv {
  display: flex;
  gap: var(--sp-4);
}
.cv-preview {
  flex: none;
  width: 132px;
  aspect-ratio: 2 / 3;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--bg-2);
  display: flex;
  align-items: center;
  justify-content: center;
}
.cv-preview img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.cv-empty {
  color: var(--fg-3);
  font-size: 12px;
  letter-spacing: 0.1em;
}
.cv-main {
  flex: 1;
  min-width: 0;
}
.cv-tabs {
  display: flex;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}
.cv-tabs .on {
  border-color: var(--accent);
  color: var(--accent);
}
.cv-panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.cv-hint {
  margin: 0;
  color: var(--fg-3);
  font-size: 12px;
  line-height: 1.7;
}
.cv-file {
  margin: 0;
  color: var(--fg-2);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cv-state {
  margin: 0;
  color: var(--accent-2);
  font-size: 12px;
}
.cv-state.warn {
  color: var(--accent);
}
.cv-error {
  margin: var(--sp-2) 0 0;
  color: var(--accent);
  font-size: 12px;
  line-height: 1.6;
}
.cv-footer {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.cv-spacer {
  flex: 1;
}
</style>
