<script setup lang="ts">
// 学生的等人核（审核页改版）：顶部进度和四个分类，左边卡片，右边固定的判断栏。
// 国别用新判断栏（JudgePanel）；同药、认药的新栏在第二步，先沿用判断框。
import { computed, nextTick, onMounted, ref } from "vue";
import { getMine, getPending, getProgress, type MineRow, type PendingRow, type Progress } from "../api";
import JudgeCard from "./JudgeCard.vue";
import JudgeDialog from "./JudgeDialog.vue";
import JudgePanel from "./JudgePanel.vue";

type Tab = "todo" | "waiting" | "approved" | "rejected";
const tab = ref<Tab>("todo");
const pending = ref<PendingRow[]>([]);
const mine = ref<MineRow[]>([]);
const assigned = ref(0);
const done = ref(0);
const prog = ref<Progress | null>(null);
const loading = ref(true);
const error = ref("");
const notice = ref("");
const PANEL_KINDS: string[] = ["country", "same_drug", "drug_link", "not_drug_name"]; // 用新判断栏的类别；其余（同公司等）暂走判断框
const sel = ref<string>("");
const dlgRow = ref<PendingRow | null>(null);
const listEl = ref<HTMLElement | null>(null);
const panelEl = ref<HTMLElement | null>(null);
const narrow = () => window.matchMedia("(max-width: 1000px)").matches;
// 手机上列表和判断栏上下排：点一张卡就跳到判断栏，判断栏顶上有“回到列表”
const detail = ref(false); // 手机上：点“判断”后只显示判断栏，“回到列表”再回来
async function open(id: string) {
  sel.value = id;
  if (!narrow()) return;
  detail.value = true;
  await nextTick();
  window.scrollTo({ top: 0 });
}
function toList() {
  detail.value = false;
  sel.value = tab.value === "todo" ? sel.value : "";
  window.scrollTo({ top: 0 });
}

const KIND: Record<string, string> = { country: "公司国别", same_drug: "同一个药", drug_link: "认药", not_drug_name: "是不是药名", same_company: "同一家公司" };
const VERDICT: Record<string, string> = { same: "是同一个", different: "不是", subsidiary: "是子公司" };
const CHOICE: Record<string, string> = { unsure: "拿不准", not_drug: "这不是药名", none_of_these: "都不是", insufficient: "依据不够" };

const key = (r: { kind: string; object: { id: string }; other?: { id: string } | null }) => `${r.kind}|${r.object.id}|${r.other?.id ?? ""}`;
const waitingKeys = computed(() => new Set(mine.value.filter((m) => m.status === "pending_teacher").map(key)));
const todo = computed(() => pending.value.filter((r) => !waitingKeys.value.has(key(r))));
const mineBy = (st: string) => mine.value.filter((m) => m.status === st);
const count = computed<Record<Tab, number>>(() => ({
  todo: prog.value?.todo ?? todo.value.length,
  waiting: prog.value?.waiting ?? mineBy("pending_teacher").length,
  approved: prog.value?.approved ?? mineBy("approved").length,
  rejected: prog.value?.rejected ?? mineBy("rejected").length,
}));
const TABS: { v: Tab; t: string }[] = [
  { v: "todo", t: "待判断" },
  { v: "waiting", t: "等老师" },
  { v: "approved", t: "已通过" },
  { v: "rejected", t: "被驳回" },
];
const selRow = computed(() => todo.value.find((r) => key(r) === sel.value) ?? null);
const selMine = computed(() => mine.value.find((m) => String(m.id) === sel.value) ?? null);
const pct = computed(() => (assigned.value ? Math.round((done.value / assigned.value) * 100) : 0));

const impact = (r: PendingRow) => `${r.impact?.trials ?? 0} 个试验`;
const verdictText = (m: MineRow) =>
  m.choice
    ? CHOICE[m.choice]
    : m.kind === "drug_link"
      ? `认成 ${m.candidate?.name ?? ""}`
      : m.kind === "country"
        ? m.country === "CN"
          ? "是中国企业"
          : `不是（${m.country ?? ""}）`
        : (VERDICT[m.verdict] ?? m.verdict);
const stamp = (t?: string | null) => (t ? t.slice(5, 16).replace("T", " ") : "—");

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const [p, m] = await Promise.all([getPending("", 0), getMine()]);
    pending.value = p.rows;
    assigned.value = p.assigned ?? 0;
    done.value = p.done ?? 0;
    mine.value = m.rows;
    prog.value = await getProgress().catch(() => null);
    if (tab.value === "todo" && !selRow.value) sel.value = todo.value[0] ? key(todo.value[0]) : "";
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
}
function go(t: Tab) {
  tab.value = t;
  detail.value = false;
  sel.value = t === "todo" ? (todo.value[0] ? key(todo.value[0]) : "") : "";
}
// 名字相近的对象：清单里有就跳过去并排看，没有就说一声（不自动并）
function gotoObj(id: string) {
  const r = todo.value.find((x) => x.object.id === id);
  if (r) open(key(r));
  else notice.value = "它不在你待判断的清单里（没分给你，或已经判过）。";
}
function skip() {
  const i = todo.value.findIndex((r) => key(r) === sel.value);
  const nx = todo.value[i + 1] ?? todo.value[0];
  sel.value = nx ? key(nx) : "";
}
async function submitted() {
  notice.value = "已交给老师，通过之前对象不会变。";
  sel.value = "";
  detail.value = false;
  window.scrollTo({ top: 0 });
  dlgRow.value = null;
  await load();
}
onMounted(load);
</script>

<template>
  <div class="wrap" :class="{ detail }" v-loading="loading">
    <div ref="listEl" class="left">
      <h1>等人核</h1>
      <div class="sub">程序拿不准的地方，请你看过出处再下判断。你的判断交给老师，老师通过后才生效。</div>
      <div class="prog">
        <div>
          <div class="num">{{ loading && !assigned && !pending.length ? "正在取题…" : `${done} / ${assigned}` }}</div>
          <small>这一批已判</small>
        </div>
        <div class="bar"><i :style="{ width: pct + '%' }" /></div>
      </div>
      <div class="tabs">
        <button v-for="t in TABS" :key="t.v" type="button" class="tab" :class="{ on: tab === t.v }" @click="go(t.v)">{{ t.t }} {{ count[t.v] }}</button>
      </div>
      <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
      <el-alert v-if="notice" :title="notice" type="success" show-icon @close="notice = ''" style="margin-bottom: 10px" />

      <template v-if="tab === 'todo'">
        <JudgeCard
          v-for="r in todo"
          :key="key(r)"
          :kind-label="KIND[r.kind] ?? r.kind"
          :name="r.object.name"
          :other="r.other?.name"
          :impact="impact(r)"
          :why="r.reason"
          :selected="key(r) === sel"
          :action="key(r) === sel ? '正在判断' : '判断'"
          @pick="open(key(r))"
        />
        <p v-if="!todo.length && !loading" class="muted">这一批都判完了。</p>
      </template>
      <template v-else>
        <JudgeCard
          v-for="m in mineBy(tab === 'waiting' ? 'pending_teacher' : tab)"
          :key="m.id"
          :kind-label="KIND[m.kind] ?? m.kind"
          :name="m.object.name"
          :other="m.other?.name"
          :impact="stamp(m.submitted_at)"
          :why="`你判了：${verdictText(m)}${m.seconds != null ? ` · 用时 ${m.seconds} 秒` : ''}`"
          :selected="String(m.id) === sel"
          :done="true"
          :badge="m.status === 'approved' ? { text: '已通过', tone: 'ok' } : m.status === 'rejected' ? { text: '被驳回', tone: 'bad' } : { text: '等老师', tone: 'wait' }"
          action="看我判的"
          @pick="open(String(m.id))"
        />
        <p v-if="!mineBy(tab === 'waiting' ? 'pending_teacher' : tab).length" class="muted">这里还没有。</p>
      </template>
    </div>

    <div ref="panelEl" class="right">
      <button v-if="selRow || selMine" type="button" class="back" @click="toList">← 回到列表</button>
      <JudgePanel v-if="tab === 'todo' && selRow && PANEL_KINDS.includes(selRow.kind)" :row="selRow" @submitted="submitted" @skip="skip" @goto="gotoObj" />
      <aside v-else-if="tab === 'todo' && selRow" class="stub">
        <div class="obj">{{ selRow.object.name }}<template v-if="selRow.other"> ／ {{ selRow.other.name }}</template></div>
        <p class="muted">{{ selRow.reason }}</p>
        <el-button type="primary" @click="dlgRow = selRow">提交判断</el-button>
      </aside>
      <aside v-else-if="selMine" class="stub">
        <div class="obj">{{ selMine.object.name }}<template v-if="selMine.other"> ／ {{ selMine.other.name }}</template></div>
        <p>你判了：<b>{{ verdictText(selMine) }}</b></p>
        <p v-if="selMine.note" class="muted">备注：{{ selMine.note }}</p>
        <p v-if="selMine.status === 'rejected'">老师驳回理由：{{ selMine.reject_reason }}</p>
        <p v-else-if="selMine.status === 'approved'" class="muted">{{ stamp(selMine.decided_at) }} 通过</p>
        <p v-else class="muted">等老师看。</p>
      </aside>
      <aside v-else class="stub muted">{{ tab === "todo" ? "左边选一条开始判断。" : "点左边一条，看你当时怎么判的。" }}</aside>
    </div>
    <JudgeDialog :row="dlgRow" action="" :as-student="true" @submitted="submitted" @close="dlgRow = null" />
  </div>
</template>

<style scoped>
.wrap {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 540px;
  gap: 24px;
  align-items: start;
}
@media (max-width: 1000px) {
  .wrap {
    grid-template-columns: 1fr;
  }
}
h1 {
  font-size: 24px;
  margin: 0 0 4px;
}
.sub {
  color: var(--rv-ink2);
  font-size: 14px;
  margin-bottom: 18px;
}
.prog {
  background: #fff;
  border: 1px solid var(--rv-line);
  border-radius: 12px;
  padding: 14px 18px;
  display: flex;
  align-items: center;
  gap: 18px;
  margin-bottom: 18px;
}
.num {
  font-size: 22px;
  font-weight: 700;
  color: var(--rv-brand2);
}
.prog small {
  color: var(--rv-mute);
  font-size: 13px;
}
.bar {
  flex: 1;
  height: 8px;
  border-radius: 99px;
  background: #e6edea;
  overflow: hidden;
}
.bar i {
  display: block;
  height: 100%;
  background: var(--rv-brand2);
  border-radius: 99px;
}
.tabs {
  display: flex;
  gap: 8px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}
.tab {
  padding: 6px 14px;
  border-radius: 99px;
  font-size: 13.5px;
  border: 1px solid var(--rv-line);
  background: #fff;
  color: var(--rv-ink2);
  cursor: pointer;
}
.tab.on {
  background: var(--rv-brand);
  border-color: var(--rv-brand);
  color: #fff;
}
.back {
  display: none;
  margin: 0 0 8px;
  border: 1px solid var(--rv-line);
  background: #fff;
  color: var(--rv-ink2);
  border-radius: 8px;
  padding: 6px 14px;
  font-size: 14px;
  cursor: pointer;
}
@media (max-width: 1000px) {
  .back {
    display: block;
  }
  .wrap.detail .left,
  .wrap:not(.detail) .right {
    display: none;
  }
}
.stub {
  background: #fff;
  border: 1px solid var(--rv-line);
  border-radius: 12px;
  padding: 20px 24px;
  position: sticky;
  top: 12px;
}
.stub .obj {
  font-size: 20px;
  font-weight: 700;
  margin-bottom: 8px;
}
</style>
