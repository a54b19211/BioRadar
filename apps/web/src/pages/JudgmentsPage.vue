<script setup lang="ts">
// 等人核（M60）：待人判断的清单，按影响大小排；和留痕。写只有复核员和管理员的按钮可点。
// 公网审核：学生在这里"提交判断"（老师通过才生效），顶部和"我提交的"页签看自己交了什么、老师怎么回。
import { onMounted, ref, watch } from "vue";
import { canJudge, getMine, getPending, getTrail, isStudent, type JudgmentResult, type MineRow, type PendingRow, type TrailRow } from "../api";
import JudgeDialog from "../components/JudgeDialog.vue";
import StudentJudgments from "../components/StudentJudgments.vue";

const tab = ref<"pending" | "mine" | "trail">("pending");
const mine = ref<MineRow[]>([]);
const kind = ref("");
const rows = ref<PendingRow[]>([]);
const counts = ref<Record<string, number>>({});
const assignedN = ref(0);
const doneN = ref(0);
const next = ref<number | null>(null);
const trail = ref<TrailRow[]>([]);
const trailNext = ref<number | null>(null);
const loading = ref(true);
const error = ref("");
const notice = ref("");

const dlg = ref<{ row: PendingRow | null; action: string; revokeId: number | null }>({ row: null, action: "", revokeId: null });

const KIND: Record<string, string> = {
  country: "公司国别要复核",
  same_drug: "两个药是不是同一个",
  drug_link: "这个写法是哪个药",
  not_drug_name: "是不是药名",
  same_company: "两家公司是不是同一家",
};
const SOURCE: Record<string, string> = {
  same_drug_bridge: "同一个药连着两家",
  same_record_ids: "同一份记录里中英文",
  model: "模型猜的",
  dict_alias: "旧字典别名",
  prefix: "名字开头像",
};
const object = (id: string) => `/object/${encodeURIComponent(id)}`;

async function load(more = false) {
  loading.value = true;
  error.value = "";
  try {
    const got = await getPending(kind.value, more ? (next.value ?? 0) : 0);
    rows.value = more ? [...rows.value, ...got.rows] : got.rows;
    counts.value = got.counts;
    assignedN.value = got.assigned ?? 0;
    doneN.value = got.done ?? 0;
    next.value = got.next;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
}

async function loadMine() {
  try {
    mine.value = (await getMine()).rows;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  }
}
const waiting = (r: PendingRow) =>
  mine.value.some((m) => m.status === "pending_teacher" && m.kind === r.kind && m.object.id === r.object.id && (m.other?.id ?? null) === (r.other?.id ?? null));
const mineCount = (st: string) => mine.value.filter((m) => m.status === st).length;
const STATUS: Record<string, string> = { pending_teacher: "等老师", approved: "已通过", rejected: "被驳回" };
const VERDICT: Record<string, string> = { same: "是同一个", different: "不是", subsidiary: "是子公司" };
const stamp = (t?: string | null) => (t ? new Date(t).toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—");
const CHOICE: Record<string, string> = { unsure: "拿不准", not_drug: "这不是药名", none_of_these: "都不是" };
const verdictText = (m: MineRow) => (m.choice ? CHOICE[m.choice] : m.kind === "drug_link" ? `认成 ${m.candidate?.name ?? ""}` : m.kind === "country" ? (m.country === "CN" ? "是中国企业" : `不是（${m.country ?? ""}）`) : (VERDICT[m.verdict] ?? m.verdict));
function submitted() {
  close();
  notice.value = "已交给老师，通过之前对象不会变。";
  load();
  loadMine();
}

async function loadTrail(more = false) {
  loading.value = true;
  try {
    const got = await getTrail(more ? (trailNext.value ?? undefined) : undefined);
    trail.value = more ? [...trail.value, ...got.rows] : got.rows;
    trailNext.value = got.next;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
}

function ask(row: PendingRow, action: string) {
  dlg.value = { row, action, revokeId: null };
}
function close() {
  dlg.value = { row: null, action: "", revokeId: null };
}
function done(r: JudgmentResult) {
  close();
  const f = r.follow;
  notice.value =
    "已记下。" + (f?.state === "running" ? "本周还没结的信号正在按新结论重判，卡会重写。" : "") + (r.drug_count_after != null ? `药现在 ${r.drug_count_after} 个。` : "");
  tab.value === "pending" ? load() : loadTrail();
}
const reason = (r: PendingRow) => (r.source ? `${SOURCE[r.source] ?? r.source}：${r.reason}` : r.reason);
const revokable = (t: TrailRow) => t.action !== "revoke" && !t.revoked_by;
const followText = (t: TrailRow) =>
  t.follow ? `重判 ${t.follow.signals_rejudged} 个信号，重写 ${t.follow.cards_rewritten} 张卡${t.follow.state === "failed" ? "（没做完）" : t.follow.state === "running" ? "（进行中）" : ""}` : "—";

watch(kind, () => load());
watch(tab, (t) => {
  if (t === "trail" && !trail.value.length) loadTrail();
  if (t === "mine") loadMine();
});
onMounted(() => {
  if (isStudent()) return; // 学生用新版式（StudentJudgments），自己加载
  load();
});
</script>

<template>
  <StudentJudgments v-if="isStudent()" />
  <div v-else v-loading="loading">
    <h2>等人核</h2>
    <el-tabs v-model="tab">
      <el-tab-pane label="待判断" name="pending" />
      <el-tab-pane v-if="isStudent()" label="我提交的" name="mine" />
      <el-tab-pane v-if="!isStudent()" label="留痕" name="trail" />
    </el-tabs>
    <el-alert v-if="isStudent() && tab === 'pending'" type="info" show-icon :closable="false" style="margin-bottom: 8px">
      <template #title>
        分给你 {{ assignedN }} 条，已判 {{ doneN }} 条。我提交的：等老师 {{ mineCount("pending_teacher") }}，已通过 {{ mineCount("approved") }}，被驳回 {{ mineCount("rejected") }}
        <a href="#" style="margin-left: 8px" @click.prevent="tab = 'mine'">看明细</a>
      </template>
    </el-alert>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <el-alert v-if="notice" :title="notice" type="success" show-icon @close="notice = ''" />

    <template v-if="tab === 'mine'">
      <el-table :data="mine" size="small" empty-text="还没有提交过">
        <el-table-column label="哪天" width="110"><template #default="{ row }">{{ row.submitted_at.slice(0, 10) }}</template></el-table-column>
        <el-table-column label="我判了什么">
          <template #default="{ row }">
            {{ verdictText(row) }}：{{ row.object.name }}<template v-if="row.other"> ／ {{ row.other.name }}</template>
            <div class="muted">{{ row.note }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'approved' ? 'success' : row.status === 'rejected' ? 'danger' : 'info'" size="small">{{ STATUS[row.status] }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="老师的回复">
          <template #default="{ row }">
            <span v-if="row.status === 'rejected'">驳回理由：{{ row.reject_reason }}</span>
            <span v-else-if="row.status === 'approved'" class="muted">{{ row.decided_at?.slice(0, 10) }} 通过</span>
            <span v-else class="muted">等老师看</span>
          </template>
        </el-table-column>
      </el-table>
    </template>

    <template v-else-if="tab === 'pending'">
      <p v-if="isStudent()" class="muted">
        <el-select v-model="kind" size="small" style="width: 200px" placeholder="全部类型" clearable>
          <el-option v-for="(t, k) in KIND" :key="k" :label="t" :value="k" />
        </el-select>
      </p>
      <p v-else class="muted">
        共 {{ counts.total ?? 0 }} 条：公司国别 {{ counts.country ?? 0 }}，两个药是不是同一个 {{ counts.same_drug ?? 0 }}，是不是药名
        {{ counts.not_drug_name ?? 0 }}，两家公司是不是同一家 {{ counts.same_company ?? 0 }}。影响大的在最上面。
        <el-select v-model="kind" size="small" style="width: 200px; margin-left: 12px" placeholder="全部类型" clearable>
          <el-option v-for="(t, k) in KIND" :key="k" :label="t" :value="k" />
        </el-select>
      </p>
      <el-table :data="rows" size="small" :row-class-name="({ row }: { row: PendingRow }) => (isStudent() && waiting(row) ? 'waiting' : '')">
        <el-table-column label="类型" width="150"><template #default="{ row }">{{ KIND[row.kind] }}</template></el-table-column>
        <el-table-column label="对象">
          <template #default="{ row }">
            <router-link :to="object(row.object.id)">{{ row.object.name }}</router-link>
            <template v-if="row.other"> ／ <router-link :to="object(row.other.id)">{{ row.other.name }}</router-link></template>
            <div class="muted">{{ reason(row) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="影响" width="190">
          <template #default="{ row }">
            {{ row.impact.trials }} 个试验，{{ row.impact.cards }} 张卡<span v-if="row.impact.applications != null">，{{ row.impact.applications }} 个受理号</span>
          </template>
        </el-table-column>
        <el-table-column label="判断" width="330">
          <template #default="{ row }">
            <template v-if="isStudent()">
              <el-button v-if="row.kind === 'not_drug_name'" size="small" disabled>只看，不能判</el-button>
              <el-button v-else-if="waiting(row)" size="small" disabled>等老师</el-button>
              <el-button v-else size="small" type="primary" @click="ask(row, '')">提交判断</el-button>
            </template>
            <template v-else-if="canJudge()">
              <template v-if="row.kind === 'country'">
                <el-button size="small" type="primary" @click="ask(row, 'country_cn')">是中国企业</el-button>
                <el-button size="small" @click="ask(row, 'country_other')">不是</el-button>
              </template>
              <template v-else-if="row.kind === 'same_drug'">
                <el-button size="small" type="primary" @click="ask(row, 'same')">是同一个</el-button>
                <el-button size="small" @click="ask(row, 'different')">不是</el-button>
              </template>
              <template v-else-if="row.kind === 'same_company'">
                <el-button size="small" type="primary" @click="ask(row, 'same')">同一家</el-button>
                <el-button size="small" @click="ask(row, 'different')">不是</el-button>
                <el-button size="small" @click="ask(row, 'subsidiary')">是子公司</el-button>
              </template>
            </template>
            <router-link :to="object(row.object.id)" style="margin-left: 8px">进对象页</router-link>
          </template>
        </el-table-column>
      </el-table>
      <el-button v-if="next != null" size="small" style="margin-top: 8px" @click="load(true)">再看 50 条</el-button>
    </template>

    <template v-else>
      <el-table :data="trail" size="small">
        <el-table-column label="谁、哪天几点" width="250">
          <template #default="{ row }">
            <template v-if="row.submitted_by">
              提交 {{ row.submitted_by_name ?? row.submitted_by }}　{{ stamp(row.submitted_at) }}<br />
              通过 {{ row.decided_by_name ?? row.decided_by }}　{{ stamp(row.decided_at) }}
            </template>
            <template v-else>{{ row.by }}　{{ stamp(row.at) }}</template>
          </template>
        </el-table-column>
        <el-table-column label="判了什么">
          <template #default="{ row }">
            {{ row.action === "revoke" ? "撤销" : row.action === "deny" ? "判为不是" : "确认" }}：{{ row.object.name }}
            <template v-if="row.other"> ／ {{ row.other.name }}</template>
            <div class="muted">{{ row.note }}</div>
          </template>
        </el-table-column>
        <el-table-column label="因此变了什么" width="260"><template #default="{ row }">{{ followText(row) }}</template></el-table-column>
        <el-table-column label="" width="90">
          <template #default="{ row }">
            <el-button v-if="canJudge() && revokable(row)" size="small" @click="dlg = { row: null, action: '', revokeId: row.judgment_id }">撤销</el-button>
            <span v-else-if="row.revoked_by" class="muted">已撤销</span>
          </template>
        </el-table-column>
      </el-table>
      <el-button v-if="trailNext != null" size="small" style="margin-top: 8px" @click="loadTrail(true)">再看更早的</el-button>
    </template>

    <JudgeDialog :row="dlg.row" :action="dlg.action" :revoke-id="dlg.revokeId" :as-student="isStudent()" @done="done" @submitted="submitted" @close="close" />
  </div>
</template>

<style scoped>
:deep(.waiting) {
  color: #9aa8a3;
}
:deep(.waiting a) {
  color: #9aa8a3;
}
</style>
