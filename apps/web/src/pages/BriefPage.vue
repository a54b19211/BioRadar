<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { PUBLIC } from "../public";
import { ApiError, auth, getBrief, getVocab, markCard, type Brief, type BriefCard, type S2Card, type BriefLine, type MarkValue, type Vocab } from "../api";

// The marking buttons write to the database: never in the public build, and only for those who may mark.
const canMark = computed(() => !PUBLIC && (auth.role === "analyst" || auth.role === "reviewer" || auth.role === "admin"));
const route = useRoute();
const router = useRouter();

const DAY = 86400000;
const tagText: Record<string, string> = { jiangsu: "涉及江苏", key_trial: "关键试验", stopped: "试验停止" };
const weightText: Record<string, string> = {
  key_trial: "关键试验",
  mnc_partner: "合作方有跨国药企",
  jiangsu_site: "江苏试验点",
};
const groups: [string, string][] = [
  ["results_posted", "出结果"],
  ["completed", "完成"],
  ["enrollment_closed", "入组完成"],
  ["recruiting", "开始招募"],
  ["new_registration", "新登记"],
  ["other", "其余"],
];
// the CDE list codes (btd ...) in the site's words, from GET /api/vocab (reg_list)
const vocab = ref<Vocab | null>(null);
getVocab()
  .then((v) => (vocab.value = v))
  .catch(() => undefined);
const listCodes = computed(() => Object.keys(vocab.value?.reg_list ?? {}));
const listText = computed(() => vocab.value?.reg_list ?? {});
// a list code standing alone in a sentence or a cell is written in Chinese
const zhList = (text: string | null | undefined): string => {
  let out = text ?? "";
  for (const code of listCodes.value) out = out.replace(new RegExp(`(?<![A-Za-z0-9_])${code}(?![A-Za-z0-9_])`, "g"), listText.value[code]);
  return out;
};
// The tag of an S2 card names the place names the applicant's name actually has (the same as the gate sentence).
// The FDA letters and recalls (fda_crl, fda_recall) say how the Jiangsu label was judged: by the name, or by the
// city's pinyin only (then the same-name-city note).
const fdaLists = ["fda_crl", "fda_recall"];
const s2Tag = (card: S2Card, t: string): string => {
  if (t === "class_i") return "一级召回";
  if (t !== "jiangsu_applicant" && t !== "jiangsu_city") return t;
  const words = card.jiangsu_words ?? [];
  const quoted = words.map((w) => `“${w}”`).join("、");
  if (fdaLists.includes(card.list)) {
    if (!words.length) return "企业在江苏";
    return `企业名称、地址或所在城市含${quoted}（${card.jiangsu_basis === "city" ? "按城市名判，同名城市可能不在江苏" : "按名称判，不是注册地核实"}）`;
  }
  return words.length ? `申请人名称含${quoted}` : "申请人名称含江苏地名";
};
const calendarText: Record<string, string> = { data_protection_end: "数据保护到期", notice_end: "公示截止" };
const buttons: [MarkValue, string][] = [
  ["worth", "值得写"],
  ["not_worth", "不值得"],
  ["known", "已知道"],
];

// Monday of the week that contains today (Beijing time), as YYYY-MM-DD.
function thisMonday(): string {
  const today = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date());
  const d = new Date(`${today}T00:00:00Z`);
  const back = (d.getUTCDay() + 6) % 7;
  return new Date(d.getTime() - back * DAY).toISOString().slice(0, 10);
}
const shiftWeek = (w: string, weeks: number) =>
  new Date(new Date(`${w}T00:00:00Z`).getTime() + weeks * 7 * DAY).toISOString().slice(0, 10);

const route_week = computed(() => route.params.week as string | undefined);
const week = ref(route_week.value || thisMonday());
const brief = ref<Brief | null>(null);
const loading = ref(false);
const error = ref("");
const marking = ref<string | null>(null);

async function load() {
  const wanted = route_week.value;
  loading.value = true;
  error.value = "";
  try {
    // /brief with no week is this week, one request; an earlier week is the reader's click on 上一周.
    const w = wanted || thisMonday();
    const got = await getBrief(w);
    if (wanted === route_week.value) {
      week.value = w;
      brief.value = got;
    }
  } catch (e) {
    if (wanted !== route_week.value) return;
    brief.value = null;
    error.value =
      e instanceof ApiError && e.status === 400
        ? `这一天不是周一，请选周一的日期（${e.message}）`
        : e instanceof Error
          ? e.message
          : "加载失败";
  } finally {
    if (wanted === route_week.value) loading.value = false;
  }
}
watch(route_week, load, { immediate: true });

function go(w: string) {
  router.push(`/brief/${w}`);
}
const picked = computed({
  get: () => week.value,
  set: (v: string | null) => {
    if (v) go(v);
  },
});

const beijing = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : beijing.format(d);
}

const ctgov = (nct: string) => `https://clinicaltrials.gov/study/${nct}`;
const join = (xs: string[] | undefined, sep: string) => (xs && xs.length ? xs.join(sep) : "");
const weights = (ws: string[]) => (ws.length ? ws.map((w) => weightText[w] ?? w).join("、") : "无");
const material = (card: BriefCard, id: string) => card.materials.find((m) => m.id === id);
// m3 and on of a trial card: the CDE column pages of the lists the drug is on (the regulatory weight)
const listPages = (card: BriefCard) => card.materials.filter((m) => !["m1", "m2"].includes(m.id));
const lines = (xs: BriefLine[] | undefined) => xs ?? [];
const s2Material = (card: S2Card, id: string) => card.materials.find((m) => m.id === id);

// Each person's last mark on the card; "none" (withdrawn) is not shown.
function latestMarks(card: BriefCard) {
  const last = new Map<string, { mark: MarkValue; user: string; at: string }>();
  for (const m of card.marks) last.set(m.user, m);
  return [...last.values()].filter((m) => m.mark !== "none");
}
function myMark(card: BriefCard): MarkValue {
  return latestMarks(card).find((m) => m.user === auth.name)?.mark ?? "none";
}
const markText = (m: MarkValue) => buttons.find((b) => b[0] === m)?.[1] ?? m;

async function click(card: BriefCard, mark: MarkValue) {
  const next: MarkValue = myMark(card) === mark ? "none" : mark;
  marking.value = card.id;
  try {
    await markCard(card.id, next);
    card.marks = [...card.marks, { mark: next, user: auth.name, at: new Date().toISOString() }];
  } catch (e) {
    ElMessage.error(
      e instanceof ApiError && e.status === 403
        ? "没有标记权限（需要分析员角色）"
        : `标记失败：${e instanceof Error ? e.message : e}`,
    );
  } finally {
    marking.value = null;
  }
}
const dueKind: Record<string, string> = { open_recruiting: "招募类状态", followup_overdue: "入组完成未结束" };
const updateKind: Record<string, string> = { never_updated: "过期后没更新过", updated_still_open: "更新过但仍开着" };
const ledgerRows = (key: string) => brief.value?.ledger?.[key] ?? [];
const openGroups = ref<string[]>([]);
</script>

<template>
  <div class="brief">
    <div class="bar">
      <el-button size="small" @click="go(shiftWeek(week, -1))">上一周</el-button>
      <el-date-picker v-model="picked" type="date" value-format="YYYY-MM-DD" :clearable="false" size="small" />
      <el-button size="small" @click="go(shiftWeek(week, 1))">下一周</el-button>
      <strong>{{ week }} 起的一周</strong>
    </div>

    <el-skeleton v-if="loading && !brief" :rows="6" animated />
    <el-alert v-else-if="error" type="error" :closable="false" show-icon :title="error" />
    <template v-else-if="brief">
      <h2>卡片（{{ brief.cards.length }}）</h2>
      <el-empty v-if="!brief.cards.length" :description="week === thisMonday() ? '本周没有卡' : '这一周没有卡'" />
      <el-card v-for="card in brief.cards" :key="card.id" class="card" shadow="never">
        <template #header>
          <div class="head">
            <el-link :href="ctgov(card.nct)" target="_blank" type="primary">{{ card.nct }}</el-link>
            <span class="muted">事件日期 {{ card.event_date || "未知" }}</span>
            <el-tag v-for="t in card.tags" :key="t" size="small" type="warning">{{ tagText[t] ?? t }}</el-tag>
          </div>
          <div class="muted">初步观点，结论由研究员下</div>
        </template>

        <section>
          <h4>发生了什么</h4>
          <p v-for="l in lines(card.body.happened)" :key="l.id" class="line">
            <el-tag v-if="l.kind === 'inference'" size="small" type="info">推断</el-tag>
            {{ l.text }}
            <template v-if="l.kind === 'fact'">
              <el-popover v-for="c in l.cites" :key="c" placement="bottom" :width="420" trigger="click">
                <template #reference>
                  <el-link type="primary" underline="never">[{{ c }}]</el-link>
                </template>
                <template v-if="material(card, c)">
                  <div class="muted">材料 {{ c }}，版本 {{ material(card, c)!.version_id }}</div>
                  <div>
                    <el-link :href="material(card, c)!.url || ctgov(card.nct)" target="_blank" type="primary">
                      原文：官方登记页
                    </el-link>
                  </div>
                  <pre class="source">{{ material(card, c)!.text }}</pre>
                </template>
                <span v-else class="muted">没有找到材料 {{ c }}</span>
              </el-popover>
            </template>
          </p>
        </section>
        <section>
          <h4>为什么值得看</h4>
          <ul>
            <li v-for="(w, i) in card.body.why" :key="i">{{ w }}</li>
          </ul>
          <p v-for="m in listPages(card)" :key="m.id" class="muted">
            <el-link v-if="m.url" :href="m.url" target="_blank" type="primary">官方栏目页</el-link>
            {{ m.text.split("\n")[0] }}（这类名单没有单条网址，这是官方栏目页）
          </p>
        </section>
        <section v-if="lines(card.body.logic).length">
          <h4>逻辑</h4>
          <p v-for="l in lines(card.body.logic)" :key="l.id" class="line">
            <el-tag v-if="l.kind === 'inference'" size="small" type="info">推断</el-tag>
            {{ l.text }}
            <template v-if="l.kind === 'fact'">
              <el-popover v-for="c in l.cites" :key="c" placement="bottom" :width="420" trigger="click">
                <template #reference>
                  <el-link type="primary" underline="never">[{{ c }}]</el-link>
                </template>
                <template v-if="material(card, c)">
                  <div class="muted">材料 {{ c }}，版本 {{ material(card, c)!.version_id }}</div>
                  <div>
                    <el-link :href="material(card, c)!.url || ctgov(card.nct)" target="_blank" type="primary">
                      原文：官方登记页
                    </el-link>
                  </div>
                  <pre class="source">{{ material(card, c)!.text }}</pre>
                </template>
                <span v-else class="muted">没有找到材料 {{ c }}</span>
              </el-popover>
            </template>
          </p>
        </section>
        <section>
          <h4>反面和缺口</h4>
          <h5>反面</h5>
          <ul>
            <li v-for="(w, i) in card.body.counter" :key="i">{{ w }}</li>
          </ul>
          <h5>缺口</h5>
          <ul>
            <li v-for="(w, i) in card.body.gaps" :key="i">{{ w }}</li>
          </ul>
        </section>
        <section>
          <h4>可以往哪写</h4>
          <p>{{ card.body.direction }}</p>
        </section>

        <div v-if="canMark" class="marks">
          <el-button
            v-for="[m, text] in buttons"
            :key="m"
            size="small"
            :type="myMark(card) === m ? 'primary' : 'default'"
            :disabled="marking === card.id"
            @click="click(card, m)"
          >
            {{ text }}
          </el-button>
          <span v-for="m in latestMarks(card)" :key="m.user" class="muted">
            {{ m.user }}：{{ markText(m.mark) }}（{{ when(m.at) }}）
          </span>
        </div>
        <div class="foot muted">
          登记号
          <el-link :href="ctgov(card.nct)" target="_blank" type="primary">{{ card.nct }}</el-link>
          · 规则版本（决定出不出卡的那套规则）{{ card.rules_version }}<template v-if="card.model">
            · 模型（帮忙写初步观点的模型）{{ card.model }}</template
          >
        </div>
      </el-card>

      <h2>药审中心名单（{{ brief.s2_cards.length }}）</h2>
      <el-empty v-if="!brief.s2_cards.length" description="这一周名单上没有出卡的新纳入" />
      <el-card v-for="card in brief.s2_cards" :key="card.id" class="card" shadow="never">
        <template #header>
          <div class="head">
            <el-tag size="small">{{ listText[card.list] ?? zhList(card.list) }}</el-tag>
            <span class="muted">事件日期 {{ card.event_date || "未知" }}</span>
            <el-tag v-for="t in card.tags.filter((x) => x !== card.list && !(x in listText))" :key="t" size="small" type="warning">{{ s2Tag(card, t) }}</el-tag>
          </div>
          <div class="muted">初步观点，结论由研究员下</div>
        </template>
        <section>
          <h4>发生了什么</h4>
          <p v-for="l in lines(card.body.happened)" :key="l.id" class="line">
            {{ zhList(l.text) }}
            <el-popover v-for="c in l.cites" :key="c" placement="bottom" :width="420" trigger="click">
              <template #reference>
                <el-link type="primary" underline="never">[{{ c }}]</el-link>
              </template>
              <template v-if="s2Material(card, c)">
                <div class="muted">材料 {{ c }}，版本 {{ s2Material(card, c)!.version_id }}</div>
                <div v-if="s2Material(card, c)!.url">
                  <el-link :href="s2Material(card, c)!.url!" target="_blank" type="primary">
                    原文：官方栏目页（没有单条网址）
                  </el-link>
                </div>
                <pre class="source">{{ zhList(s2Material(card, c)!.text) }}</pre>
              </template>
              <span v-else class="muted">没有找到材料 {{ c }}</span>
            </el-popover>
          </p>
        </section>
        <section>
          <h4>为什么值得看</h4>
          <ul>
            <li v-for="(w, i) in card.body.why" :key="i">{{ zhList(w) }}</li>
          </ul>
        </section>
        <section>
          <h4>反面和缺口</h4>
          <h5>反面</h5>
          <ul>
            <li v-for="(w, i) in card.body.counter" :key="i">{{ zhList(w) }}</li>
          </ul>
          <h5>缺口</h5>
          <ul>
            <li v-for="(w, i) in card.body.gaps" :key="i">{{ zhList(w) }}</li>
          </ul>
        </section>
        <section>
          <h4>可以往哪写</h4>
          <p>{{ zhList(card.body.direction) }}</p>
        </section>
        <div class="foot muted">
          规则版本（决定出不出卡的那套规则）{{ card.rules_version }}<template v-if="card.model">
            · 模型（帮忙写初步观点的模型）{{ card.model }}</template
          >
        </div>
      </el-card>

      <h2>药审中心名单周表（{{ brief.s2_listed.length }}）</h2>
      <p v-if="!brief.s2_listed.length" class="muted">暂无</p>
      <el-table v-else :data="brief.s2_listed" size="small">
        <el-table-column prop="list_zh" label="名单" width="130" />
        <el-table-column label="内容" min-width="320">
          <template #default="{ row }">{{ zhList(row.text) }}</template>
        </el-table-column>
        <el-table-column prop="event_date" label="日期" width="110" />
        <el-table-column label="没出卡的原因" min-width="160">
          <template #default="{ row }">{{ zhList(row.reason) }}</template>
        </el-table-column>
      </el-table>

      <h2>偏离未过门（{{ brief.listed.length }}）</h2>
      <el-table :data="brief.listed" size="small" empty-text="本周没有">
        <el-table-column label="登记号" width="130">
          <template #default="{ row }">
            <el-link :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
          </template>
        </el-table-column>
        <el-table-column prop="title" label="标题" min-width="200" />
        <el-table-column prop="sponsor" label="申办方" min-width="120" />
        <el-table-column prop="phase" label="阶段" width="90" />
        <el-table-column prop="event_date" label="事件日期" width="110" />
        <el-table-column label="事件" min-width="100">
          <template #default="{ row }">{{ join(row.events, "、") }}</template>
        </el-table-column>
        <el-table-column label="没过哪条" min-width="180">
          <template #default="{ row }">{{ join(row.not_passed, "；") }}</template>
        </el-table-column>
      </el-table>

      <h2>正常进展</h2>
      <el-collapse v-model="openGroups">
        <el-collapse-item
          v-for="[key, name] in groups"
          :key="key"
          :name="key"
          :title="`${name}（${ledgerRows(key).length}）`"
        >
          <el-table :data="ledgerRows(key)" size="small" empty-text="本组没有">
            <el-table-column label="登记号" width="130">
              <template #default="{ row }">
                <el-link :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
              </template>
            </el-table-column>
            <el-table-column prop="title" label="标题" min-width="200" />
            <el-table-column prop="sponsor" label="申办方" min-width="120" />
            <el-table-column prop="phase" label="阶段" width="90" />
            <el-table-column prop="event_date" label="事件日期" width="110" />
            <el-table-column label="份量标签" min-width="140">
              <template #default="{ row }">{{ weights(row.weights) }}</template>
            </el-table-column>
          </el-table>
        </el-collapse-item>
      </el-collapse>

      <h2>来源最近采到日和最近一次成功运行</h2>
      <ul>
        <li>
          来源：{{ vocab?.source?.[brief.coverage.source] ?? brief.coverage.source }}，最近采到日：{{ when(brief.coverage.last_first_seen) || "未取到采集时间" }}
        </li>
        <li>最近一次成功入账：{{ when(brief.coverage.last_daily_ok) || "尚无记录" }}</li>
        <li>最近一次成功出卡：{{ when(brief.coverage.last_weekly_ok) || "尚无记录" }}</li>
        <li>范围说明：{{ brief.coverage.note }}</li>
      </ul>

      <h2>被扣下的（{{ brief.withheld.length }}）</h2>
      <p v-if="!brief.withheld.length" class="muted">本周没有被扣下的</p>
      <el-table v-else :data="brief.withheld" size="small">
        <el-table-column label="登记号" width="130">
          <template #default="{ row }">
            <el-link :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
          </template>
        </el-table-column>
        <el-table-column prop="title" label="标题" min-width="200" />
        <el-table-column label="事件" min-width="100">
          <template #default="{ row }">{{ join(row.events, "、") }}</template>
        </el-table-column>
        <el-table-column prop="reason" label="原因" min-width="180" />
      </el-table>

      <h2>超出名额的（{{ brief.over_quota.length }}）</h2>
      <p v-if="!brief.over_quota.length" class="muted">本周没有超出名额的</p>
      <el-table v-else :data="brief.over_quota" size="small">
        <el-table-column label="登记号" width="130">
          <template #default="{ row }">
            <el-link :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
          </template>
        </el-table-column>
        <el-table-column prop="title" label="标题" min-width="200" />
        <el-table-column prop="sponsor" label="申办方" min-width="120" />
        <el-table-column prop="phase" label="阶段" width="90" />
        <el-table-column prop="event_date" label="事件日期" width="110" />
        <el-table-column label="事件" min-width="100">
          <template #default="{ row }">{{ join(row.events, "、") }}</template>
        </el-table-column>
        <el-table-column label="没过哪条" min-width="180">
          <template #default="{ row }">{{ join(row.not_passed, "；") }}</template>
        </el-table-column>
      </el-table>

      <h2>到期沉默：本周新增（{{ brief.overdue_new?.length ?? 0 }}）</h2>
      <p v-if="!brief.overdue_new?.length" class="muted">暂无</p>
      <el-table v-else :data="brief.overdue_new" size="small">
        <el-table-column label="登记号" width="130">
          <template #default="{ row }">
            <el-link :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
          </template>
        </el-table-column>
        <el-table-column prop="title" label="标题" min-width="200" />
        <el-table-column prop="sponsor" label="申办方" min-width="120" />
        <el-table-column prop="phase" label="阶段" width="90" />
        <el-table-column prop="due_date" label="到期日" width="110" />
        <el-table-column prop="overdue_days" label="已过期（天）" width="110" />
        <el-table-column label="状态" width="130">
          <template #default="{ row }">{{ dueKind[row.kind] ?? row.kind }}</template>
        </el-table-column>
        <el-table-column label="更新情况" width="150">
          <template #default="{ row }">{{ updateKind[row.update_kind] ?? row.update_kind }}</template>
        </el-table-column>
      </el-table>

      <h2>到期沉默：存量</h2>
      <p v-if="!brief.overdue_stock" class="muted">暂无</p>
      <template v-else>
        <p>
          共 {{ brief.overdue_stock.count }} 个；过期后没更新过 {{ brief.overdue_stock.never_updated }} 个；更新过但仍开着
          {{ brief.overdue_stock.updated_still_open }} 个
        </p>
        <p class="muted">
          按 {{ brief.overdue_stock.as_of }} 计，普查快照第 {{ brief.overdue_stock.pull_id ?? "?" }} 份，取于
          {{ when(brief.overdue_stock.pull_finished_at) || "未知" }}
        </p>
      </template>

      <h2>未来四周到期的日历（{{ brief.calendar?.length ?? 0 }}）</h2>
      <p v-if="!brief.calendar?.length" class="muted">暂无</p>
      <el-table v-else :data="brief.calendar" size="small">
        <el-table-column label="登记号" width="130">
          <template #default="{ row }">
            <el-link v-if="row.nct" :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
            <span v-else>{{ row.accept_no || "" }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="title" label="标题" min-width="200" />
        <el-table-column label="申办方" min-width="120">
          <template #default="{ row }">{{ row.sponsor ?? row.holder }}</template>
        </el-table-column>
        <el-table-column label="阶段" width="90">
          <template #default="{ row }">{{ row.phase ?? (row.protection_period ? `保护期 ${row.protection_period}` : "") }}</template>
        </el-table-column>
        <el-table-column prop="due_date" label="到期日" width="110" />
        <el-table-column label="状态" width="130">
          <template #default="{ row }">{{ row.type ? calendarText[row.type] : (dueKind[row.kind] ?? row.kind) }}</template>
        </el-table-column>
      </el-table>
    </template>
  </div>
</template>

<style scoped>
.bar {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}
.card {
  margin-bottom: 16px;
}
.head {
  display: flex;
  gap: 8px;
  align-items: center;
}
h4 {
  margin: 12px 0 4px;
}
h5 {
  margin: 6px 0 2px;
  color: var(--el-text-color-secondary);
}
.line {
  margin: 4px 0;
}
.source {
  white-space: pre-wrap;
  max-height: 260px;
  overflow: auto;
  font-size: 12px;
}
.marks {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin-top: 12px;
}
.foot {
  margin-top: 8px;
  font-size: 12px;
}
</style>
