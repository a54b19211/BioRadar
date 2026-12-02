<script setup lang="ts">
// 右边固定的判断栏（审核页改版，先做国别）。从上到下：问题、口径、依据、试验（折叠）、你的判断、理由、备注、提交。
// 程序的初判在人选完以后才请求、才显示；不一致要写一句说明；点开过的出处随提交带上。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { getInitial, getPanel, getReasons, submitJudgment, type DrugSection, type GroupSubmission, type PanelCompare, type PanelResp, type PendingRow, type ReasonOpt, type Reasons } from "../api";
import { countryLabel } from "../countries";
import { consequenceText, basisFor, buildCountryBody, chosenValue, DEFAULT_BASIS, NOTE_MIN, validateCountry, type Pick } from "../judgeLogic";
import { buildDrugBody, validateDrug, type DrugPick } from "../judgeLogic";
import PanelSection from "./PanelSection.vue";
import PanelCompareTable from "./PanelCompare.vue";
import PanelDrug from "./PanelDrug.vue";

// 老师屏也用这一栏：传 review（学生的那条提交）就是老师模式——依据照旧，“你的判断”换成学生的判断，底部是通过/驳回。
const props = defineProps<{ row: { kind: PendingRow["kind"]; object: PendingRow["object"]; other: PendingRow["other"] }; review?: GroupSubmission; busy?: boolean; stale?: boolean; own?: boolean; staff?: boolean }>();
const emit = defineEmits<{ (e: "submitted"): void; (e: "skip"): void; (e: "approve"): void; (e: "reject", reason: string): void; (e: "goto", id: string): void }>();
const teacher = computed(() => !!props.review);
// 只给老师看的栏（程序记录、r7）：老师审学生的提交时看得到，老师自己在研发代号栏判的时候（staff）也看得到
const seeNotes = computed(() => teacher.value || !!props.staff);
// 同药、认药的面板是 object / other + 按 key 的栏（见 面板接口-同药认药.md），没有 subject / items
const isDrug = computed(() => props.row.kind === "same_drug" || props.row.kind === "drug_link");
const isName = computed(() => props.row.kind === "not_drug_name"); // 是不是药名（R7）：面板按普通栏画，判断走药这一支
const isRaw = computed(() => isDrug.value || isName.value); // 按 key 原样渲染的面板（同药、认药、药名）
const isJudge = computed(() => isDrug.value || isName.value); // 用“同药、认药”这套判断控件的类别
const drugSections = computed(() => (panel.value?.sections ?? []) as unknown as DrugSection[]);
const subjectParts = computed(() => [panel.value?.object?.name ?? props.row.object.name, panel.value?.other?.name ?? props.row.other?.name ?? ""]);
const SAME: Record<string, string> = { same: "是同一个", different: "不是同一个", subsidiary: "是子公司", member_of: "是子公司" };
const CHOICE_TEXT: Record<string, string> = { is_drug: "是药名", insufficient: "依据不够，没法判", unsure: "拿不准", not_drug: "这不是药名", none_of_these: "候选里都不是" };
const nameReasonLabel = (c?: string | null) => (c ? (reasons.value?.not_drug_reasons?.find((r) => r.code === c)?.label ?? c) : "没选小类");
function reviewVerdict(r: GroupSubmission): string {
  if (r.kind === "not_drug_name" && r.choice === "not_drug") return `不是药名（${nameReasonLabel(r.reason_code)}）`;
  if (r.choice) return CHOICE_TEXT[r.choice as string] ?? (r.choice as string);
  if (r.kind === "country") return r.country === "CN" ? "是中国企业" : `不是中国企业（${r.country ?? ""}）`;
  if (r.kind === "drug_link") return `认成 ${r.candidate?.name ?? ""}`;
  return SAME[r.verdict] ?? r.verdict;
}
const rejecting = ref(false);
const rejectReason = ref("");
function doReject() {
  if (!rejectReason.value.trim()) return;
  emit("reject", rejectReason.value.trim());
  rejecting.value = false;
  rejectReason.value = "";
}

const panel = ref<PanelResp | null>(null);
const loading = ref(false);
const loadError = ref("");
const reasons = ref<Reasons | null>(null);

const pick = ref<Pick>("");
const country = ref("");
const reason = ref("");
const dpick = ref<DrugPick>(""); // 同药、认药：选了什么（认药选候选是 cand:<anchor>）
const suggested = ref("");
const note = ref("");
const missing = ref("");
const disagree = ref("");
const compare = ref<PanelCompare | null>(null);
const compareErr = ref("");
const opened = ref<string[]>([]);
const openedAt = ref(Date.now());
const busy = ref(false);
const error = ref("");

const basis = computed<ReasonOpt[]>(() => basisFor(pick.value, reasons.value?.country_basis ?? DEFAULT_BASIS));
const labelOf = (code: string) => basis.value.find((b) => b.code === code)?.label ?? code;
const agree = computed(() => (compare.value ? compare.value.agree : null));

function reset() {
  pick.value = "";
  dpick.value = "";
  suggested.value = "";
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
    panel.value = await getPanel(props.row.kind, id, props.row.other?.id);
    if (!reasons.value) reasons.value = await getReasons().catch(() => null);
  } catch (e) {
    if (props.row.object.id === id) loadError.value = e instanceof Error ? e.message : "依据加载失败";
  } finally {
    loading.value = false;
  }
}
watch(() => `${props.row.kind}|${props.row.object.id}|${props.row.other?.id ?? ""}`, load, { immediate: true });

// 选完才问程序的初判（国别：选“是”立刻问；选“不是”要填好两位代码再问）
let seq = 0;
async function fetchCompare() {
  compare.value = null;
  compareErr.value = "";
  const v = chosenValue(pick.value, country.value);
  if (!v) return;
  const my = ++seq;
  try {
    const r = await getInitial("country", props.row.object.id, v);
    if (my === seq) compare.value = r;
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

// ---- 同药、认药（学生）：看面板，选一个判断；“是同一个”和认到某个候选要选理由（后端 same_reasons）
const candList = computed(() => drugSections.value.find((s) => s.key === "candidates")?.candidates ?? []);
const isCand = computed(() => dpick.value.startsWith("cand:"));
const curCand = computed(() => (isCand.value ? candList.value.find((c) => c.anchor === dpick.value.slice(5)) : undefined));
const squash = (n?: string | null) => (n ?? "").toLowerCase().replace(/[\s\-\u2010-\u2015\u2212_]/g, "");
const sameWhenSquashed = computed(() => !!subjectParts.value[1] && squash(subjectParts.value[0]) === squash(subjectParts.value[1]));
const needReason = computed(() => dpick.value === "same" || isCand.value || (isName.value && dpick.value === "not_drug"));
const reasonList = computed(() => (isName.value ? (reasons.value?.not_drug_reasons ?? []) : (reasons.value?.same_reasons ?? [])));
const reasonOff = (code: string) => (isName.value ? false : isCand.value ? curCand.value?.reasons_allowed?.[code] === false : code === "case_space_hyphen" && !sameWhenSquashed.value);
function dchoose(v: DrugPick) {
  dpick.value = v;
  reason.value = "";
  error.value = "";
}
const drugForm = computed(() => ({
  kind: props.row.kind as "same_drug" | "drug_link" | "not_drug_name",
  pick: dpick.value,
  reason: reason.value,
  note: note.value,
  missing: missing.value,
  suggested: suggested.value,
  otherMin: reasons.value?.other_note_min ?? NOTE_MIN,
  reasonOff: reason.value ? reasonOff(reason.value) : false,
  squashedMismatch: dpick.value === "same" && reason.value === "case_space_hyphen" && !sameWhenSquashed.value,
}));

async function submit() {
  if (isJudge.value) return submitDrug();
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

async function submitDrug() {
  const msg = validateDrug(drugForm.value);
  if (msg) {
    error.value = msg;
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const seconds = Math.max(0, Math.round((Date.now() - openedAt.value) / 1000));
    const labelOfReason = (c: string) => reasonList.value.find((r) => r.code === c)?.label ?? c;
    await submitJudgment(buildDrugBody(drugForm.value, { kind: props.row.kind as "same_drug" | "drug_link" | "not_drug_name", a: props.row.object.id, b: props.row.other?.id, seconds, opened: opened.value, labelOfReason }));
    emit("submitted");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "没有提交成功";
  } finally {
    busy.value = false;
  }
}

// 后果：学生按当前选择现写；老师屏按学生的选择写
const consequence = computed(() => {
  if (!panel.value) return "";
  const n = panel.value.trials_n;
  if (teacher.value && props.review) {
    const r = props.review;
    if (r.kind === "country" && !r.choice) return consequenceText("country", r.country === "CN" ? "cn" : "other", r.country ?? "", n, undefined, countryLabel);
    if (r.kind === "country") return consequenceText("country", r.choice === "insufficient" ? "insufficient" : "unsure", "", n);
    return panel.value.consequence ?? "通过后按这条判断更新对象。";
  }
  const p = isJudge.value ? dpick.value : pick.value;
  return consequenceText(props.row.kind, p, country.value, n, panel.value.consequence, countryLabel);
});

const programText = computed(() => {
  const c = compare.value;
  if (!c) return "";
  if (!c.program_pick) return "程序对这一家没有初判。";
  return `程序的初判：${c.program_pick}${c.source ? `（${c.source}）` : ""}。`;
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
          {{ panel.subject?.name ?? subjectParts.filter(Boolean).join(" ／ ") }}<small v-if="panel.subject?.sub">{{ panel.subject.sub }}</small>
        </div>
      </div>
      <div v-if="panel.rule" class="rule"><b>怎么算：</b>{{ panel.rule }}</div>

      <template v-if="isRaw">
        <p v-if="isDrug && panel.ok === false" class="err">没有足够依据：这个写法没有出处，或候选里没有带资料卡的。</p>
        <template v-for="s in drugSections" :key="s.key">
          <PanelCompareTable v-if="s.key === 'compare'" :compare="s" :warning="drugSections.find((x) => x.key === 'sponsor_warning')" :a-name="subjectParts[0]" :b-name="subjectParts[1] ?? ''" />
          <PanelDrug v-else-if="['origin', 'trials', 'spelling', 'candidates', 'filings'].includes(s.key) || ((s.key === 'r7' || s.key === 'program_note') && seeNotes)" :section="s" :picked-anchor="teacher ? review?.candidate?.anchor : isCand ? dpick.slice(5) : undefined" :picked-label="teacher ? '学生选的' : '你选的'" :selectable="!teacher" @choose="(a) => dchoose(('cand:' + a) as DrugPick)" />
        </template>
      </template>
      <PanelSection v-for="s in (isRaw ? [] : panel.sections.filter((x) => seeNotes || (x.key !== 'r7' && x.key !== 'program_note')))" :key="s.key" :section="s" @open="onOpen" @goto="(id) => emit('goto', id)" />

      <details v-if="panel.trials?.length" class="trials">
        <summary>它的试验（{{ panel.trials_n ?? panel.trials.length }} 个）</summary>
        <div v-for="t in panel.trials" :key="t.nct" class="tr">
          <code>{{ t.nct }}</code>
          <span v-if="t.phase">　{{ t.phase }}</span>
          <span v-if="t.conditions" class="m">　治 {{ t.conditions }}</span>
        </div>
      </details>

      <section v-if="teacher && review" class="theirs">
        <h3>学生的判断</h3>
        <div class="ans">
          <b>{{ reviewVerdict(review) }}</b>
          <span v-if="review.seconds != null" class="m">　用时 {{ review.seconds }} 秒</span>
        </div>
        <div v-if="review.program_pick !== undefined" class="after" :class="{ bad: review.differs }">
          <template v-if="review.program_pick == null">程序没有初判。</template>
          <template v-else>程序的初判：{{ review.program_pick_label ?? review.program_pick }}。<b>{{ review.differs ? "和学生不一致。" : "和学生一致。" }}</b></template>
        </div>
        <p v-if="review.disagree_note" class="dn">学生的说明：{{ review.disagree_note }}</p>
        <p v-if="review.note" class="nt">备注：{{ review.note }}</p>
        <p class="m">点开过出处 {{ review.source_opened?.length ?? 0 }} 个<template v-if="!review.source_opened?.length">（没点开看过原件）</template></p>
        <a v-for="u in review.source_opened ?? []" :key="u" class="src-link" :href="u" target="_blank" rel="noopener noreferrer">{{ u }}</a>
      </section>

      <section v-if="!teacher && row.kind === 'country'">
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

      <section v-if="!teacher && isJudge" class="mine">
        <h3>你的判断</h3>
        <div v-if="isName" class="opts">
          <button type="button" class="opt" :class="{ on: dpick === 'is_drug' }" @click="dchoose('is_drug')">是药名</button>
          <button type="button" class="opt" :class="{ on: dpick === 'not_drug' }" @click="dchoose('not_drug')">不是药名<small>选小类</small></button>
          <button type="button" class="opt" :class="{ on: dpick === 'unsure' }" @click="dchoose('unsure')">拿不准</button>
        </div>
        <div v-else-if="row.kind === 'same_drug'" class="opts">
          <button type="button" class="opt" :class="{ on: dpick === 'same' }" @click="dchoose('same')">是同一个</button>
          <button type="button" class="opt" :class="{ on: dpick === 'different' }" @click="dchoose('different')">不是</button>
          <button type="button" class="opt" :class="{ on: dpick === 'unsure' }" @click="dchoose('unsure')">拿不准</button>
        </div>
        <template v-if="row.kind === 'drug_link'">
          <p v-if="isCand" class="m2">已选候选：{{ curCand?.name }}（在上面的候选里点“认成这个药”可换）</p>
          <p v-else class="m2">在上面的候选里选一个，或选下面三项之一。</p>
          <div class="opts">
            <button type="button" class="opt" :class="{ on: dpick === 'none_of_these' }" @click="dchoose('none_of_these')">都不是</button>
            <button type="button" class="opt" :class="{ on: dpick === 'not_drug' }" @click="dchoose('not_drug')">这不是药名</button>
            <button type="button" class="opt" :class="{ on: dpick === 'unsure' }" @click="dchoose('unsure')">拿不准</button>
          </div>
        </template>
        <button v-if="row.kind === 'same_drug' || isName" type="button" class="exit" :class="{ on: dpick === 'insufficient' }" @click="dchoose('insufficient')">依据不够，没法判（写缺什么）</button>
      </section>
      <section v-if="!teacher && isJudge && dpick === 'none_of_these'">
        <h3>你认为是哪个药（可不填）</h3>
        <input v-model="suggested" class="sg" maxlength="120" placeholder="写一个药名给老师看" />
      </section>
      <section v-if="!teacher && isJudge && dpick === 'insufficient'">
        <h3>缺什么（必填）</h3>
        <textarea v-model="missing" placeholder="例如：另一边没有试验，看不出申办方" />
      </section>
      <section v-if="!teacher && isJudge && needReason">
        <h3>{{ isName ? "为什么不是药名（选小类，必选）" : isCand ? "为什么认到这个药（必选）" : "为什么是同一个（必选）" }}</h3>
        <div class="chips">
          <button v-for="r in reasonList" :key="r.code" type="button" class="chip" :class="{ on: reason === r.code, off: reasonOff(r.code) }" :disabled="reasonOff(r.code)" @click="reason = r.code">{{ r.label }}</button>
        </div>
        <p v-if="isCand" class="m2">灰的理由对这个写法和这个候选不成立。</p>
      </section>
      <section v-if="!teacher && isJudge && dpick && dpick !== 'insufficient'">
        <h3>备注（{{ reason === "other" ? "必填" : "选填" }}）</h3>
        <textarea v-model="note" placeholder="可以补一句：你看了哪一段" />
      </section>

      <section v-if="!teacher && pick === 'insufficient'">
        <h3>缺什么（必填）</h3>
        <textarea v-model="missing" placeholder="例如：没有年报，查不到注册地" />
      </section>
      <template v-else-if="!teacher && pick">
        <section v-if="basis.length">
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
          <h3>备注（{{ reason === "other" ? "必填" : "选填" }}）</h3>
          <textarea v-model="note" placeholder="可以补一句：你看了原件的哪一段" />
        </section>
      </template>

      <div v-if="error" class="err">{{ error }}</div>

      <div v-if="teacher" class="foot">
        <template v-if="rejecting">
          <input v-model="rejectReason" class="rj" maxlength="300" placeholder="驳回理由（必填，学生会看到）" @keyup.enter="doReject" />
          <button type="button" class="b ghost" @click="rejecting = false">取消</button>
          <button type="button" class="b pri" :disabled="busy || !rejectReason.trim()" @click="doReject">确定驳回</button>
        </template>
        <template v-else>
          <p class="cons">{{ own ? "自己提交的要另一位老师通过" : stale ? "对象已被别人改过，通过会失败，请驳回让学生重提。" : consequence }}</p>
          <div class="btns">
            <button type="button" class="b ghost" :disabled="busy" @click="rejecting = true">驳回</button>
            <button type="button" class="b pri" :disabled="busy || stale || own" @click="emit('approve')">通过</button>
          </div>
        </template>
      </div>
      <div v-else class="foot">
        <p class="cons">{{ consequence }}</p>
        <div class="btns">
          <button type="button" class="b ghost" @click="emit('skip')">跳过</button>
          <button type="button" class="b pri" :disabled="busy" @click="submit">{{ staff ? "提交，等另一位老师通过" : "提交给老师" }}</button>
        </div>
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
  flex-direction: column;
  gap: 8px;
  padding: 12px 0 14px;
  border-top: 1px solid var(--rv-line);
  position: sticky;
  bottom: 0;
  background: #fff;
}
.foot .cons {
  margin: 0;
  color: var(--rv-ink2);
  font-size: 13px;
}
.foot .btns {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
}
.foot:has(.rj) {
  flex-direction: row;
  align-items: center;
  gap: 12px;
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
.theirs .ans {
  font-size: 17px;
}
.theirs .m,
.theirs p.m {
  color: var(--rv-mute);
  font-size: 13px;
  margin: 6px 0 0;
}
.theirs .dn,
.theirs .nt {
  font-size: 14px;
  margin: 8px 0 0;
}
.theirs .dn {
  color: var(--rv-red);
}
.src-link {
  display: block;
  font-size: 12.5px;
  word-break: break-all;
  color: var(--rv-brand2);
  text-decoration: none;
}
.m2 {
  font-size: 13px;
  color: var(--rv-mute);
  margin: 6px 0 8px;
}
.sg {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  padding: 8px 12px;
  font: inherit;
  font-size: 14px;
}
.chip.off {
  opacity: 0.45;
  cursor: not-allowed;
  text-decoration: line-through;
}
.rj {
  flex: 1;
  border: 1px solid var(--rv-line);
  border-radius: 8px;
  padding: 6px 10px;
  font: inherit;
  font-size: 14px;
}
</style>
