<script setup lang="ts">
// 右边固定的判断栏（审核页改版，先做国别）。从上到下：问题、口径、依据、试验（折叠）、你的判断、理由、备注、提交。
// 程序的初判在人选完以后才请求、才显示；不一致要写一句说明；点开过的出处随提交带上。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { getPanel, getReasons, submitJudgment, type PanelCompare, type PanelResp, type PendingRow, type ReasonOpt, type Reasons } from "../api";
import { buildCountryBody, chosenValue, DEFAULT_BASIS, validateCountry, type Pick } from "../judgeLogic";
import PanelSection from "./PanelSection.vue";

const props = defineProps<{ row: PendingRow }>();
const emit = defineEmits<{ (e: "submitted"): void; (e: "skip"): void }>();

const panel = ref<PanelResp | null>(null);
const loading = ref(false);
const loadError = ref("");
const reasons = ref<Reasons | null>(null);

const pick = ref<Pick>("");
const country = ref("");
const reason = ref("");
const note = ref("");
const missing = ref("");
const disagree = ref("");
const compare = ref<PanelCompare | null>(null);
const compareErr = ref("");
const opened = ref<string[]>([]);
const openedAt = ref(Date.now());
const busy = ref(false);
const error = ref("");

const basis = computed<ReasonOpt[]>(() => {
  const k = pick.value;
  if (k !== "cn" && k !== "other" && k !== "unsure") return [];
  return reasons.value?.country_basis?.[k] ?? DEFAULT_BASIS[k];
});
const labelOf = (code: string) => basis.value.find((b) => b.code === code)?.label ?? code;
const agree = computed(() => (compare.value ? compare.value.agree : null));

function reset() {
  pick.value = "";
  country.value = "";
  reason.value = "";
  note.value = "";
  missing.value = "";
  disagree.value = "";
  compare.value = null;
  compareErr.value = "";
  opened.value = [];
  error.value = "";
  openedAt.value = Date.now();
}

async function load() {
  reset();
  panel.value = null;
  loadError.value = "";
  loading.value = true;
  const id = props.row.object.id;
  try {
    panel.value = await getPanel("country", id);
    if (!reasons.value) reasons.value = await getReasons().catch(() => null);
  } catch (e) {
    if (props.row.object.id === id) loadError.value = e instanceof Error ? e.message : "依据加载失败";
  } finally {
    loading.value = false;
  }
}
watch(() => props.row.object.id, load, { immediate: true });

// 选完才问程序的初判（国别：选“是”立刻问；选“不是”要填好两位代码再问）
let seq = 0;
async function fetchCompare() {
  compare.value = null;
  compareErr.value = "";
  const v = chosenValue(pick.value, country.value);
  if (!v) return;
  const my = ++seq;
  try {
    const r = await getPanel("country", props.row.object.id, undefined, v);
    if (my === seq) compare.value = r.compare ?? null;
    if (my === seq && !r.compare) compareErr.value = "程序初判暂时取不到";
  } catch {
    if (my === seq) compareErr.value = "程序初判暂时取不到";
  }
}
function choose(p: Pick) {
  pick.value = p;
  reason.value = "";
  disagree.value = "";
  error.value = "";
  fetchCompare();
}
watch(country, () => pick.value === "other" && fetchCompare());
onBeforeUnmount(() => seq++);

function onOpen(url: string) {
  if (!opened.value.includes(url)) opened.value.push(url);
}

const form = computed(() => ({
  pick: pick.value,
  country: country.value,
  reason: reason.value,
  note: note.value,
  missing: missing.value,
  disagree: disagree.value,
  agree: agree.value,
}));

async function submit() {
  const msg = validateCountry(form.value);
  if (msg) {
    error.value = msg;
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const seconds = Math.max(0, Math.round((Date.now() - openedAt.value) / 1000));
    await submitJudgment(buildCountryBody(form.value, props.row.object.id, { seconds, opened: opened.value, labelOf }));
    emit("submitted");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "没有提交成功";
  } finally {
    busy.value = false;
  }
}

const programText = computed(() => {
  const c = compare.value;
  if (!c) return "";
  const what = c.program_pick_label ?? c.program_pick ?? "没有初判";
  return `程序的初判：${what}${c.source ? `（${c.source}）` : ""}。`;
});
</script>

<template>
  <aside class="side">
    <div v-if="loading" class="muted">依据加载中……</div>
    <div v-else-if="loadError" class="err">{{ loadError }}</div>
    <template v-else-if="panel">
      <div>
        <div class="q">{{ panel.question }}</div>
        <div class="obj">
          {{ panel.subject.name }}<small v-if="panel.subject.sub">{{ panel.subject.sub }}</small>
        </div>
      </div>
      <div v-if="panel.rule" class="rule"><b>怎么算：</b>{{ panel.rule }}</div>

      <PanelSection v-for="s in panel.sections" :key="s.key" :section="s" @open="onOpen" />

      <details v-if="panel.trials?.length" class="trials">
        <summary>它的试验（{{ panel.trials_n ?? panel.trials.length }} 个）</summary>
        <div v-for="t in panel.trials" :key="t.nct" class="tr">
          <code>{{ t.nct }}</code>
          <span v-if="t.phase">　{{ t.phase }}</span>
          <span v-if="t.conditions" class="m">　治 {{ t.conditions }}</span>
        </div>
      </details>

      <section>
        <h3>你的判断</h3>
        <div class="opts">
          <button type="button" class="opt" :class="{ on: pick === 'cn' }" @click="choose('cn')">是中国企业</button>
          <button type="button" class="opt" :class="{ on: pick === 'other' }" @click="choose('other')">不是<small>选国家</small></button>
          <button type="button" class="opt" :class="{ on: pick === 'unsure' }" @click="choose('unsure')">拿不准</button>
        </div>
        <button type="button" class="exit" :class="{ on: pick === 'insufficient' }" @click="choose('insufficient')">
          依据不够，没法判（写缺什么）
        </button>
        <div v-if="pick === 'other'" class="line">
          国家代码（两位，如 US）：<input v-model="country" class="cc" maxlength="2" placeholder="US" />
        </div>
        <div v-if="compare" class="after" :class="{ bad: agree === false }">
          {{ programText }}<b>{{ agree === true ? "和你一致。" : agree === false ? "和你不一致，请在下面写一句说明，老师会看到。" : "" }}</b>
        </div>
        <div v-else-if="compareErr" class="after">{{ compareErr }}</div>
      </section>

      <section v-if="pick === 'insufficient'">
        <h3>缺什么（必填）</h3>
        <textarea v-model="missing" :placeholder="reasons?.insufficient_hint ?? '例如：没有年报，查不到注册地'" />
      </section>
      <template v-else-if="pick">
        <section>
          <h3>凭哪一条判的（必选）</h3>
          <div class="chips">
            <button v-for="b in basis" :key="b.code" type="button" class="chip" :class="{ on: reason === b.code }" @click="reason = b.code">{{ b.label }}</button>
          </div>
        </section>
        <section v-if="agree === false">
          <h3>和程序初判不一致的说明（必填）</h3>
          <textarea v-model="disagree" placeholder="你看到了什么，所以不同意程序" />
        </section>
        <section>
          <h3>备注（选填）</h3>
          <textarea v-model="note" placeholder="可以补一句：你看了原件的哪一段" />
        </section>
      </template>

      <div v-if="error" class="err">{{ error }}</div>

      <div class="foot">
        <small>{{ panel.consequence ?? "老师通过后才生效，能撤。" }}</small>
        <button type="button" class="b ghost" @click="emit('skip')">跳过</button>
        <button type="button" class="b pri" :disabled="busy" @click="submit">提交给老师</button>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.side {
  background: #fff;
  border: 1px solid var(--rv-line);
  border-radius: 12px;
  padding: 20px 24px 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  position: sticky;
  top: 12px;
  max-height: calc(100vh - 76px);
  overflow: auto;
}
.q {
  font-size: 13px;
  color: var(--rv-mute);
  letter-spacing: 0.5px;
}
.obj {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.25;
  margin-top: 2px;
  word-break: break-word;
}
.obj small {
  display: block;
  font-size: 13.5px;
  font-weight: 400;
  color: var(--rv-ink2);
  margin-top: 4px;
}
h3 {
  font-size: 13px;
  color: var(--rv-mute);
  font-weight: 600;
  margin: 0 0 8px;
  letter-spacing: 0.5px;
}
.rule {
  font-size: 13px;
  color: var(--rv-ink2);
  background: var(--rv-tint2);
  border-radius: 10px;
  padding: 10px 14px;
  border: 1px dashed #cfe0da;
}
.trials {
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  overflow: hidden;
}
.trials summary {
  padding: 10px 14px;
  font-size: 14px;
  cursor: pointer;
  color: var(--rv-ink2);
  background: var(--rv-tint2);
}
.tr {
  padding: 8px 14px;
  border-top: 1px solid var(--rv-line);
  font-size: 13.5px;
}
.tr code {
  font: 12.5px Consolas, monospace;
  color: var(--rv-brand2);
}
.tr .m {
  color: var(--rv-mute);
}
.opts {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr;
  gap: 10px;
}
.opt {
  border: 1.5px solid var(--rv-line);
  border-radius: 10px;
  padding: 12px 10px;
  text-align: center;
  font-size: 15px;
  font-weight: 600;
  background: #fff;
  color: var(--rv-ink);
  cursor: pointer;
}
.opt small {
  display: block;
  font-weight: 400;
  font-size: 12px;
  color: var(--rv-mute);
  margin-top: 2px;
}
.opt.on {
  border-color: var(--rv-brand2);
  background: var(--rv-tint);
  color: var(--rv-brand);
}
.exit {
  margin-top: 8px;
  width: 100%;
  border: 1px dashed var(--rv-line);
  border-radius: 10px;
  background: #fff;
  color: var(--rv-ink2);
  padding: 8px;
  font-size: 13.5px;
  cursor: pointer;
}
.exit.on {
  border: 1.5px solid var(--rv-amber);
  background: var(--rv-amberbg);
  color: var(--rv-amber);
}
.line {
  margin-top: 8px;
  font-size: 14px;
}
.cc {
  width: 56px;
  text-transform: uppercase;
  border: 1px solid var(--rv-line);
  border-radius: 6px;
  padding: 4px 8px;
  font: inherit;
}
.after {
  margin-top: 8px;
  font-size: 13px;
  color: var(--rv-ink2);
  background: var(--rv-tint2);
  border-radius: 8px;
  padding: 6px 12px;
}
.after.bad {
  background: var(--rv-amberbg);
  color: var(--rv-amber);
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.chip {
  font-size: 13px;
  border: 1px solid var(--rv-line);
  border-radius: 99px;
  padding: 3px 12px;
  color: var(--rv-ink2);
  background: #fff;
  cursor: pointer;
}
.chip.on {
  border-color: var(--rv-brand2);
  color: var(--rv-brand2);
  background: var(--rv-tint);
}
textarea {
  width: 100%;
  box-sizing: border-box;
  min-height: 52px;
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  padding: 10px 12px;
  font: inherit;
  font-size: 14px;
  color: var(--rv-ink);
  resize: vertical;
}
.err {
  color: var(--rv-red);
  background: var(--rv-redbg);
  border-radius: 8px;
  padding: 6px 12px;
  font-size: 13.5px;
}
.foot {
  margin-top: auto;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 0 14px;
  border-top: 1px solid var(--rv-line);
  position: sticky;
  bottom: 0;
  background: #fff;
}
.foot small {
  color: var(--rv-mute);
  font-size: 12.5px;
  flex: 1;
}
.b {
  border-radius: 8px;
  padding: 7px 16px;
  font-size: 14px;
  border: 1px solid var(--rv-brand2);
  cursor: pointer;
  white-space: nowrap;
}
.b.pri {
  background: var(--rv-brand2);
  color: #fff;
}
.b.pri:disabled {
  opacity: 0.6;
}
.b.ghost {
  background: #fff;
  border-color: var(--rv-line);
  color: var(--rv-ink2);
}
</style>
