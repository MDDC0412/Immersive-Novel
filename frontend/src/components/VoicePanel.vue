<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  Delete,
  Edit,
  Headset,
  Microphone,
  Plus,
  VideoPlay,
} from "@element-plus/icons-vue";

import {
  booksApi,
  type ChapterSpeech,
  type ChapterSummary,
  type Progress,
  type TtsPolicy,
} from "@/api/books";
import { charactersApi, type Character } from "@/api/characters";
import {
  voicesApi,
  type SpeechPrefetchIn,
  type UtteranceOut,
  type Voice,
  type VoiceCreate,
  type VoiceList,
} from "@/api/voices";
import { usageApi } from "@/api/usage";
import StrongConfirm from "@/components/StrongConfirm.vue";
import RiskConfirm from "@/components/RiskConfirm.vue";

/**
 * 音色档案面板：
 * - 不限数量、名字自定义；provider 为空 = Edge 免费音色。
 * - 非 Edge 音色超过 3 个弹一次风险提示（可「不再提醒」，记在本地）。
 * - 试听会计费，结果里带金额。
 * - 预生成 > 5 章走强确认（必须手打「我已知晓风险」）。
 */
const props = defineProps<{ bookId: number }>();

const list = ref<VoiceList | null>(null);
const characters = ref<Character[]>([]);
const loading = ref(false);
const saving = ref(false);

const dialogOpen = ref(false);
const editing = ref<Voice | null>(null);
const form = reactive({
  name: "",
  role: "character" as "narrator" | "character" | "extra",
  entity_id: undefined as number | undefined,
  provider_id: undefined as number | undefined,
  voice_id: "",
  target_model: "",
  speed: 1,
  pitch: 0,
  volume: 1,
});

const riskOpen = ref(false);
const pendingCreate = ref<VoiceCreate | null>(null);

const cloneInput = ref<HTMLInputElement | null>(null);
const cloneTarget = ref<Voice | null>(null);

const prefetchOpen = ref(false);
const prefetchLoading = ref(false);
const chapters = ref<ChapterSummary[]>([]);
const progress = ref<Progress | null>(null);
const budgetRemaining = ref<number | null>(null);
const budgetKnown = ref(false);
/** 本书的朗读策略：读到「未预生成」的章节时怎么办；inherit = 跟随全局。 */
const bookPolicy = ref<TtsPolicy>("inherit");

/**
 * 策略是「设置」，改完立刻落库——绝不能等到点「开始预生成」才保存：
 * 那个按钮同时会真的排队合成，用户只想改设置却被迫触发一次生成。
 */
async function savePolicy(value: TtsPolicy) {
  try {
    await booksApi.setTtsPolicy(props.bookId, value);
    ElMessage.success("朗读策略已保存到本书");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "朗读策略保存失败");
  }
}
const prefetchForm = reactive({
  scope: "current" as "current" | "next_n" | "range" | "all",
  next_n: 1,
  chapter_from: 0,
  chapter_to: 0,
  // 同时发给 TTS 的句子数：每句仍是独立音频，句级高亮/拖动不受影响
  concurrency: 3,
});
const strongOpen = ref(false);
const pendingPrefetch = ref<SpeechPrefetchIn | null>(null);

/** 浏览器本机音色（兜底）：不需要联网，服务端 TTS 失败时用。 */
interface BrowserVoice {
  id: string;
  name: string;
  lang: string;
  region: string;
  gender: "male" | "female";
  offline: boolean;
}
const browserVoices = ref<BrowserVoice[]>([]);
const browserVoiceId = ref(localStorage.getItem("novel:browser-voice") ?? "");

const BROWSER_PREVIEW_TEXT = "你好，我是浏览器兜底音色。这是一段试听。";

const REGION_ORDER = ["普通话", "粤语", "东北话", "陕西话"];

function regionOf(lang: string): string {
  const lower = lang.toLowerCase();
  if (lower.startsWith("zh-hk")) return "粤语";
  // 不要台湾国语：用户明确说不要；即使浏览器暴露了也不列
  if (lower.startsWith("zh-tw")) return "";
  if (lower.startsWith("zh-cn")) {
    if (lower.includes("liaoning")) return "东北话";
    if (lower.includes("shaanxi")) return "陕西话";
    return "普通话";
  }
  return "";
}

function genderOf(name: string): "male" | "female" | "" {
  if (/Kangkang|Yunxi|Yunjian|Yunyang|Yunlong|Yunzhe|Yunxia|Male|男|康康|云希|云健|云扬|云龙|雲龍|云哲|雲哲|云夏|雲夏/i.test(name)) {
    return "male";
  }
  if (/Huihui|Yaoyao|Xiaoxiao|Xiaoyi|Xiaobei|Xiaoni|Xiaoman|Xiaojia|Xiaoyu|Female|女|慧慧|瑶瑶|晓晓|晓伊|晓北|晓妮|晓曼|晓佳|晓雨|曉曼|曉佳|曉雨/i.test(name)) {
    return "female";
  }
  return "";
}

/**
 * 一个地区只留一对（男 / 女）。
 * 浏览器会暴露十几二十个中文音色，全列出来用户反而不知道挑哪个；
 * 同地区同性别优先留本机离线音色，其次才留 Online。
 */
function loadBrowserVoices() {
  if (!("speechSynthesis" in window)) return;
  const picked = new Map<string, BrowserVoice>();
  for (const voice of window.speechSynthesis.getVoices()) {
    const region = regionOf(voice.lang);
    const gender = genderOf(voice.name);
    if (!region || !gender) continue;
    const candidate: BrowserVoice = {
      id: voice.voiceURI,
      name: voice.name,
      lang: voice.lang,
      region,
      gender,
      offline: !/Online/i.test(voice.name),
    };
    const key = `${region}:${gender}`;
    const existing = picked.get(key);
    if (!existing || (candidate.offline && !existing.offline)) {
      picked.set(key, candidate);
    }
  }
  browserVoices.value = [...picked.values()]
    .filter((voice) => {
      // 只有女声、没有男声的地区凑不齐一对，直接不显示（例如东北话/陕西话）
      const genders = new Set(
        [...picked.values()]
          .filter((item) => item.region === voice.region)
          .map((item) => item.gender),
      );
      return genders.size === 2;
    })
    .sort((a, b) => {
      const regionDiff = REGION_ORDER.indexOf(a.region) - REGION_ORDER.indexOf(b.region);
      if (regionDiff !== 0) return regionDiff;
      return a.gender === b.gender ? 0 : a.gender === "male" ? -1 : 1;
    });

  // 之前选中的音色可能已被折叠掉（例如某个 Online 变体）：改选普通话男声
  if (!browserVoices.value.some((voice) => voice.id === browserVoiceId.value)) {
    const fallback =
      browserVoices.value.find((voice) => voice.region === "普通话" && voice.gender === "male") ??
      browserVoices.value.find((voice) => voice.gender === "male") ??
      browserVoices.value[0];
    browserVoiceId.value = fallback?.id ?? "";
    if (browserVoiceId.value) {
      localStorage.setItem("novel:browser-voice", browserVoiceId.value);
    }
  }
}

function previewBrowser(voice: BrowserVoice) {
  if (!("speechSynthesis" in window)) return;
  const match = window.speechSynthesis
    .getVoices()
    .find((item) => item.voiceURI === voice.id);
  const utter = new SpeechSynthesisUtterance(BROWSER_PREVIEW_TEXT);
  utter.lang = voice.lang || "zh-CN";
  if (match) utter.voice = match;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utter);
}

function setBrowserVoice(voice: BrowserVoice) {
  browserVoiceId.value = voice.id;
  localStorage.setItem("novel:browser-voice", voice.id);
  ElMessage.success(`浏览器兜底音色已设为「${voice.name}」`);
}

const speechOpen = ref(false);
const speechChapter = ref(0);
const speech = ref<ChapterSpeech | null>(null);
const speechLoading = ref(false);

const designForm = reactive({
  prompt: "",
  preview_text: "各位听众朋友，大家好，欢迎收听本期节目。",
});
const designing = ref(false);

const providers = computed(() => list.value?.providers ?? []);
const edgeVoices = computed(() => list.value?.edge_voices ?? []);
/**
 * 「配了 TTS 供应商，但旁白还在用 Edge」——这是最容易误会的状态：
 * 在「模型供应商」页点「设为默认」只影响能力总览，朗读用哪个声音由音色档案决定。
 */
const narratorUsesEdge = computed(() =>
  (list.value?.items ?? []).some(
    (item) =>
      item.is_default && item.role === "narrator" && !item.provider_id && item.engine === "edge",
  ),
);
const selectedProvider = computed(() =>
  providers.value.find((item) => item.id === form.provider_id),
);
/** 供应商下拉里的「浏览器本机」用 -1 表示，避免和真实 provider id 冲突。 */
const isBrowserProvider = computed(() => form.provider_id === -1);
const isBrowserVoice = computed(() => form.voice_id.startsWith("browser:"));
const isBrowserSource = computed(() => isBrowserProvider.value || isBrowserVoice.value);
const customCount = computed(() => list.value?.custom_count ?? 0);

const currentIdx = computed(() => progress.value?.chapter_idx ?? 0);
const planned = computed(() => {
  const all = chapters.value;
  if (!all.length) return [];
  if (prefetchForm.scope === "current") {
    return all.filter((item) => item.idx === currentIdx.value);
  }
  if (prefetchForm.scope === "next_n") {
    return all.filter(
      (item) =>
        item.idx >= currentIdx.value &&
        item.idx <= currentIdx.value + Math.max(1, prefetchForm.next_n),
    );
  }
  if (prefetchForm.scope === "range") {
    const low = Math.min(prefetchForm.chapter_from, prefetchForm.chapter_to);
    const high = Math.max(prefetchForm.chapter_from, prefetchForm.chapter_to);
    return all.filter((item) => item.idx >= low && item.idx <= high);
  }
  return all;
});
const plannedChars = computed(() =>
  planned.value.reduce((sum, item) => sum + (item.char_count ?? 0), 0),
);
const plannedProviders = computed(() => {
  const ids = new Set(
    (list.value?.items ?? [])
      .map((item) => item.provider_id)
      .filter((value): value is number => value !== null && value !== undefined),
  );
  const names = providers.value.filter((item) => ids.has(item.id)).map((item) => item.name);
  if ((list.value?.items ?? []).some((item) => item.provider_id === null)) names.push("Edge（免费）");
  return names.length ? names.join("、") : "未配置 TTS";
});
const estimatedCost = computed(() => {
  const items = list.value?.items ?? [];
  // 全是 Edge 音色 = 免费；不能显示「未填单价」吓人
  if (!items.some((item) => item.provider_id !== null)) return 0;
  const prices = providers.value
    .map((item) => item.pricing?.per_1m_chars)
    .filter((value): value is number => typeof value === "number");
  if (!prices.length) return null;
  return (plannedChars.value / 1_000_000) * Math.max(...prices);
});
const strongDetails = computed(() => [
  `章节：${planned.value.length} 章`,
  `预计字符：${plannedChars.value.toLocaleString()} 字`,
  `供应商：${plannedProviders.value}`,
  estimatedCost.value === null
    ? "金额：供应商未填单价，无法估算"
    : estimatedCost.value === 0
      ? "金额：免费（Edge 音色）"
      : `估算金额：约 ¥${estimatedCost.value.toFixed(4)}（按最高单价粗估）`,
  !budgetKnown.value
    ? "预算：读取失败（不影响预生成）"
    : budgetRemaining.value === null
      ? "预算：未设置（不限制）"
      : `当前预算余量：¥${budgetRemaining.value.toFixed(4)}`,
]);

async function load() {
  loading.value = true;
  try {
    const [voices, chars] = await Promise.all([
      voicesApi.list(props.bookId),
      charactersApi.list(props.bookId),
    ]);
    list.value = voices;
    characters.value = chars.items ?? [];
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取音色失败");
  } finally {
    loading.value = false;
  }
}

function resetForm() {
  form.name = "";
  form.role = "character";
  form.entity_id = undefined;
  form.provider_id = undefined;
  form.voice_id = "";
  form.target_model = "";
  form.speed = 1;
  form.pitch = 0;
  form.volume = 1;
  designForm.prompt = "";
  designForm.preview_text = "各位听众朋友，大家好，欢迎收听本期节目。";
}

function openCreate() {
  editing.value = null;
  resetForm();
  dialogOpen.value = true;
}

/** 切换「供应商」时把音色清掉，避免把 Edge ID 带到云端、或把浏览器 URI 带到 Edge。 */
function onProviderChange(value: number | undefined) {
  if (value === -1) {
    form.voice_id = browserVoiceId.value || "";
    // 浏览器音色默认给旁白用；用户仍可手动改回角色/配角
    if (form.role === "character" && !form.entity_id) form.role = "narrator";
  } else {
    form.voice_id = "";
  }
}

function openEdit(voice: Voice) {
  editing.value = voice;
  form.name = voice.name;
  form.role = (voice.role as typeof form.role) ?? "character";
  form.entity_id = voice.entity_id ?? undefined;
  form.provider_id = voice.engine === "browser" ? -1 : (voice.provider_id ?? undefined);
  form.voice_id = voice.engine === "browser" ? voice.browser_voice : (voice.voice_id ?? "");
  form.target_model = voice.target_model ?? "";
  form.speed = voice.speed ?? 1;
  form.pitch = voice.pitch ?? 0;
  form.volume = voice.volume ?? 1;
  designForm.prompt = voice.design_prompt ?? "";
  designForm.preview_text = "各位听众朋友，大家好，欢迎收听本期节目。";
  dialogOpen.value = true;
}

async function runDesign() {
  if (!editing.value) return;
  if (!designForm.prompt.trim()) {
    ElMessage.warning("先写一段声音描述，例如「低沉有磁性的中年男声，语速偏慢」");
    return;
  }
  if (!designForm.preview_text.trim()) {
    ElMessage.warning("试听文本不能为空");
    return;
  }
  designing.value = true;
  try {
    const updated = await voicesApi.design(editing.value.id, {
      prompt: designForm.prompt.trim(),
      preview_text: designForm.preview_text.trim(),
    });
    editing.value = updated;
    form.voice_id = updated.voice_id;
    form.target_model = updated.target_model;
    if (updated.preview_url) {
      const audio = new Audio(`${updated.preview_url}?t=${Date.now()}`);
      void audio.play().catch(() => undefined);
    }
    designForm.prompt = updated.design_prompt || designForm.prompt;
    ElMessage.success("音色已生成，正在播放预览");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "音色设计失败");
  } finally {
    designing.value = false;
  }
}

/** 在合并音色列表里选中浏览器音色时，供应商也跟着切到「浏览器本机」。 */
function onVoiceChange(value: string) {
  if (value.startsWith("browser:")) {
    form.provider_id = -1;
    form.voice_id = value.slice("browser:".length);
  }
}

async function save() {
  if (!form.name.trim()) {
    ElMessage.warning("给这个音色起个名字");
    return;
  }
  if (isBrowserSource.value && !form.voice_id) {
    ElMessage.warning("浏览器音色要选一个");
    return;
  }
  if (!isBrowserSource.value && form.provider_id === undefined && !form.voice_id) {
    ElMessage.warning("Edge 音色要选一个");
    return;
  }
  if (
    form.provider_id !== undefined &&
    form.provider_id !== -1 &&
    (form.voice_id.startsWith("zh-CN-") || form.voice_id.startsWith("browser:"))
  ) {
    ElMessage.warning("云端供应商不能用 Edge / 浏览器音色 ID，请填这家供应商的音色 ID");
    return;
  }
  const rawVoiceId = isBrowserSource.value
    ? form.voice_id.replace(/^browser:/, "")
    : form.voice_id;
  const payload: VoiceCreate = {
    name: form.name.trim(),
    role: form.role,
    entity_id: form.entity_id ?? null,
    provider_id: isBrowserSource.value ? null : (form.provider_id ?? null),
    voice_id: isBrowserSource.value ? `browser:${rawVoiceId}` : form.voice_id,
    target_model: isBrowserSource.value ? "" : form.target_model,
    speed: form.speed,
    pitch: form.pitch,
    volume: form.volume,
  };

  const addingCustom =
    form.provider_id !== undefined && form.provider_id !== -1 && !editing.value;
  const acknowledged = localStorage.getItem("novel:voice-risk-ack") === "1";
  if (addingCustom && customCount.value >= 3 && !acknowledged) {
    pendingCreate.value = payload;
    riskOpen.value = true;
    return;
  }
  await doSave(payload);
}

async function doSave(payload: VoiceCreate) {
  saving.value = true;
  try {
    if (editing.value) {
      await voicesApi.update(editing.value.id, payload);
    } else {
      await voicesApi.create(props.bookId, payload);
    }
    dialogOpen.value = false;
    ElMessage.success("已保存");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "保存失败");
  } finally {
    saving.value = false;
  }
}

async function onRiskConfirm(dontRemind: boolean) {
  if (dontRemind) localStorage.setItem("novel:voice-risk-ack", "1");
  const payload = pendingCreate.value;
  pendingCreate.value = null;
  if (payload) await doSave(payload);
}

async function setDefault(voice: Voice) {
  try {
    await voicesApi.update(voice.id, { is_default: true });
    ElMessage.success(`「${voice.name}」已设为默认音色`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "设置失败");
  }
}

async function remove(voice: Voice) {
  try {
    await ElMessageBox.confirm(`删除音色「${voice.name}」？`, "确认删除", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  try {
    await voicesApi.remove(voice.id);
    ElMessage.success("已删除");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "删除失败");
  }
}

/** 试听是否计费：浏览器音色与 Edge 免费，云端供应商会真实调用并记账。 */
function previewLabel(voice: Voice): string {
  return voice.engine === "browser" || !voice.provider_id ? "试听（免费）" : "试听（计费）";
}

function previewTitle(voice: Voice): string {
  if (voice.clone_status === "deploying") return "音色还在供应商审核，审核通过后才能试听 / 合成";
  return voice.engine === "browser" || !voice.provider_id
    ? "浏览器 / Edge 本机合成，不产生费用"
    : "会真实调用供应商并记账，金额在完成提示里显示";
}

async function preview(voice: Voice) {
  if (voice.engine === "browser") {
    if (!("speechSynthesis" in window)) {
      ElMessage.error("这个浏览器不支持本机朗读");
      return;
    }
    const target = window.speechSynthesis
      .getVoices()
      .find((item) => item.voiceURI === voice.browser_voice);
    if (!target) {
      ElMessage.error("浏览器已经找不到这个音色了，请重新扫描或换一个");
      return;
    }
    const utter = new SpeechSynthesisUtterance(BROWSER_PREVIEW_TEXT);
    utter.voice = target;
    utter.lang = target.lang || "zh-CN";
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utter);
    ElMessage.success("试听中（浏览器本机，免费）");
    return;
  }
  // 云端音色每次试听都是一次真实合成并计费：已有试听文件时先问一句，别让手滑重复花钱
  if (voice.provider_id && voice.preview_url) {
    try {
      await ElMessageBox.confirm(
        "这个音色已经有试听音频了。重新试听会再合成一次并计费，要重新生成吗？",
        "已有试听音频",
        {
          confirmButtonText: "重新试听",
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
    const result = await voicesApi.preview(voice.id);
    const audio = new Audio(`${voicesApi.previewUrl(voice.id)}?t=${Date.now()}`);
    void audio.play().catch(() => undefined);
    ElMessage.success(
      result.billed
        ? `试听完成：${result.chars} 字，本次约 ¥${result.cost.toFixed(4)}`
        : "试听完成（免费音色，未计费）",
    );
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "试听失败");
  }
}

function pickClone(voice: Voice) {
  cloneTarget.value = voice;
  cloneInput.value?.click();
}

async function onCloneFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  const target = cloneTarget.value;
  if (!file || !target) return;
  try {
    const updated = await voicesApi.clone(target.id, file);
    // 如果克隆是从编辑弹窗发起的，把返回的 voice_id 回填到表单，避免用户再手填
    if (editing.value?.id === updated.id) {
      editing.value = updated;
      form.voice_id = updated.voice_id;
      form.target_model = updated.target_model;
    }
    ElMessage.success(
      updated.clone_status === "ok"
        ? "克隆完成，可直接使用"
        : "已提交，审核中（可点「查询状态」）",
    );
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "克隆失败");
  }
}

function cloneEditing() {
  if (editing.value) pickClone(editing.value);
}

async function checkClone(voice: Voice) {
  try {
    const updated = await voicesApi.cloneStatus(voice.id);
    ElMessage.info(`克隆状态：${updated.clone_status || "未开始"}`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "查询失败");
  }
}

async function openPrefetch() {
  prefetchForm.scope = "current";
  prefetchForm.next_n = 1;
  prefetchForm.chapter_from = currentIdx.value;
  prefetchForm.chapter_to = currentIdx.value;
  prefetchForm.concurrency = 3;
  prefetchOpen.value = true;
  prefetchLoading.value = true;
  budgetKnown.value = false;
  try {
    const [chapterList, current, status, book] = await Promise.all([
      chapters.value.length ? Promise.resolve(chapters.value) : booksApi.chapters(props.bookId),
      booksApi.progress(props.bookId),
      usageApi.status(),
      booksApi.get(props.bookId),
    ]);
    chapters.value = chapterList;
    progress.value = current;
    bookPolicy.value = (book.tts_policy as TtsPolicy | null) ?? "inherit";
    budgetKnown.value = true;
    const remaining = (status.policies ?? [])
      .map((item) => item.remaining)
      .sort((a, b) => a - b);
    budgetRemaining.value = remaining.length ? remaining[0] : null;
    prefetchForm.chapter_from = current.chapter_idx ?? 0;
    prefetchForm.chapter_to = current.chapter_idx ?? 0;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取章节失败");
  } finally {
    prefetchLoading.value = false;
  }
}

async function submitPrefetch() {
  const body: SpeechPrefetchIn = {
    scope: prefetchForm.scope,
    next_n: Math.max(1, prefetchForm.next_n),
    chapter_from: prefetchForm.chapter_from,
    chapter_to: prefetchForm.chapter_to,
    risk_ack: "",
    concurrency: prefetchForm.concurrency,
  };
  if (planned.value.length > 5) {
    pendingPrefetch.value = body;
    strongOpen.value = true;
    return;
  }
  await sendPrefetch(body);
}

async function onStrongConfirm() {
  const body = pendingPrefetch.value;
  pendingPrefetch.value = null;
  if (!body) return;
  await sendPrefetch({ ...body, risk_ack: "我已知晓风险" });
}

async function sendPrefetch(body: SpeechPrefetchIn) {
  try {
    const result = await voicesApi.prefetch(props.bookId, body);
    const skipped = result.skipped ?? 0;
    const suffix = skipped
      ? `；${skipped} 章当前音色已就绪，已跳过`
      : `（约 ${result.chars.toLocaleString()} 字）`;
    ElMessage.success(`已入队 ${result.enqueued} 章${suffix}`);
    prefetchOpen.value = false;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "预生成失败");
  }
}

async function openSpeech() {
  speechOpen.value = true;
  speechChapter.value = currentIdx.value;
  await loadSpeech();
}

async function loadSpeech() {
  speechLoading.value = true;
  try {
    speech.value = await booksApi.prepareSpeech(props.bookId, speechChapter.value);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取句子失败");
  } finally {
    speechLoading.value = false;
  }
}

async function correct(
  row: UtteranceOut,
  field: "speaker_id" | "voice_profile_id",
  value: number | null,
) {
  try {
    const body =
      field === "speaker_id" ? { speaker_id: value } : { voice_profile_id: value };
    await voicesApi.correctUtterance(row.id, body);
    if (field === "speaker_id") row.speaker_id = value;
    else row.voice_profile_id = value;
    ElMessage.success("已改，这句的缓存音频已作废");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "修改失败");
  }
}

function toNumber(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

onMounted(() => {
  void load();
  loadBrowserVoices();
  if ("speechSynthesis" in window) {
    window.speechSynthesis.onvoiceschanged = loadBrowserVoices;
  }
});

onBeforeUnmount(() => {
  if ("speechSynthesis" in window) {
    window.speechSynthesis.onvoiceschanged = null;
    window.speechSynthesis.cancel();
  }
});
</script>

<template>
  <section v-loading="loading" class="vp">
    <header class="vp-head">
      <div class="vp-intro">
        <h2>音色</h2>
        <p class="vp-sub">
          不限数量、名字随便起；绑定在角色卡上。当前自定义音色 {{ customCount }} 个。
        </p>
      </div>
      <div class="vp-actions">
        <button class="ghost" @click="openSpeech">
          <el-icon><Headset /></el-icon>
          逐句纠正
        </button>
        <button class="ghost" @click="openPrefetch">
          <el-icon><VideoPlay /></el-icon>
          预生成范围…
        </button>
        <button class="ghost primary" @click="openCreate">
          <el-icon><Plus /></el-icon>
          新增音色
        </button>
      </div>
    </header>

    <p v-if="!providers.length" class="vp-tip">
      还没配 TTS 供应商：现在只能用 Edge 免费音色。到「模型配置 → 语音合成」加一个即可用云端音色/克隆。
    </p>
    <p v-else-if="narratorUsesEdge" class="vp-tip">
      已配置 {{ providers.length }} 家 TTS 供应商，但默认旁白仍是 Edge（免费）。朗读用哪个声音由音色档案决定，
      「模型供应商」页的「设为默认」不会改这里：编辑「旁白」选供应商并填音色 ID，或新增一个旁白音色后点「设为默认音色」。
    </p>

    <section class="vp-browser">
      <header>
        <b>浏览器兜底音色</b>
        <span>每个地区只留一对（男 / 女）· 服务端 TTS 失败时才用 · 本机音色不联网</span>
        <button class="ghost tiny" @click="loadBrowserVoices">重新扫描</button>
      </header>
      <div v-if="browserVoices.length" class="vp-browser-list">
        <div
          v-for="voice in browserVoices"
          :key="voice.id"
          class="vp-browser-item"
          :class="{ on: voice.id === browserVoiceId }"
        >
          <span class="vp-browser-name">
            <b>{{ voice.name }}</b>
            <small>
              {{ voice.region }} · {{ voice.gender === "male" ? "男声" : "女声" }}
              <template v-if="!voice.offline"> · 需联网</template>
            </small>
          </span>
          <button class="ghost tiny" @click="previewBrowser(voice)">试听（免费）</button>
          <button
            class="ghost tiny"
            :class="{ primary: voice.id === browserVoiceId }"
            @click="setBrowserVoice(voice)"
          >
            {{ voice.id === browserVoiceId ? "已选" : "设为兜底音色" }}
          </button>
        </div>
      </div>
      <p v-else class="vp-tip">
        浏览器还没暴露本机音色（有些浏览器要等页面加载完）；服务端 TTS 正常时不影响朗读。
      </p>
      <p
        v-if="browserVoices.length && !browserVoices.some((voice) => voice.region === '粤语')"
        class="vp-tip"
      >
        当前浏览器没有暴露粤语音色（Chrome 常见；Edge 的在线粤语也可能还没加载）。想要粤语，
        可以直接在下面「新增音色」里选 Edge 的「雲龍 / 曉曼」，或给系统装粤语语音包后点「重新扫描」。
      </p>
    </section>

    <div class="vp-grid">
      <article v-for="voice in list?.items ?? []" :key="voice.id" class="vp-card">
        <div class="vp-card-head">
          <b>{{ voice.name }}</b>
          <span v-if="voice.is_default" class="vp-badge">默认</span>
          <span v-if="voice.is_custom" class="vp-badge custom">自定义</span>
          <span v-if="voice.engine === 'browser'" class="vp-badge">浏览器</span>
        </div>
        <p class="vp-line">
          {{ voice.role === "narrator" ? "旁白" : voice.role === "extra" ? "配角" : "角色" }}
          <template v-if="voice.entity_name"> · 绑定 {{ voice.entity_name }}</template>
        </p>
        <p class="vp-line">
          {{
            voice.engine === "browser"
              ? "浏览器本机（兜底）"
              : voice.provider_id
                ? `${voice.provider_name} · ${voice.voice_id || "未选音色"}`
                : "Edge（免费）"
          }}
        </p>
        <p v-if="voice.clone_status" class="vp-line" :class="{ warn: voice.clone_status === 'failed' }">
          克隆：{{ voice.clone_status === "ok" ? "可用" : voice.clone_status === "deploying" ? "审核中" : "失败" }}
        </p>

        <div class="vp-card-actions">
          <button
            class="ghost"
            @click="preview(voice)"
            :title="previewTitle(voice)"
            :disabled="voice.clone_status === 'deploying'"
          >
            <el-icon><Microphone /></el-icon>
            {{ previewLabel(voice) }}
          </button>
          <button v-if="!voice.is_default" class="ghost" @click="setDefault(voice)">
            设为默认音色
          </button>
          <button
            v-if="voice.provider_id && voice.can_clone"
            class="ghost"
            title="上传参考音频到供应商，立即写入这个音色档案"
            @click="pickClone(voice)"
          >
            上传克隆
          </button>
          <button
            v-if="voice.clone_status === 'deploying'"
            class="ghost"
            @click="checkClone(voice)"
          >
            查询状态
          </button>
          <button class="ghost" @click="openEdit(voice)">
            <el-icon><Edit /></el-icon>
            编辑
          </button>
          <button class="ghost danger" @click="remove(voice)">
            <el-icon><Delete /></el-icon>
            删除
          </button>
        </div>
      </article>
    </div>

    <input
      ref="cloneInput"
      type="file"
      accept="audio/mpeg,audio/mp3,audio/wav,audio/mp4"
      hidden
      @change="onCloneFile"
    />

    <el-dialog
      v-model="dialogOpen"
      :title="editing ? '编辑音色' : '新增音色'"
      width="560px"
      :close-on-click-modal="false"
    >
      <el-form label-width="92px">
        <el-form-item label="名字">
          <el-input v-model="form.name" placeholder="旁白 / 男主 / 老道士…" maxlength="64" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="form.role">
            <el-option label="旁白" value="narrator" />
            <el-option label="角色" value="character" />
            <el-option label="配角" value="extra" />
          </el-select>
        </el-form-item>
        <el-form-item label="绑定角色">
          <el-select v-model="form.entity_id" clearable placeholder="不绑定">
            <el-option
              v-for="item in characters"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="供应商">
          <el-select
            v-model="form.provider_id"
            clearable
            placeholder="Edge（免费）"
            @change="onProviderChange"
          >
            <el-option label="浏览器本机（兜底）" :value="-1" />
            <el-option
              v-for="item in providers"
              :key="item.id"
              :label="`${item.name}（${item.model}）`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="isBrowserProvider" label="浏览器音色">
          <el-select v-model="form.voice_id" placeholder="选一个">
            <el-option
              v-for="item in browserVoices"
              :key="item.id"
              :label="`${item.region} · ${item.gender === 'male' ? '男声' : '女声'} · ${item.name}`"
              :value="item.id"
            />
          </el-select>
          <p class="vp-inline-tip">由浏览器本机朗读；点右下角「保存」后生效，免费。</p>
        </el-form-item>
        <el-form-item v-else-if="!selectedProvider" label="音色">
          <el-select v-model="form.voice_id" placeholder="选一个" @change="onVoiceChange">
            <el-option-group v-if="browserVoices.length" label="浏览器本机（免费，不联网）">
              <el-option
                v-for="item in browserVoices"
                :key="`browser:${item.id}`"
                :label="`${item.region} · ${item.gender === 'male' ? '男声' : '女声'} · ${item.name}`"
                :value="`browser:${item.id}`"
              />
            </el-option-group>
            <el-option-group label="服务端 Edge（免费）">
              <el-option
                v-for="item in edgeVoices"
                :key="item.id"
                :label="item.label"
                :value="item.id"
              />
            </el-option-group>
          </el-select>
          <p class="vp-inline-tip">
            服务端 Edge 音质自然但每句要合成；浏览器本机免费、即时，但音质取决于系统。
          </p>
        </el-form-item>
        <template v-else>
          <el-form-item label="音色 ID">
            <el-input v-model="form.voice_id" placeholder="供应商的音色 ID / 克隆返回的 ID" />
          </el-form-item>
          <el-form-item label="目标模型">
            <el-input
              v-model="form.target_model"
              placeholder="克隆音色必填（千问要求与合成模型一致）"
            />
          </el-form-item>
          <el-form-item v-if="selectedProvider?.can_clone" label="克隆音色">
            <template v-if="editing">
              <button type="button" class="ghost" @click="cloneEditing">上传参考音频</button>
              <span v-if="editing.clone_status" class="vp-inline-tip">
                状态：{{ editing.clone_status === "ok" ? "可用" : editing.clone_status === "deploying" ? "审核中" : "失败" }}
              </span>
              <p class="vp-inline-tip">
                支持 mp3 / wav / m4a，≤10 MB；千问是异步审核，保存后可在卡片上「查询状态」。
              </p>
            </template>
            <p v-else class="vp-inline-tip">先保存这个音色，再点卡片上的「克隆」上传参考音频。</p>
          </el-form-item>
          <el-form-item v-if="selectedProvider?.can_design" label="提示词设计">
            <template v-if="editing">
              <el-input
                v-model="designForm.prompt"
                class="vp-design-input"
                type="textarea"
                :rows="3"
                maxlength="500"
                show-word-limit
                placeholder="例如：低沉有磁性的中年男声，语速偏慢，吐字清晰，适合纪录片解说"
              />
              <el-input
                v-model="designForm.preview_text"
                class="vp-design-input"
                maxlength="500"
                show-word-limit
                placeholder="试听文本（千问要求 15–200 字）"
              />
              <button type="button" class="ghost" :disabled="designing" @click="runDesign">
                {{ designing ? "生成中…" : "生成音色并试听" }}
              </button>
              <p class="vp-inline-tip">
                以当前供应商文档为准；创建音色免费，预览音频可能计费。若上游拒绝，会显示供应商原始错误。
              </p>
            </template>
            <p v-else class="vp-inline-tip">先保存这个音色，再回来用提示词生成。</p>
          </el-form-item>
        </template>
        <el-form-item label="语速">
          <el-slider v-model="form.speed" :min="0.5" :max="2" :step="0.05" show-input />
        </el-form-item>
        <el-form-item label="音调">
          <el-slider v-model="form.pitch" :min="-12" :max="12" :step="1" show-input />
        </el-form-item>
      </el-form>
      <template #footer>
        <span class="vp-footer-tip">
          克隆 / 上传 / 设计会立即写入服务端；取消只关闭窗口，不会撤销已生成的音色。
        </span>
        <button class="ghost" @click="dialogOpen = false">取消</button>
        <button class="ghost primary" :disabled="saving" @click="save">
          {{ saving ? "保存中…" : "保存" }}
        </button>
      </template>
    </el-dialog>

    <el-dialog v-model="prefetchOpen" title="预生成朗读" width="560px">
      <p class="vp-hint">按范围把整章句子合成好；已有当前音色音频的句子会跳过，旧音色的缓存会重新合成。</p>
      <el-form v-loading="prefetchLoading" label-width="92px">
        <el-form-item label="范围">
          <el-radio-group v-model="prefetchForm.scope">
            <el-radio-button value="current">当前章</el-radio-button>
            <el-radio-button value="next_n">下 N 章</el-radio-button>
            <el-radio-button value="range">指定区间</el-radio-button>
            <el-radio-button value="all">全书</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="prefetchForm.scope === 'next_n'" label="N">
          <el-input-number v-model="prefetchForm.next_n" :min="1" :max="50" />
        </el-form-item>
        <el-form-item v-if="prefetchForm.scope === 'range'" label="区间">
          <el-input-number v-model="prefetchForm.chapter_from" :min="0" />
          <span class="vp-range-sep">→</span>
          <el-input-number v-model="prefetchForm.chapter_to" :min="0" />
        </el-form-item>
        <el-form-item label="并发">
          <el-radio-group v-model="prefetchForm.concurrency">
            <el-radio-button :value="1">1 路</el-radio-button>
            <el-radio-button :value="2">2 路</el-radio-button>
            <el-radio-button :value="3">3 路（推荐）</el-radio-button>
            <el-radio-button :value="4">4 路</el-radio-button>
          </el-radio-group>
          <p class="vp-inline-tip">
            同时发给 TTS 的句子数，用来把等待时间叠起来；每句仍是独立音频，句级高亮、拖动、逐句纠正都不受影响。
            上游 429 限流时调到 1–2 路。
          </p>
        </el-form-item>
        <el-form-item label="读到未预生成">
          <el-select v-model="bookPolicy" style="width: 100%" @change="savePolicy">
            <el-option label="跟随全局设置" value="inherit" />
            <el-option label="智能 · 有音频用音色，缺的用浏览器朗读（免费）" value="ask" />
            <el-option label="整章 Edge-TTS · 服务端合成，免费" value="edge" />
            <el-option label="整章云端 TTS · 按字符计费" value="cloud" />
          </el-select>
          <p class="vp-inline-tip">
            只决定「本章缺音频的句子默认怎么办」，播放条里随时可以临时切换。
            「智能」不会花钱：没合成的句子用浏览器朗读，已合成的仍用原音色。
          </p>
        </el-form-item>
        <p class="vp-plan">
          将生成 <b>{{ planned.length }}</b> 章 / 约
          <b>{{ plannedChars.toLocaleString() }}</b> 字
          <template v-if="estimatedCost !== null"> · 估算 ¥{{ estimatedCost.toFixed(4) }}</template>
        </p>
        <p class="vp-hint">
          估算按整章字数算，是上限；已有当前音色音频的句子会跳过，不会重复计费。
        </p>
      </el-form>
      <template #footer>
        <button class="ghost" @click="prefetchOpen = false">取消</button>
        <button class="ghost primary" @click="submitPrefetch">开始预生成</button>
      </template>
    </el-dialog>

    <el-dialog v-model="speechOpen" title="逐句纠正" width="760px" @open="loadSpeech">
      <div class="vp-speech-tools">
        <span>第</span>
        <el-input-number v-model="speechChapter" :min="0" size="small" />
        <span>章</span>
        <button class="ghost" @click="loadSpeech">载入</button>
        <small>加粗 = 当前音色已合成；改动会作废这一句的音频，下次播放重合成。</small>
      </div>
      <div v-loading="speechLoading" class="vp-speech">
        <div
          v-for="row in (speech?.utterances ?? []).slice(0, 200)"
          :key="row.id"
          class="vp-row"
          :class="{ ready: row.ready }"
        >
          <span class="vp-row-kind" :class="row.kind">{{ row.kind === "dialogue" ? "对白" : "旁白" }}</span>
          <span class="vp-row-text">{{ row.text }}</span>
          <span v-if="row.ready" class="vp-row-ready" title="当前音色已合成，播放这句不用等">
            已合成
          </span>
          <el-select
            :model-value="row.speaker_id ?? undefined"
            size="small"
            clearable
            placeholder="说话人"
            class="vp-row-select"
            @update:model-value="correct(row, 'speaker_id', toNumber($event))"
          >
            <el-option
              v-for="item in characters"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>
          <el-select
            :model-value="row.voice_profile_id ?? undefined"
            size="small"
            clearable
            placeholder="音色"
            class="vp-row-select"
            @update:model-value="correct(row, 'voice_profile_id', toNumber($event))"
          >
            <el-option
              v-for="item in list?.items ?? []"
              :key="item.id"
              :label="item.name"
              :value="item.id"
            />
          </el-select>
        </div>
        <p v-if="(speech?.utterances ?? []).length > 200" class="vp-hint">
          只列前 200 句（这章共 {{ speech?.utterances.length }} 句）。
        </p>
        <p v-if="!(speech?.utterances ?? []).length && !speechLoading" class="vp-hint">
          这一章还没有句子表。
        </p>
      </div>
    </el-dialog>

    <RiskConfirm
      v-model:open="riskOpen"
      title="自定义音色超过 3 个"
      message="自定义音色越多，合成时要切换的供应商与音色就越多，可能带来更高的性能开销和多份 API 账单。"
      :details="[
        `当前已有 ${customCount} 个自定义音色，再加就是 ${customCount + 1} 个`,
        '每个云端音色都会按字符单独计费；试听同样计费',
        '预生成整章时，多个音色会分别调用供应商',
      ]"
      @confirm="onRiskConfirm"
    />

    <StrongConfirm
      v-model:open="strongOpen"
      title="确认预生成范围"
      message="这个范围超过 5 章，可能产生较大账单。"
      :details="strongDetails"
      @confirm="onStrongConfirm"
    />
  </section>
</template>

<style scoped>
.vp-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
  margin-bottom: var(--sp-4);
}

.vp-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.3rem;
  letter-spacing: 0.05em;
}

/* 标题块允许被压窄，否则它把右边三个按钮挤成竖排汉字 */
.vp-intro {
  min-width: 0;
  flex: 1 1 auto;
}

.vp-sub,
.vp-hint {
  margin: var(--sp-1) 0 0;
  color: var(--fg-3);
  font-size: 0.86rem;
}

.vp-actions {
  display: flex;
  gap: var(--sp-2);
}

.vp-tip {
  margin: 0 0 var(--sp-4);
  padding: var(--sp-2) var(--sp-3);
  border-left: 3px solid var(--accent-2);
  background: var(--bg-2);
  color: var(--fg-2);
  font-size: 0.88rem;
}

/* 浏览器兜底音色：和 Edge / 云端音色分开放，避免误以为它也走服务端 */
.vp-browser {
  margin-bottom: var(--sp-4);
  padding: var(--sp-3);
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  background: color-mix(in srgb, var(--bg-2) 55%, transparent);
}
.vp-browser > header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}
.vp-browser > header b {
  font-size: 0.95rem;
}
.vp-browser > header span {
  color: var(--fg-3);
  font-size: 11px;
}
.vp-browser-list {
  display: grid;
  /* min(100%, 360px)：容器比 360px 还窄时（手机）按容器宽排一列，
     否则 auto-fill 会硬撑出 360px，整页横向滚 */
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 360px), 1fr));
  gap: var(--sp-2);
  max-height: 300px;
  overflow-y: auto;
  padding-right: 4px;
}
.vp-browser-item {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2);
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: var(--bg);
}
.vp-browser-item button {
  flex: none;
  white-space: nowrap;
}
.vp-browser-item.on {
  border-color: var(--accent);
}
.vp-browser-name {
  display: flex;
  flex-direction: column;
  min-width: 0;
  margin-right: auto;
}
.vp-browser-name b {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 500;
}
.vp-browser-name small {
  color: var(--fg-3);
  font-size: 10px;
}
.vp-inline-tip {
  width: 100%;
  margin: 4px 0 0;
  color: var(--fg-3);
  font-size: 11px;
  line-height: 1.6;
}
.vp-design-input {
  width: 100%;
  margin-bottom: var(--sp-2);
}
.vp-footer-tip {
  margin-right: auto;
  color: var(--fg-3);
  font-size: 11px;
  line-height: 1.5;
  text-align: left;
  max-width: 320px;
}

.vp-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: var(--sp-3);
}

.vp-card {
  padding: var(--sp-4);
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.vp-card-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.vp-badge {
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--hair);
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.vp-badge.custom {
  color: var(--accent-2);
  border-color: var(--accent-2);
}

.vp-line {
  margin: var(--sp-1) 0 0;
  color: var(--fg-3);
  font-size: 0.86rem;
}

.vp-line.warn {
  color: var(--accent);
}

.vp-card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}

.vp-plan {
  margin: var(--sp-3) 0 0;
  color: var(--fg-2);
  font-size: 0.9rem;
}

.vp-range-sep {
  margin: 0 var(--sp-2);
  color: var(--fg-3);
}

.vp-speech-tools {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
  font-size: 0.9rem;
}

.vp-speech-tools small {
  color: var(--fg-3);
  margin-left: auto;
}

.vp-speech {
  max-height: 50vh;
  overflow: auto;
  border-top: 1px solid var(--hair);
}

.vp-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) 0;
  border-bottom: 1px solid var(--hair);
}

.vp-row-kind {
  flex: none;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  font-size: var(--fs-micro);
  border: 1px solid var(--hair);
  color: var(--fg-3);
}

.vp-row-kind.dialogue {
  color: var(--accent);
  border-color: var(--accent);
}

.vp-row-text {
  flex: 1;
  font-size: 0.86rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 已用当前音色合成好的句子：加粗 + 小标，扫一眼就知道哪句不用等 */
.vp-row.ready .vp-row-text {
  font-weight: 600;
}
.vp-row-ready {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--accent-2);
  border-radius: var(--radius-pill);
  color: var(--accent-2);
  font-size: var(--fs-micro);
  white-space: nowrap;
}

.vp-row-select {
  width: 130px;
  flex: none;
}

.ghost.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--bg);
}

/* 窄屏：页眉按钮另起一行，音色卡单列。
   断点用 900 而不是 720：内容溢出时手机浏览器会把 innerWidth 撑大，
   ≤720 的规则会因此失效（同 app.css「宽表」一节的说明）。 */
@media (max-width: 900px) {
  .vp-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }
  .vp-actions {
    flex-wrap: wrap;
    width: 100%;
  }
  .vp-browser > header {
    flex-wrap: wrap;
    gap: var(--sp-1) var(--sp-2);
  }
  /* 逐句纠正的行：句子占满一行，音色下拉另起一行，别横着挤 */
  .vp-row {
    flex-wrap: wrap;
  }
  .vp-row-text {
    flex: 1 1 100%;
    order: 3;
  }
  .vp-row-select {
    flex: 1 1 auto;
    width: auto;
    min-width: 0;
  }
  .vp-speech-tools {
    flex-wrap: wrap;
  }
}
</style>
