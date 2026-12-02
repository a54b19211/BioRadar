<script setup lang="ts">
// 审核台（老师看本组，管理员看全部）：待过队列一条一屏，通过/驳回（理由必填），不批量；标注分歧由老师定；左边每人一行。
import { computed, onMounted, ref, watch } from "vue";
import EvidenceBlock from "../components/EvidenceBlock.vue";
import CandidateCard from "../components/CandidateCard.vue";
import {
  getTrialEvidence,
  getLabelEvidence,
  getReasons,
  type EvidenceSide,
  type Reasons,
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

const tab = ref<"queue" | "disputes">("queue");
const person = ref<PersonRow | null>(null);
const people = ref<PersonRow[]>([]);
const queue = ref<GroupSubmission[]>([]);
const disputes = ref<LabelRow[]>([]);
const theirSubs = ref<GroupSubmission[]>([]);
const theirLabels = ref<LabelRow[]>([]);
const loading = ref(true);
const busy = ref(false);
const error = ref("");
const notice = ref("");
const rejecting = ref(false);
const reason = ref("");

const cur = computed(() => queue.value[0] ?? null);
const curEvidence = ref<EvidenceSide[] | null>(null);
const disputeEvidence = ref<Record<number, EvidenceSide[]>>({});
const reasons = ref<Reasons | null>(null);
const reasonText = (c?: string | null) => reasons.value?.same_reasons.find((r) => r.code === c)?.label ?? c ?? "";
const pct = (v: number | null) => (v == null ? "—" : `${v}%`);
const FAST = 5; // 用时少于 5 秒的标红
const fast = (s?: number | null) => s != null && s < FAST;
watch(cur, async (c) => {
  curEvidence.value = null;
  if (!c) return;
  try {
    curEvidence.value = (await getTrialEvidence([c.object.id, ...(c.other ? [c.other.id] : [])])).evidence;
  } catch {
    curEvidence.value = null;
  }
});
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
const CHOICE: Record<string, string> = { unsure: "拿不准", not_drug: "这不是药名", none_of_these: "都不是" };
const KIND: Record<string, string> = { country: "公司国别", same_drug: "两个药是不是同一个", same_company: "两家公司是不是同一家", drug_link: "这个写法是哪个药" };
const verdictText = (m: GroupSubmission) => (m.choice ? CHOICE[m.choice] : m.kind === "drug_link" ? `认成 ${m.candidate?.name ?? ""}` : m.kind === "country" ? (m.country === "CN" ? "是中国企业" : `不是中国企业（${m.country ?? ""}）`) : (VERDICT[m.verdict] ?? m.verdict));
const object = (id: string) => `/object/${encodeURIComponent(id)}`;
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
  try {
    const out = await fn();
    notice.value = typeof ok === "function" ? ok(out) : ok;
    await loadAll();
    if (person.value) await openPerson(person.value);
  } catch (e) {
    fail(e);
    sameDone.value = cur.value?.kind === "drug_link" && error.value.includes("已经有人判过");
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
function askReject() {
  reason.value = "";
  error.value = "";
  rejecting.value = true;
}
async function reject() {
  if (!reason.value.trim()) {
    error.value = "驳回理由必填";
    return;
  }
  const id = cur.value!.id;
  rejecting.value = false;
  await act(() => rejectSubmission(id, reason.value.trim()), "已驳回，学生能看到你的理由。");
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
watch(tab, () => (person.value = null));
onMounted(() => {
  loadAll();
  getReasons().then((r) => (reasons.value = r)).catch(() => undefined);
});
</script>

<template>
  <div v-loading="loading">
    <h2>审核台</h2>
    <el-alert v-if="error && !rejecting" :title="error" type="error" show-icon :closable="false" style="margin-bottom: 8px" />
    <el-alert v-if="notice" :title="notice" type="success" show-icon style="margin-bottom: 8px" @close="notice = ''" />
    <div class="layout">
      <aside>
        <div class="muted" style="margin-bottom: 6px">本组每人</div>
        <div
          v-for="p in people"
          :key="p.id"
          class="person"
          :class="{ on: person?.id === p.id }"
          @click="openPerson(p)"
        >
          <strong>{{ p.name }}</strong>
          <div class="muted">提交 {{ p.submitted }}　通过 {{ p.approved }}　驳回 {{ p.rejected }}　标注 {{ p.labeled }}</div>
          <div class="muted">
            每条中位 <span :class="{ fast: fast(p.median_seconds) }">{{ p.median_seconds == null ? "—" : p.median_seconds + " 秒" }}</span>　已知答案对 {{ pct(p.known_correct_pct) }}　和另一人一致 {{ pct(p.agree_pct) }}
          </div>
        </div>
        <div v-if="!people.length" class="muted">还没有人</div>
      </aside>

      <section>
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
          <el-tabs v-model="tab">
            <el-tab-pane :label="`待过（${queue.length}）`" name="queue" />
            <el-tab-pane :label="`标注分歧（${disputes.length}）`" name="disputes" />
          </el-tabs>

          <template v-if="tab === 'queue'">
            <el-empty v-if="!cur && !loading" description="没有待过的了" />
            <el-card v-else-if="cur" shadow="never">
              <p class="muted">还有 {{ queue.length }} 条　{{ KIND[cur.kind] }}</p>
              <p>
                <strong>{{ cur.submitter_name ?? cur.submitter }}</strong>　{{ cur.submitted_at.slice(0, 10) }}　判了：
                <el-tag>{{ verdictText(cur) }}</el-tag>
              </p>
              <p class="pair">
                <router-link :to="object(cur.object.id)" target="_blank">{{ cur.object.name }}</router-link>
                <template v-if="cur.other"> ／ <router-link :to="object(cur.other.id)" target="_blank">{{ cur.other.name }}</router-link></template>
              </p>
              <EvidenceBlock :sides="curEvidence" />
              <div v-if="cur.candidate" class="picked"><div class="muted">他选的候选</div><CandidateCard :cand="cur.candidate" /></div>
              <p v-if="cur.suggested_name" class="muted">他认为是：{{ cur.suggested_name }}</p>
              <p>备注：{{ cur.note }}</p>
              <p v-if="cur.reason_code" class="muted">理由：{{ reasonText(cur.reason_code) }}<span v-if="cur.seconds != null">　用时 <span :class="{ fast: fast(cur.seconds) }">{{ cur.seconds }} 秒</span></span></p>
              <p v-else-if="cur.seconds != null" class="muted">用时 <span :class="{ fast: fast(cur.seconds) }">{{ cur.seconds }} 秒</span></p>
              <p v-if="cur.object_state" class="muted">对象现状：{{ cur.object_state }}</p>
              <p v-if="cur.impact" class="muted">影响 {{ cur.impact.trials }} 个试验<span v-if="cur.impact.cards != null">，{{ cur.impact.cards }} 张卡</span></p>
              <el-alert v-if="cur.stale" type="warning" show-icon :closable="false" title="对象已被别人改过，通过会失败，请驳回让学生重提。" style="margin-bottom: 12px" />
              <el-alert v-if="sameDone" type="warning" show-icon :closable="false" title="同一条已由另一份通过，这份不用再通过了。" style="margin-bottom: 12px" />
              <el-button v-if="sameDone" type="primary" :loading="busy" @click="closeThis">关闭这份</el-button>
              <el-button v-else type="primary" :loading="busy" :disabled="cur.stale" @click="approve">通过</el-button>
              <el-button :disabled="busy" @click="askReject">驳回</el-button>
            </el-card>
          </template>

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
      </section>
    </div>

    <el-dialog v-model="rejecting" title="驳回" width="440px">
      <el-input v-model="reason" type="textarea" :rows="3" maxlength="300" placeholder="驳回理由（必填）：学生会看到" />
      <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" style="margin-top: 8px" />
      <template #footer>
        <el-button @click="rejecting = false">取消</el-button>
        <el-button type="primary" @click="reject">确定驳回</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.fast {
  color: #d03050;
  font-weight: 600;
}
.layout {
  display: flex;
  gap: 24px;
  align-items: flex-start;
}
aside {
  width: 260px;
  flex: none;
}
section {
  flex: 1;
  min-width: 0;
}
.person {
  padding: 8px 10px;
  border-radius: 6px;
  cursor: pointer;
  margin-bottom: 4px;
}
.person:hover,
.person.on {
  background: #e3efea;
}
.picked {
  margin: 8px 0;
  padding: 8px 12px;
  background: #f2f7f5;
  border-radius: 6px;
}
.pair {
  font-size: 18px;
  font-weight: 600;
}
</style>
