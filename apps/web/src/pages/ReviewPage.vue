<script setup lang="ts">
// 审核台（老师看本组，管理员看全部）：左边每人一张卡 + 待过清单（学生和程序初判不一致的排前、标红），
// 右边同一套判断栏（依据 + 学生的判断）和通过/驳回；驳回理由必填，不批量；标注分歧由老师定。
// 每人的三个数用 people 接口现成的，不在这里算。
import { computed, onMounted, ref, watch } from "vue";
import { auth, getPending, type PendingRow } from "../api";
import EvidenceBlock from "../components/EvidenceBlock.vue";
import JudgePanel from "../components/JudgePanel.vue";
import {
  getLabelEvidence,
  type EvidenceSide,
  approveSubmission,
  decideLabel,
  getDisputes,
  getGroupLabels,
  getGroupSubmissions,
  getPeople,
  rejectSubmission,
  type GroupSubmission,
  type LabelAnswer,
  type LabelRow,
  type PersonRow,
} from "../api";

const tab = ref<"queue" | "disputes" | "codes">("queue");
const person = ref<PersonRow | null>(null); // 看某人的逐条
const people = ref<PersonRow[]>([]);
const queue = ref<GroupSubmission[]>([]);
const disputes = ref<LabelRow[]>([]);
const theirSubs = ref<GroupSubmission[]>([]);
const theirLabels = ref<LabelRow[]>([]);
const loading = ref(true);
const busy = ref(false);
const error = ref("");
const notice = ref("");

// 待过清单：不一致的排前（同组内先交的在前），可按人筛；cur 是右边正在看的那条
const filterId = ref("");
const picked = ref<number | null>(null);
const differs = (m: GroupSubmission) => !!m.differs;
const sorted = computed(() => [...queue.value].sort((a, b) => Number(differs(b)) - Number(differs(a)) || a.submitted_at.localeCompare(b.submitted_at)));
const shown = computed(() => (filterId.value ? sorted.value.filter((m) => m.submitter === filterId.value) : sorted.value));
const cur = computed(() => shown.value.find((m) => m.id === picked.value) ?? shown.value[0] ?? null);
const waitOf = (id: string) => queue.value.filter((m) => m.submitter === id).length;
const redOf = (id: string) => queue.value.filter((m) => m.submitter === id && differs(m)).length;
const redTotal = computed(() => queue.value.filter(differs).length);
// 研发代号栏：只给老师的认药行（后端按老师账号只给 teacher_only 的），用认药模式提交，提交体和学生一样
const codes = ref<PendingRow[]>([]);
const codeKey = ref("");
const keyOf = (r: PendingRow) => `${r.kind}|${r.object.id}|${r.other?.id ?? ""}`;
const codeCur = computed(() => codes.value.find((r) => keyOf(r) === codeKey.value) ?? codes.value[0] ?? null);
async function loadCodes() {
  try {
    codes.value = (await getPending("drug_link", 0)).rows;
  } catch (e) {
    fail(e);
  }
}
async function codeSubmitted() {
  notice.value = "已提交，要另一位老师或管理员通过。";
  codeKey.value = "";
  await Promise.all([loadCodes(), loadAll()]);
}
function codeSkip() {
  const i = codes.value.findIndex((r) => keyOf(r) === keyOf(codeCur.value!));
  const nx = codes.value[i + 1] ?? codes.value[0];
  codeKey.value = nx ? keyOf(nx) : "";
}
const isOwn = (m: GroupSubmission | null) => !!m && !!auth.name && m.submitter_name === auth.name; // 自己提交的不能自己通过
const detail = ref(false);
const windowTop = () => window.scrollTo({ top: 0 });
const rightEl = ref<HTMLElement | null>(null);
const listEl = ref<HTMLElement | null>(null);
function pickItem(id: number) {
  picked.value = id;
  if (window.matchMedia("(max-width: 1000px)").matches) {
    detail.value = true; // 手机上点一条后只显示判断栏
    window.scrollTo({ top: 0 });
  }
}
// 名字相近的对象：待过清单里有就跳过去，没有就说一声
function gotoObj(id: string) {
  const m = shown.value.find((x) => x.object.id === id);
  if (m) pickItem(m.id);
  else notice.value = "它现在不在待过清单里。";
}
function pickCode(key: string) {
  codeKey.value = key;
  if (window.matchMedia("(max-width: 1000px)").matches) {
    detail.value = true; // 手机上点一条研发代号也只显示判断栏
    window.scrollTo({ top: 0 });
  }
}
function pickPerson(p: PersonRow) {
  filterId.value = filterId.value === p.id ? "" : p.id;
  picked.value = null;
}

const disputeEvidence = ref<Record<number, EvidenceSide[]>>({});
// 分母是 0（没有已知答案题、没有和别人重合的题）时不显示 0%，写“—”，免得看着像全错
const pct = (v: number | null, n?: number) => (v == null || n === 0 ? "—" : `${v}%`);
const FAST = 5; // 用时少于 5 秒的标红
const fast = (s?: number | null) => s != null && s < FAST;
watch(disputes, (rows) => {
  for (const r of rows)
    if (!disputeEvidence.value[r.item_id])
      getLabelEvidence(r.item_id)
        .then((got) => (disputeEvidence.value = { ...disputeEvidence.value, [r.item_id]: got.evidence }))
        .catch(() => undefined);
});

const STATUS: Record<string, string> = { pending_teacher: "等老师", approved: "已通过", rejected: "被驳回" };
const VERDICT: Record<string, string> = { same: "是同一个", different: "不是", subsidiary: "是子公司" };
const ANSWER: Record<string, string> = { same: "是同一个", different: "不是同一个", unsure: "拿不准", not_drug: "这不是药名" };
const CHOICE: Record<string, string> = { is_drug: "是药名", unsure: "拿不准", not_drug: "这不是药名", none_of_these: "都不是", insufficient: "依据不够" };
const KIND: Record<string, string> = { country: "公司国别", same_drug: "两个药是不是同一个", same_company: "两家公司是不是同一家", drug_link: "这个写法是哪个药", not_drug_name: "是不是药名" };
const verdictText = (m: GroupSubmission) => (m.kind === "not_drug_name" && m.choice === "not_drug" ? "不是药名" : m.choice ? CHOICE[m.choice] ?? m.choice : m.kind === "drug_link" ? `认成 ${m.candidate?.name ?? ""}` : m.kind === "country" ? (m.country === "CN" ? "是中国企业" : `不是中国企业（${m.country ?? ""}）`) : (VERDICT[m.verdict] ?? m.verdict));
const fail = (e: unknown) => (error.value = e instanceof Error ? e.message : "出错了");

async function loadAll() {
  loading.value = true;
  error.value = "";
  try {
    const [q, d, p] = await Promise.all([getGroupSubmissions({ status: "pending_teacher" }), getDisputes(), getPeople()]);
    queue.value = q.rows;
    disputes.value = d.rows;
    people.value = p.people;
  } catch (e) {
    fail(e);
  } finally {
    loading.value = false;
  }
}

const sameDone = ref(false); // 认药：同一条已由另一份通过，这份只能关闭
async function act(fn: () => Promise<unknown>, ok: string | ((out: any) => string)) {
  busy.value = true;
  error.value = "";
  sameDone.value = false;
  const was = cur.value;
  try {
    const out = await fn();
    notice.value = typeof ok === "function" ? ok(out) : ok;
    picked.value = null;
    detail.value = false;
    await loadAll();
    if (person.value) await openPerson(person.value);
  } catch (e) {
    fail(e);
    sameDone.value = was?.kind === "drug_link" && error.value.includes("已经有人判过");
  } finally {
    busy.value = false;
  }
}

const approve = () =>
  cur.value &&
  act(
    () => approveSubmission(cur.value!.id),
    (out) => "已通过，对象已按这条判断更新。" + (out?.followed ? `同写法另外 ${out.followed} 个药对象跟着连上了。` : ""),
  );
async function closeThis() {
  const id = cur.value!.id;
  await act(() => rejectSubmission(id, "同一条已由另一份通过"), "已关闭这份（同一条已由另一份通过）。");
}
async function reject(why: string) {
  const id = cur.value!.id;
  await act(() => rejectSubmission(id, why), "已驳回，学生能看到你的理由。");
}
const mine = (row: LabelRow) => row.answers.find((a) => a.labeler === person.value?.id);
const decide = (r: LabelRow, a: LabelAnswer) => act(() => decideLabel(r.item_id, a), "已定。");

async function openPerson(p: PersonRow) {
  person.value = p;
  try {
    const [s, l] = await Promise.all([getGroupSubmissions({ by: p.id }), getGroupLabels({ labeler: p.id })]);
    theirSubs.value = s.rows;
    theirLabels.value = l.rows;
  } catch (e) {
    fail(e);
  }
}
onMounted(() => {
  loadAll();
  loadCodes();
});
</script>

<template>
  <div v-loading="loading">
    <h2>审核台</h2>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" style="margin-bottom: 8px" />
    <el-alert v-if="notice" :title="notice" type="success" show-icon style="margin-bottom: 8px" @close="notice = ''" />

    <template v-if="person">
      <p>
        <strong>{{ person.name }}</strong> 的逐条　<a href="#" @click.prevent="person = null">回审核台</a>
      </p>
      <h3>提交的判断</h3>
      <el-table :data="theirSubs" size="small" empty-text="没有提交">
        <el-table-column label="哪天" width="100"><template #default="{ row }">{{ row.submitted_at.slice(0, 10) }}</template></el-table-column>
        <el-table-column label="选了什么">
          <template #default="{ row }">
            {{ verdictText(row) }}：{{ row.object.name }}<template v-if="row.other"> ／ {{ row.other.name }}</template>
            <div class="muted">{{ row.note }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="200">
          <template #default="{ row }">
            {{ STATUS[row.status] }}<span v-if="row.status === 'rejected'">：{{ row.reject_reason }}</span>
          </template>
        </el-table-column>
      </el-table>
      <h3>标注</h3>
      <el-table :data="theirLabels" size="small" empty-text="没有标注">
        <el-table-column label="两个写法">
          <template #default="{ row }">{{ row.a.name }} ／ {{ row.b.name }}</template>
        </el-table-column>
        <el-table-column label="他选的" width="120">
          <template #default="{ row }">{{ ANSWER[mine(row)?.answer ?? ""] ?? "" }}</template>
        </el-table-column>
        <el-table-column label="两人一致" width="90">
          <template #default="{ row }">{{ row.agree == null ? "等另一人" : row.agree ? "一致" : "不一致" }}</template>
        </el-table-column>
        <el-table-column label="已知答案" width="90">
          <template #default="{ row }">{{ mine(row)?.correct == null ? "—" : mine(row)?.correct ? "对" : "错" }}</template>
        </el-table-column>
      </el-table>
    </template>

    <template v-else>
      <div class="tabs">
        <button type="button" class="tab" :class="{ on: tab === 'queue' }" @click="tab = 'queue'">
          待过 {{ queue.length }}<b v-if="redTotal" class="red">　其中 {{ redTotal }} 条和初判不一致</b>
        </button>
        <button type="button" class="tab" :class="{ on: tab === 'disputes' }" @click="tab = 'disputes'">标注分歧 {{ disputes.length }}</button>
        <button type="button" class="tab" :class="{ on: tab === 'codes' }" @click="tab = 'codes'">研发代号 {{ codes.length }}</button>
      </div>

      <div v-if="tab === 'queue'" class="wrap" :class="{ detail }">
        <div ref="listEl" class="left">
          <div class="cards">
            <div v-for="p in people" :key="p.id" class="pcard" :class="{ on: filterId === p.id }" @click="pickPerson(p)">
              <div class="top">
                <strong>{{ p.name }}</strong>
                <span v-if="waitOf(p.id)" class="wait">待过 {{ waitOf(p.id) }}</span>
                <span v-if="redOf(p.id)" class="redtag">{{ redOf(p.id) }} 条不一致</span>
              </div>
              <div class="nums">
                <span><b :class="{ fast: fast(p.median_seconds) }">{{ p.median_seconds == null ? "—" : p.median_seconds + " 秒" }}</b>每条中位</span>
                <span><b>{{ pct(p.known_correct_pct, p.known_n) }}</b>已知答案对</span>
                <span><b>{{ pct(p.agree_pct, p.agree_n) }}</b>和另一人一致</span>
              </div>
              <div class="muted">
                提交 {{ p.submitted }}　通过 {{ p.approved }}　驳回 {{ p.rejected }}　标注 {{ p.labeled }}　<a href="#" @click.stop.prevent="openPerson(p)">逐条</a>
              </div>
            </div>
            <div v-if="!people.length && !loading" class="muted">还没有人</div>
          </div>

          <el-empty v-if="!shown.length && !loading" description="没有待过的了" />
          <div v-for="m in shown" :key="m.id" class="item" :class="{ sel: cur?.id === m.id, bad: differs(m) }" @click="pickItem(m.id)">
            <div>
              <span v-if="differs(m)" class="flag">和初判不一致</span>
              <span class="kind">{{ KIND[m.kind] }}</span>
              <span class="name">{{ m.object.name }}<template v-if="m.other"> ／ {{ m.other.name }}</template></span>
            </div>
            <div class="why">
              {{ m.submitter_name ?? m.submitter }} 判了：{{ verdictText(m) }}
              <span v-if="m.program_pick !== undefined" class="src">程序初判 {{ m.program_pick_label ?? m.program_pick ?? "无" }}</span>
              <span class="src">点开出处 {{ m.source_opened?.length ?? 0 }}</span>
              <span v-if="m.seconds != null" class="src" :class="{ fast: fast(m.seconds) }">用时 {{ m.seconds }} 秒</span>
            </div>
          </div>
        </div>

        <div ref="rightEl" class="right">
          <button v-if="cur" type="button" class="back" @click="detail = false; windowTop()">← 回到列表</button>
          <template v-if="cur">
            <el-alert v-if="sameDone" type="warning" show-icon :closable="false" title="同一条已由另一份通过，这份不用再通过了。" style="margin-bottom: 8px" />
            <el-button v-if="sameDone" type="primary" :loading="busy" style="margin-bottom: 8px" @click="closeThis">关闭这份</el-button>
            <JudgePanel :row="cur" :review="cur" :busy="busy" :stale="cur.stale" :own="isOwn(cur)" @approve="approve" @reject="reject" @goto="gotoObj" />
          </template>
          <div v-else class="muted empty">没有可看的条目</div>
        </div>
      </div>

      <div v-else-if="tab === 'codes'" class="wrap" :class="{ detail }">
        <div class="left">
          <p class="muted">这些研发代号只给老师判，用认药的方式提交；提交后要另一位老师或管理员通过。</p>
          <el-empty v-if="!codes.length && !loading" description="没有待判的研发代号" />
          <div v-for="r in codes" :key="keyOf(r)" class="item" :class="{ sel: codeCur && keyOf(codeCur) === keyOf(r) }" @click="pickCode(keyOf(r))">
            <div>
              <span class="kind">{{ r.tier_label ?? "认药" }}</span>
              <span class="name">{{ r.object.name }}</span>
            </div>
            <div class="why">{{ r.reason }}<span class="src">{{ r.impact?.trials ?? 0 }} 个试验</span></div>
          </div>
        </div>
        <div class="right">
          <button v-if="codeCur" type="button" class="back" @click="detail = false; windowTop()">← 回到列表</button>
          <JudgePanel v-if="codeCur" :row="codeCur" :staff="true" @submitted="codeSubmitted" @skip="codeSkip" />
          <div v-else class="muted empty">没有可看的条目</div>
        </div>
      </div>

      <template v-else>
        <el-empty v-if="!disputes.length && !loading" description="没有待定的分歧" />
        <el-card v-for="r in disputes" :key="r.item_id" shadow="never" style="margin-bottom: 12px">
          <p class="pair">{{ r.a.name }} ／ {{ r.b.name }}</p>
          <EvidenceBlock :sides="disputeEvidence[r.item_id] ?? null" />
          <p v-for="a in r.answers" :key="a.labeler" class="muted">
            {{ a.labeler_name ?? a.labeler }}：{{ ANSWER[a.answer] }}<span v-if="a.seconds != null" :class="{ fast: fast(a.seconds) }">（{{ a.seconds }} 秒）</span><span v-if="a.note">（{{ a.note }}）</span>
          </p>
          <el-button type="primary" size="small" :disabled="busy" @click="decide(r, 'same')">定为：是同一个</el-button>
          <el-button size="small" :disabled="busy" @click="decide(r, 'different')">定为：不是</el-button>
          <el-button size="small" :disabled="busy" @click="decide(r, 'unsure')">定为：拿不准</el-button>
          <el-button size="small" :disabled="busy" @click="decide(r, 'not_drug')">定为：这不是药名</el-button>
        </el-card>
      </template>
    </template>
  </div>
</template>

<style scoped>
.fast {
  color: var(--rv-red);
  font-weight: 600;
}
.tabs {
  display: flex;
  gap: 8px;
  margin-bottom: 14px;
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
.tab .red {
  font-weight: 400;
  color: var(--rv-red);
}
.tab.on .red {
  color: #ffc9c0;
}
.wrap {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 560px;
  gap: 20px;
  align-items: start;
}
.back {
  display: none;
}
@media (max-width: 1000px) {
  .wrap {
    grid-template-columns: minmax(0, 1fr);
  }
  .back {
    display: inline-block;
    margin-bottom: 8px;
    border: 1px solid var(--rv-line);
    background: #fff;
    border-radius: 8px;
    padding: 5px 12px;
    color: var(--rv-ink2);
  }
  .wrap.detail .left,
  .wrap:not(.detail) .right {
    display: none;
  }
  .right :deep(.side) {
    position: static;
    max-height: none;
  }
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
  gap: 10px;
  margin-bottom: 16px;
}
.pcard {
  background: #fff;
  border: 1px solid var(--rv-line);
  border-radius: 12px;
  padding: 12px 14px;
  cursor: pointer;
}
.pcard a {
  color: var(--rv-brand2);
  text-decoration: none;
}
.pcard.on {
  border-color: var(--rv-brand2);
  box-shadow: 0 0 0 3px #1d6a5b1f;
}
.pcard .top {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.pcard .top strong {
  font-size: 16px;
  flex: 1;
}
.wait {
  font-size: 12.5px;
  border-radius: 6px;
  padding: 1px 8px;
  background: var(--rv-amberbg);
  color: var(--rv-amber);
}
.redtag {
  font-size: 12.5px;
  border-radius: 6px;
  padding: 1px 8px;
  background: var(--rv-redbg);
  color: var(--rv-red);
}
.nums {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--rv-mute);
}
.nums span {
  display: flex;
  flex-direction: column;
}
.nums b {
  font-size: 18px;
  color: var(--rv-brand2);
}
.nums b.fast {
  color: var(--rv-red);
}
.item {
  background: #fff;
  border: 1px solid var(--rv-line);
  border-radius: 12px;
  padding: 12px 16px;
  margin-bottom: 8px;
  cursor: pointer;
}
.item.bad {
  border-left: 4px solid var(--rv-red);
  background: #fffafa;
}
.item.sel {
  border-color: var(--rv-brand2);
  box-shadow: 0 0 0 3px #1d6a5b1f;
}
.item.bad.sel {
  border-color: var(--rv-red);
  box-shadow: 0 0 0 3px #b3402e24;
}
.flag {
  font-size: 12px;
  font-weight: 600;
  color: var(--rv-red);
  background: var(--rv-redbg);
  border-radius: 6px;
  padding: 1px 8px;
  margin-right: 8px;
}
.kind {
  font-size: 12px;
  color: var(--rv-brand2);
  background: var(--rv-tint);
  border-radius: 6px;
  padding: 1px 8px;
  margin-right: 8px;
}
.name {
  font-size: 16px;
  font-weight: 650;
  word-break: break-word;
}
.why {
  margin-top: 4px;
  color: var(--rv-ink2);
  font-size: 13.5px;
}
.src {
  display: inline-block;
  font-size: 12.5px;
  border: 1px solid var(--rv-line);
  border-radius: 6px;
  padding: 0 7px;
  margin-left: 6px;
  color: var(--rv-ink2);
  background: var(--rv-tint2);
}
.src.fast {
  color: var(--rv-red);
}
.pair {
  font-size: 18px;
  font-weight: 600;
}
.empty {
  padding: 40px 0;
  text-align: center;
}
</style>
