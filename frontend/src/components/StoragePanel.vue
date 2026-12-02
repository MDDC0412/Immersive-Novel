<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Delete, Refresh } from "@element-plus/icons-vue";

import { settingsApi, type AppSettings, type CleanupResult } from "@/api/settings";

/**
 * 存储偏好：保留天数、当前章豁免、磁盘上限、预生成默认范围。
 * 清理默认先 dry-run 预览，用户确认后再真删。
 */
const settings = ref<AppSettings | null>(null);
const loading = ref(false);
const saving = ref(false);
const preview = ref<CleanupResult | null>(null);
const cleaning = ref(false);

const form = reactive({
  audio_keep_days: 30,
  audio_keep_current_chapter: true,
  audio_disk_cap_mb: 2048,
  prefetch_scope: "current" as "current" | "next_n" | "range" | "all",
  prefetch_next_n: 1,
  tts_playback_policy: "ask" as "ask" | "browser" | "edge" | "cloud",
});

/** 后端存 UTC；展示时换成本地时间，别把 ISO 串直接糊在界面上。 */
const lastCleanup = computed(() => {
  const raw = settings.value?.last_cleanup_at;
  if (!raw) return "还没清理过";
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleString();
});

function mb(bytes: number) {
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

async function load() {
  loading.value = true;
  try {
    const value = await settingsApi.get();
    settings.value = value;
    form.audio_keep_days = value.audio_keep_days;
    form.audio_keep_current_chapter = value.audio_keep_current_chapter;
    form.audio_disk_cap_mb = value.audio_disk_cap_mb;
    form.prefetch_scope = (value.prefetch_scope as typeof form.prefetch_scope) ?? "current";
    form.prefetch_next_n = value.prefetch_next_n;
    form.tts_playback_policy =
      (value.tts_playback_policy as typeof form.tts_playback_policy) ?? "ask";
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取设置失败");
  } finally {
    loading.value = false;
  }
}

async function save() {
  saving.value = true;
  try {
    settings.value = await settingsApi.update({
      audio_keep_days: form.audio_keep_days,
      audio_keep_current_chapter: form.audio_keep_current_chapter,
      audio_disk_cap_mb: form.audio_disk_cap_mb,
      prefetch_scope: form.prefetch_scope,
      prefetch_next_n: form.prefetch_next_n,
      tts_playback_policy: form.tts_playback_policy,
    });
    ElMessage.success("已保存");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}

async function runPreview() {
  try {
    preview.value = await settingsApi.cleanup(true);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "预览失败");
  }
}

async function runCleanup() {
  const result = preview.value;
  if (!result) return;
  try {
    await ElMessageBox.confirm(
      `将删除 ${result.deleted_files} 个音频文件，释放约 ${mb(result.freed_bytes)}。` +
        `当前阅读章会保留 ${result.skipped_current} 个。`,
      "确认清理",
      { confirmButtonText: "清理", cancelButtonText: "取消", type: "warning", autofocus: false },
    );
  } catch {
    return;
  }
  cleaning.value = true;
  try {
    const done = await settingsApi.cleanup(false);
    ElMessage.success(`已清理 ${done.deleted_files} 个，释放 ${mb(done.freed_bytes)}`);
    preview.value = null;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "清理失败");
  } finally {
    cleaning.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <section v-loading="loading" class="sp">
    <header>
      <h2>存储与清理</h2>
      <p class="sp-sub">音频默认保留 30 天；当前阅读章永不清理。清理前先预览。</p>
    </header>

    <el-form label-width="150px" class="sp-form">
      <el-form-item label="音频保留天数">
        <el-input-number v-model="form.audio_keep_days" :min="0" :max="3650" />
        <span class="sp-hint">0 = 不按天数删（仍受磁盘上限约束）</span>
      </el-form-item>
      <el-form-item label="当前章永不清理">
        <el-switch v-model="form.audio_keep_current_chapter" />
      </el-form-item>
      <el-form-item label="音频磁盘上限（MB）">
        <el-input-number v-model="form.audio_disk_cap_mb" :min="0" :max="1000000" :step="512" />
        <span class="sp-hint">超了按最旧优先淘汰；0 = 不限制</span>
      </el-form-item>
      <el-form-item label="默认预生成范围">
        <el-select v-model="form.prefetch_scope" style="width: 160px">
          <el-option label="当前章" value="current" />
          <el-option label="下 N 章" value="next_n" />
          <el-option label="指定区间" value="range" />
          <el-option label="全书" value="all" />
        </el-select>
        <el-input-number
          v-if="form.prefetch_scope === 'next_n'"
          v-model="form.prefetch_next_n"
          :min="1"
          :max="50"
          style="margin-left: 12px"
        />
      </el-form-item>
      <el-form-item label="读到未预生成章节">
        <el-select v-model="form.tts_playback_policy" style="width: 220px">
          <el-option label="每次询问（默认）" value="ask" />
          <el-option label="浏览器朗读 · 免费" value="browser" />
          <el-option label="Edge 朗读 · 免费" value="edge" />
          <el-option label="继续云端 TTS · 计费" value="cloud" />
        </el-select>
        <span class="sp-hint">书的单独设置优先于这里</span>
      </el-form-item>
      <el-form-item>
        <button class="ghost primary" :disabled="saving" @click="save">
          {{ saving ? "保存中…" : "保存设置" }}
        </button>
      </el-form-item>
    </el-form>

    <div class="sp-clean">
      <div>
        <h3>清理音频</h3>
        <p class="sp-sub">上次清理：{{ lastCleanup }}</p>
      </div>
      <div class="sp-actions">
        <button class="ghost" @click="runPreview">
          <el-icon><Refresh /></el-icon>
          预览
        </button>
        <button class="ghost danger" :disabled="!preview || cleaning" @click="runCleanup">
          <el-icon><Delete /></el-icon>
          {{ cleaning ? "清理中…" : "执行清理" }}
        </button>
      </div>
    </div>

    <div v-if="preview" class="sp-preview">
      <p>
        将删除 <b>{{ preview.deleted_files }}</b> 个文件，释放
        <b>{{ mb(preview.freed_bytes) }}</b>；保留 {{ preview.kept_files }} 个（{{
          mb(preview.kept_bytes)
        }}）；跳过当前章 {{ preview.skipped_current }} 个。
      </p>
      <p v-if="preview.missing_files">
        另有 {{ preview.missing_files }} 条记录的文件已经丢失，会顺手清掉引用。
      </p>
    </div>
  </section>
</template>

<style scoped>
.sp h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.3rem;
  letter-spacing: 0.05em;
}

.sp-sub {
  margin: var(--sp-1) 0 var(--sp-3);
  color: var(--fg-3);
  font-size: 0.86rem;
}

.sp-form {
  max-width: 620px;
}

.sp-hint {
  margin-left: var(--sp-2);
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.sp-clean {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
  margin-top: var(--sp-5);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--hair);
}

.sp-clean h3 {
  margin: 0 0 var(--sp-1);
  font-size: 1rem;
}

.sp-actions {
  display: flex;
  gap: var(--sp-2);
}

.sp-preview {
  margin-top: var(--sp-3);
  padding: var(--sp-3);
  border-left: 3px solid var(--accent-2);
  background: var(--bg-2);
  font-size: 0.88rem;
  line-height: 1.8;
}

.sp-preview p {
  margin: 0;
}

.ghost.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--bg);
}
</style>
