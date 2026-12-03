<script setup lang="ts">
// 对象页 (M59): one object on one page, read only. Header, the claims in two blocks (recorded under it / said
// about it elsewhere, each with its own count), timeline, what it is connected to, the cards and lists it is in,
// and what is not yet matched (the entrance to M60). Nothing on this page edits anything.
import { computed, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { getDrugPeers, getObjectPage, type DrugPeers, type ObjBlock, type ObjClaim, type ObjPage, type ObjSource } from "../api";
import ProductProfile from "../components/ProductProfile.vue";

const route = useRoute();
const page = ref<ObjPage | null>(null);
const loading = ref(true);
const error = ref("");
const busy = ref("");
const own = ref<ObjBlock | null>(null);
const about = ref<ObjBlock | null>(null);
const allTimeline = ref(false);
const TIMELINE_SHOWN = 20;

const ref_ = computed(() => String(route.params.ref ?? ""));
const to = (target: string) => `/object/${encodeURIComponent(target)}`;
const day = (v: string | null | undefined) => (v ? v.slice(0, 10) : "—");
const sourceLabel = (s: ObjSource) => s.title || "原件";
// When every row of a table comes from the same original, say so once above the table and keep the column short.
const same = (items: ObjClaim[] | undefined) => {
  const first = items?.[0]?.source;
  return first?.url && items!.length > 1 && items!.every((i) => i.source?.url === first.url) ? first : null;
};
const commonOwn = computed(() => same(own.value?.items));
const commonAbout = computed(() => same(about.value?.items));
const short = computed(() => (page.value?.kind === "trial" ? "登记原件" : "原件"));
const timeline = computed(() => (allTimeline.value ? page.value?.timeline : page.value?.timeline.slice(0, TIMELINE_SHOWN)) ?? []);

async function load() {
  loading.value = true;
  error.value = "";
  allTimeline.value = false;
  try {
    const got = await getObjectPage(ref_.value);
    page.value = got;
    own.value = got.claims.own ?? null;
    about.value = got.claims.about ?? null;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "打不开";
    page.value = null;
  } finally {
    loading.value = false;
  }
}
watch(ref_, load, { immediate: true });

// 同靶点（药页）：图里同一个靶点上的别的药。整块是线索：不是“受影响名单”，不进任何事实句和计数。
const peers = ref<DrugPeers | null>(null);
const peersError = ref("");
const DB_ZH: Record<string, string> = { OPEN_TARGETS: "Open Targets", DRUG_BANK: "DrugBank", CHEMBL: "ChEMBL" };
// 页面不露代码：去掉“还没接上”里括号中的说法代号
const plainName = (s: string) => s.replace(/（[^（）]*[A-Za-z_.*%][^（）]*）/g, "");
// 一步出处可点的原件：试验登记页，或公开库给的原文网址（最多两个）
const stepLinks = (s: { original_url?: string; source_urls?: string[] }) => (s.original_url ? [s.original_url] : (s.source_urls ?? []).slice(0, 2));
const PHASE_ZH: Record<string, string> = { EARLY_PHASE1: "早期一期", PHASE1: "一期", PHASE2: "二期", PHASE3: "三期", PHASE4: "四期", NA: "不适用" };
async function loadPeers() {
  peers.value = null;
  peersError.value = "";
  if (!ref_.value.startsWith("drug:")) return;
  try {
    peers.value = await getDrugPeers(ref_.value);
  } catch (e) {
    peersError.value = e instanceof Error ? e.message : "同靶点暂时读不到";
  }
}
watch(ref_, loadPeers, { immediate: true });

const blockRef = (b: "own" | "about") => (b === "own" ? own : about);
// 公司页：选中的角色（默认第一个有数的）
const roleTab = ref("");
watch(page, (p) => {
  roleTab.value = p?.roles?.groups.find((g) => g.count)?.role ?? p?.roles?.groups[0]?.role ?? "";
});
// 公司页的一句话：作为申请人出现在几个受理号上、作为持有人几个产品、作为生产企业几个产品
const roleSentence = computed(() => {
  const gs = page.value?.roles?.groups ?? [];
  const n = (r: string) => gs.find((g) => g.role === r)?.count ?? 0;
  const by = (r: string) => gs.find((g) => g.role === r)?.by_name;
  const parts = [
    by("申请人") ? `申请人一栏写着这个名字的受理号 ${n("申请人")} 个` : `作为申请人出现在 ${n("申请人")} 个受理号上`,
    by("上市许可持有人") ? `上市许可持有人一栏写着这个名字的产品 ${n("上市许可持有人")} 个` : `作为上市许可持有人 ${n("上市许可持有人")} 个产品`,
    by("生产企业") ? `生产企业一栏写着这个名字的产品 ${n("生产企业")} 个` : `作为生产企业 ${n("生产企业")} 个产品`,
  ];
  for (const g of gs) if (!["申请人", "上市许可持有人", "生产企业"].includes(g.role)) parts.push(`作为${g.role} ${g.count} 个${g.what}`);
  const anyByName = gs.some((g) => g.by_name);
  return (anyByName ? "按名字汇集：" : "") + parts.join("、") + (anyByName ? "（按名字对的，还没连成对象）" : "");
});
// 公司页：时间线、它连着谁、相关的卡，没有就不显示（也不显示“暂时读不到”）
const isOrg = computed(() => page.value?.kind === "org");
const showTimeline = computed(() => !isOrg.value || !!page.value?.timeline.length);
const showLinks = computed(() => !isOrg.value || !!page.value?.links.length || !!page.value?.graph);
const showRelated = computed(() => !isOrg.value || !!page.value?.related?.cards?.length);
// 同靶点页底：底图的线本来没有原件版本号，不算“版本未知”
const skeletonSteps = computed(() => {
  const p = peers.value;
  if (!p) return 0;
  // 和 Atlas 的“版本未知”同一个数法：页头本药的靶点线，加每一行的同靶点药的靶点线和本药的靶点线（每行都带一遍）
  const steps = [...p.own_targets.flatMap((t) => t.steps), ...p.peers.flatMap((r) => [...r.target_steps, ...(r.own_target_steps ?? [])])];
  return steps.filter((s) => s.basis === "底图的线" && !s.has_version).length;
});
const roleRows = computed(() => page.value?.roles?.groups.find((g) => g.role === roleTab.value)?.items ?? []);

async function pick(b: "own" | "about", group: string) {
  busy.value = b;
  try {
    const got = await getObjectPage(ref_.value, b, group);
    blockRef(b).value = got.claims[b] ?? null;
  } finally {
    busy.value = "";
  }
}
async function more(b: "own" | "about") {
  const cur = blockRef(b).value;
  if (!cur?.cursor) return;
  busy.value = b;
  try {
    const got = await getObjectPage(ref_.value, b, cur.group, cur.cursor);
    const next = got.claims[b];
    if (next) blockRef(b).value = { ...next, items: [...cur.items, ...next.items] };
  } finally {
    busy.value = "";
  }
}
// "说到它的" shows the name; the value column only when it says something else (an acceptance's value is often the same drug name).
const base = (n: string | null) => (n ?? "").replace(/（[^（）]*）$/, "");
const sameAsFrom = (row: ObjClaim) => !!row.about_name && (row.text === row.about_name || row.text === base(row.about_name));
</script>

<template>
  <div v-loading="loading" class="obj">
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <template v-if="page">
      <!-- 头部 -->
      <section class="head">
        <el-tag effect="dark" class="kind">{{ page.kind_label }}</el-tag>
        <h2>{{ page.name }}</h2>
        <div class="row">
          <el-tag v-for="f in page.header.flags" :key="f.text" :type="f.tone === 'warn' ? 'warning' : 'info'" effect="plain">{{ f.text }}</el-tag>
        </div>
        <p v-if="page.header.aliases.length" class="muted">别名：{{ page.header.aliases.map((a) => a.text).join("、") }}</p>
        <p v-if="page.header.ids.length" class="muted">
          <span v-for="i in page.header.ids" :key="i.label + i.value" class="idpair">{{ i.label }} {{ i.value }}</span>
        </p>
        <p v-if="page.product" class="muted">国家或地区：{{ page.product.country }}。<router-link to="/object">查别的对象</router-link></p>
        <p v-else-if="page.roles" class="muted">
          {{ roleSentence }}。<router-link to="/object">查别的对象</router-link>
        </p>
        <p v-else class="muted">
          共 {{ (own?.count ?? 0) + (about?.count ?? 0) }} 条说法：记在它名下 {{ own?.count ?? 0 }} 条，别的对象说到它 {{ about?.count ?? 0 }} 条。
          <router-link to="/object">查别的对象</router-link>
        </p>
      </section>

      <!-- 公司页：按角色报数，分角色列（不把几十条角色平铺在说法表里） -->
      <section v-if="page.roles" class="roles">
        <el-radio-group v-model="roleTab" size="small">
          <el-radio-button v-for="g in page.roles.groups" :key="g.role" :value="g.role">{{ g.role }}（{{ g.by_name ? "按名字，" : "" }}{{ g.count }}）</el-radio-button>
        </el-radio-group>
        <el-table :data="roleRows" size="small" max-height="420" style="margin-top: 8px">
          <el-table-column label="是什么" min-width="300">
            <template #default="{ row }"><router-link v-if="row.ref" :to="to(row.ref)">{{ row.text }}</router-link><span v-else>{{ row.text }}</span></template>
          </el-table-column>
          <el-table-column label="出处" min-width="260">
            <template #default="{ row }">
              <el-link v-if="row.source?.url" :href="row.source.url" target="_blank" type="primary">{{ row.source.title || "原件" }}</el-link>
              <span class="muted">　版本 {{ row.version_label }}</span>
            </template>
          </el-table-column>
        </el-table>
        <p class="muted">{{ page.roles.note }}</p>
      </section>

      <!-- 上市产品（T1-06）：整块由《09》产品.档案出，不再列通用的说法表 -->
      <ProductProfile v-if="page.product" :p="page.product" />
      <template v-else>
      <!-- 说法一：记在它名下的 -->
      <h3>记在它名下的说法（{{ own?.count ?? 0 }}）</h3>
      <p v-if="!own?.count" class="muted">没有。</p>
      <template v-else-if="own">
        <el-radio-group :model-value="own.group" size="small" @change="(g: string) => pick('own', g)">
          <el-radio-button v-for="g in own.groups" :key="g.group" :value="g.group">{{ g.label }}（{{ g.count }}）</el-radio-button>
        </el-radio-group>
        <div v-for="c in page.claims.conflicts" :key="c.label" class="conflict">
          <strong>“{{ c.label }}”前后说法不一样，并排放着，没有挑：</strong>
          <div class="sidebyside">
            <div v-for="x in c.items" :key="x.claim_id" class="side">
              <el-tag v-if="x.latest" size="small" type="success">最新</el-tag>
              <el-tag v-if="x.model_judged" size="small" type="warning" effect="dark">模型判的</el-tag>
              <div>{{ x.text }}</div>
              <div class="muted">
                {{ x.method_label }}；原件日期 {{ day(x.source_date ?? x.source?.published_at) }}；采到 {{ day(x.collected_at) }}
                <el-link v-if="x.source?.url" :href="x.source.url" target="_blank" type="primary">{{ short }}</el-link>
                <span v-else-if="x.source_missing">原件暂时读不到</span>
              </div>
            </div>
          </div>
        </div>
        <p v-if="commonOwn" class="muted">出处：{{ short }}《<el-link :href="commonOwn.url ?? undefined" target="_blank" type="primary">{{ commonOwn.title }}</el-link>》，下表每条都出自它。</p>
        <el-table v-loading="busy === 'own'" :data="own.items" size="small" :row-class-name="({ row }: { row: ObjClaim }) => (row.model_judged ? 'model-row' : '')">
          <el-table-column prop="label" label="说的是什么" width="130" />
          <el-table-column label="值" min-width="280">
            <template #default="{ row }"><span class="text" :title="row.hint || undefined">{{ row.text }}</span></template>
          </el-table-column>
          <el-table-column label="出处" :min-width="commonOwn ? 90 : 240">
            <template #default="{ row }">
              <el-link v-if="row.source?.url" :href="row.source.url" target="_blank" type="primary">{{ commonOwn ? short : sourceLabel(row.source) }}</el-link>
              <span v-else-if="row.source_missing" class="muted">原件暂时读不到</span>
              <span v-else class="muted">没有原件（程序或人记的）</span>
            </template>
          </el-table-column>
          <el-table-column label="原件日期" width="105"><template #default="{ row }">{{ day(row.source_date ?? row.source?.published_at) }}</template></el-table-column>
          <el-table-column label="采到日期" width="105"><template #default="{ row }">{{ day(row.collected_at) }}</template></el-table-column>
          <el-table-column label="怎么来的" width="120">
            <template #default="{ row }">
              <el-tag v-if="row.model_judged" type="warning" effect="dark" size="small">模型判的</el-tag>
              <span v-else>{{ row.method_label }}</span>
              <el-tooltip v-if="row.parse_gate_note" :content="row.parse_gate_note" placement="top"><el-tag size="small" type="warning" effect="plain">解析未过门</el-tag></el-tooltip>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="own.cursor" class="row" style="margin-top: 8px"><el-button :loading="busy === 'own'" size="small" @click="more('own')">再看 20 条</el-button></div>
      </template>
      <!-- 公司页没有"名下"说法时，前后不一样的块也不会有 -->

      <!-- 说法二：别的对象说到它的 -->
      <h3>别的对象说到它的说法（{{ about?.count ?? 0 }}）</h3>
      <p v-if="!about?.count" class="muted">没有。</p>
      <template v-else-if="about">
        <el-radio-group :model-value="about.group" size="small" @change="(g: string) => pick('about', g)">
          <el-radio-button v-for="g in about.groups" :key="g.group" :value="g.group">来自{{ g.label }}（{{ g.count }}）</el-radio-button>
        </el-radio-group>
        <p v-if="commonAbout" class="muted">出处：{{ short }}《<el-link :href="commonAbout.url ?? undefined" target="_blank" type="primary">{{ commonAbout.title }}</el-link>》，下表每条都出自它。</p>
        <el-table v-loading="busy === 'about'" :data="about.items" size="small">
          <el-table-column label="来自" min-width="260">
            <template #default="{ row }">
              <router-link v-if="row.about_ref" :to="to(row.about_ref)">{{ row.about_name }}</router-link>
            </template>
          </el-table-column>
          <el-table-column prop="label" label="说的是什么" width="120" />
          <el-table-column label="值" min-width="200">
            <template #default="{ row }"><span v-if="sameAsFrom(row)" class="muted">同左</span><span v-else-if="!row.text" class="muted">—</span><span v-else class="text" :title="row.hint || undefined">{{ row.text }}</span></template>
          </el-table-column>
          <el-table-column label="出处" :min-width="commonAbout ? 90 : 220">
            <template #default="{ row }">
              <el-link v-if="row.source?.url" :href="row.source.url" target="_blank" type="primary">{{ commonAbout ? short : sourceLabel(row.source) }}</el-link>
              <span v-else-if="row.source_missing" class="muted">原件暂时读不到</span>
              <span v-else class="muted">没有原件（程序或人记的）</span>
            </template>
          </el-table-column>
          <el-table-column label="原件日期" width="105"><template #default="{ row }">{{ day(row.source_date ?? row.source?.published_at) }}</template></el-table-column>
          <el-table-column label="采到日期" width="105"><template #default="{ row }">{{ day(row.collected_at) }}</template></el-table-column>
          <el-table-column label="怎么来的" width="120">
            <template #default="{ row }">
              <el-tag v-if="row.model_judged" type="warning" effect="dark" size="small">模型判的</el-tag>
              <span v-else>{{ row.method_label }}</span>
              <el-tooltip v-if="row.parse_gate_note" :content="row.parse_gate_note" placement="top"><el-tag size="small" type="warning" effect="plain">解析未过门</el-tag></el-tooltip>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="about.cursor" class="row" style="margin-top: 8px"><el-button :loading="busy === 'about'" size="small" @click="more('about')">再看 20 条</el-button></div>
      </template>

      </template>

      <!-- 药页：上市产品（《09》成分.产品列表） -->
      <template v-if="page.products">
        <h3>上市产品（{{ page.products.total?.["产品（批准文号）"] ?? 0 }}）</h3>
        <p class="muted">
          <el-tag size="small" :type="page.products.status?.text === '正常' ? 'success' : 'warning'">{{ page.products.status?.text }}</el-tag>
          {{ page.products.status?.note }}
        </p>
        <p class="muted">口径：{{ page.products.statement }}</p>
        <el-table v-if="page.products.rows.length" :data="page.products.rows" size="small">
          <el-table-column label="产品" min-width="200">
            <template #default="{ row }"><router-link :to="`/object/${encodeURIComponent(row.ref)}`">{{ row.name }}</router-link><span v-if="row.combo" class="muted">（复方）</span></template>
          </el-table-column>
          <el-table-column prop="approval_no" label="批准文号" width="160" />
          <el-table-column prop="origin" label="来路" width="110" />
          <el-table-column prop="dosage_form" label="剂型" width="80" />
          <el-table-column prop="strength" label="规格" width="140" />
          <el-table-column label="上市许可持有人" min-width="170"><template #default="{ row }">{{ row.holders.join("、") || "原件没写" }}</template></el-table-column>
          <el-table-column label="生产企业" min-width="170"><template #default="{ row }">{{ row.manufacturers.join("、") || "原件没写" }}</template></el-table-column>
          <el-table-column label="出处" width="110">
            <template #default="{ row }"><el-link v-if="row.source?.url" :href="row.source.url" target="_blank" type="primary">原件</el-link></template>
          </el-table-column>
        </el-table>
        <div v-for="c in page.products.clues" :key="c.ref" class="linkrow">
          <el-tag size="small" type="info" effect="plain">线索：可能相关，待核对 · {{ c.origin }}</el-tag>
          <router-link :to="`/object/${encodeURIComponent(c.ref)}`">{{ c.text }}</router-link>
        </div>
        <p class="muted">合计：剂型 {{ page.products.total?.["剂型"] }} 种；持有人 {{ page.products.total?.["上市许可持有人"] }} 家；生产企业 {{ page.products.total?.["生产企业"] }} 家（按原件写的名字数，公司未认准）。</p>
      </template>

      <!-- 时间线 -->
      <template v-if="showTimeline">
      <h3>时间线（{{ page.timeline.length }}）</h3>
      <p v-if="!page.timeline.length" class="muted">没有带日期的记录。</p>
      <el-timeline v-else>
        <el-timeline-item v-for="t in timeline" :key="t.claim_id + t.date" :timestamp="t.date" placement="top">
          {{ t.text }}
          <div v-if="t.sub" class="muted">{{ t.sub }}</div>
          <el-link v-if="t.source?.url" :href="t.source.url" target="_blank" type="primary" style="margin-left: 8px">{{ sourceLabel(t.source) }}</el-link>
        </el-timeline-item>
      </el-timeline>
      <el-button v-if="page.timeline.length > TIMELINE_SHOWN" size="small" @click="allTimeline = !allTimeline">
        {{ allTimeline ? "收起" : `展开全部 ${page.timeline.length} 条` }}
      </el-button>
      </template>

      <!-- 同靶点（药页，线索）：每行写出处是底图的线还是我们采到的原件，给可点的原件；不露内部编号和公开库编号 -->
      <template v-if="page.kind === 'drug'">
        <h3>同靶点（{{ peers?.peer_count ?? 0 }}）<el-tag size="small" type="info" effect="plain" style="margin-left: 6px">线索：可能相关，待核对</el-tag></h3>
        <p v-if="peersError" class="muted">{{ peersError }}</p>
        <template v-else-if="peers">
          <p class="muted">
            来自底图 {{ peers.graph?.skeleton }}（{{ day(peers.graph?.built_at) }} 建的图）。
            本药的靶点：<span v-for="(t, ti) in peers.own_targets" :key="ti">{{ t.gene }}（<span v-for="(s, si) in t.steps" :key="si">{{ s.basis }}，{{ s.tier }}<template
              v-for="(u, ui) in stepLinks(s)" :key="ui">，<a :href="u" target="_blank" rel="noopener">原件</a></template></span>）</span>。
            这是同一靶点上的别的药，只说明值得接着看，不是受影响名单。
          </p>
          <p class="muted">期别和试验数只算我们库里已认上这个药的试验，不是全球总数。</p>
          <p v-for="n in peers.not_connected" :key="n.name" class="muted">还没接上：{{ plainName(n.name) }}（还没有这类说法）</p>
          <el-table :data="peers.peers" size="small">
            <el-table-column label="" width="62"><template #default="{ row }"><el-tag size="small" type="info" effect="plain">{{ row.nature }}</el-tag></template></el-table-column>
            <el-table-column prop="gene" label="靶点" width="90" />
            <el-table-column prop="peer" label="同靶点的药" width="150" />
            <el-table-column label="库里试验最高到哪期" width="130"><template #default="{ row }">{{ PHASE_ZH[row.max_phase] ?? row.max_phase ?? "—" }}</template></el-table-column>
            <el-table-column prop="trial_count" label="库里认上的试验数" width="120" />
            <el-table-column label="申办方" min-width="150"><template #default="{ row }">{{ row.sponsors.slice(0, 3).join("、") || "—" }}</template></el-table-column>
            <el-table-column label="出处：底图的线" min-width="230">
              <template #default="{ row }">
                <div v-for="(s, si) in row.target_steps" :key="si" class="muted">
                  {{ s.basis }}（{{ s.tier }}{{ s.source_dbs?.length ? "，" + s.source_dbs.map((d: string) => DB_ZH[d] ?? d).join("、") : "" }}）<template
                    v-for="(u, ui) in stepLinks(s)" :key="ui"> <a :href="u" target="_blank" rel="noopener">原件</a></template>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="出处：我们的原件" min-width="230">
              <template #default="{ row }">
                <div v-for="(t, ti) in row.trials.slice(0, 3)" :key="ti" class="muted">
                  <router-link :to="`/object/${encodeURIComponent('trial:nct:' + t.nct)}`">{{ t.nct }}</router-link>（{{ t.steps[0]?.basis }}，{{ t.steps[0]?.tier }}）<a
                    v-if="t.steps[0]?.original_url" :href="t.steps[0].original_url" target="_blank" rel="noopener">原件</a>
                </div>
                <span v-if="!row.trials.length" class="muted">库里还没有它的试验</span>
              </template>
            </el-table-column>
          </el-table>
          <p class="muted">
            共 {{ peers.peer_count }} 个同靶点的药；其中 {{ skeletonSteps }} 条出处是底图的线（底图的线本来没有原件版本号）<template
              v-if="peers.version_unknown > skeletonSteps">，另有 {{ peers.version_unknown - skeletonSteps }} 条版本未知</template>。
          </p>
        </template>
      </template>

      <!-- 它连着谁 -->
      <template v-if="showLinks">
      <h3>它连着谁</h3>
      <p v-if="!page.links.length && !page.graph" class="muted">还没有相连的对象。</p>
      <div v-for="l in page.links" :key="l.kind" class="linkrow">
        <strong>{{ l.label }}（{{ l.total }}）</strong>
        <span v-for="i in l.items" :key="i.ref" class="chip"><router-link :to="to(i.ref)">{{ i.name }}</router-link></span>
        <span v-if="l.total > l.items.length" class="muted">…另有 {{ l.total - l.items.length }} 个</span>
      </div>
      <div v-if="page.graph" class="linkrow">
        <strong>{{ page.graph.from }}</strong>
        <span v-if="page.graph.targets.length">靶点：{{ page.graph.targets.join("、") }}</span>
        <span v-if="page.graph.diseases.length">相连的疾病：{{ page.graph.diseases.join("、") }}</span>
      </div>
      </template>

      <!-- 相关的卡和清单 -->
      <template v-if="showRelated">
      <h3>相关的卡和清单</h3>
      <p v-if="!page.related || page.related.cards === null" class="muted">还没接上。</p>
      <template v-else>
        <p v-if="!page.related.cards.length" class="muted">还没有出过卡。</p>
        <div v-for="c in page.related.cards" :key="c.id" class="linkrow">
          <router-link :to="c.week ? `/brief/${c.week}` : '/brief'">{{ c.title }}</router-link>
          <span class="muted">{{ c.kind }}，{{ c.day }}</span>
        </div>
        <p v-if="page.related.weeks?.length" class="muted">出现在这几周的周简报：{{ page.related.weeks.join("、") }}</p>
        <p class="muted">{{ page.related.overdue ? "它现在在“到期没有动静”的清单里。" : "它不在“到期没有动静”的清单里。" }}</p>
      </template>
      </template>

      <!-- 还没对上的 -->
      <h3>还没对上的</h3>
      <p v-if="!page.unmatched.length" class="muted">没有。</p>
      <div v-for="(u, k) in page.unmatched" :key="k" class="linkrow">
        <el-tag size="small" type="warning" effect="plain">{{ u.kind }}</el-tag>
        <router-link v-if="u.ref" :to="to(u.ref)">{{ u.text }}</router-link>
        <span v-else>{{ u.text }}</span>
      </div>
    </template>
  </div>
</template>

<style>
/* links in the site's deep green, not the browser's blue underline */
.obj a {
  color: #1b6958;
  text-decoration: none;
}
.obj a:hover {
  text-decoration: underline;
}
.obj .el-table .cell {
  word-break: break-word;
}
.obj .el-table .model-row {
  background: #fff4e0;
}
</style>

<style scoped>
.head h2 {
  display: inline-block;
  margin: 6px 0;
}
.kind {
  margin-right: 8px;
}
.idpair {
  margin-right: 16px;
}
.conflict {
  margin: 12px 0;
  padding: 10px 14px;
  background: #fff8e6;
  border: 1px solid #f0d9a0;
  border-radius: 6px;
}
.sidebyside {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 8px;
}
.side {
  flex: 1 1 280px;
  padding: 8px 10px;
  background: #fff;
  border: 1px solid #e5e5e5;
  border-radius: 4px;
}
.linkrow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  margin: 6px 0;
}
.chip {
  padding: 1px 8px;
  background: #e9f2ef;
  border-radius: 10px;
}
</style>
