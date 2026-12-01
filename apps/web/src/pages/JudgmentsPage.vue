<script setup lang="ts">
// 等人核（M60）：待人判断的清单，按影响大小排；和留痕。只有内网版有这一页；写只有复核员和管理员的按钮可点。
import { onMounted, ref, watch } from "vue";
import { canJudge, getPending, getTrail, type JudgmentResult, type PendingRow, type TrailRow } from "../api";
import JudgeDialog from "../components/JudgeDialog.vue";

const tab = ref<"pending" | "trail">("pending");
const kind = ref("");
const rows = ref<PendingRow[]>([]);
const counts = ref<Record<string, number>>({});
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
    next.value = got.next;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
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
watch(tab, (t) => (t === "trail" && !trail.value.length ? loadTrail() : null));
onMounted(() => load());
</script>

<template>
  <div v-loading="loading">
    <h2>等人核</h2>
    <el-tabs v-model="tab">
      <el-tab-pane label="待判断" name="pending" />
      <el-tab-pane label="留痕" name="trail" />
    </el-tabs>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <el-alert v-if="notice" :title="notice" type="success" show-icon @close="notice = ''" />

    <template v-if="tab === 'pending'">
      <p class="muted">
        共 {{ counts.total ?? 0 }} 条：公司国别 {{ counts.country ?? 0 }}，两个药是不是同一个 {{ counts.same_drug ?? 0 }}，是不是药名
        {{ counts.not_drug_name ?? 0 }}，两家公司是不是同一家 {{ counts.same_company ?? 0 }}。影响大的在最上面。
        <el-select v-model="kind" size="small" style="width: 200px; margin-left: 12px" placeholder="全部类型" clearable>
          <el-option v-for="(t, k) in KIND" :key="k" :label="t" :value="k" />
        </el-select>
      </p>
      <el-table :data="rows" size="small">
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
            <template v-if="canJudge()">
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
        <el-table-column label="谁、哪天" width="190"><template #default="{ row }">{{ row.by }}　{{ row.at.slice(0, 10) }}</template></el-table-column>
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

    <JudgeDialog :row="dlg.row" :action="dlg.action" :revoke-id="dlg.revokeId" @done="done" @close="close" />
  </div>
</template>
