<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  getInventory,
  getInventoryCategory,
  getInventoryLedger,
  getInventoryRows,
  getInventoryValue,
  type InvCategoryPage,
  type InvColumn,
  type InvHome,
  type InvLedger,
  type InvSample,
  type InvTable,
} from "../api";

// Every word and every number on this page comes from the API (catalog.json, fields.json and the databases). Nothing is typed in
// here except the two sentences for "could not be read".
const UNREADABLE = "暂时读不到";
const REFRESH_MS = 30_000;

const route = useRoute();
const router = useRouter();
const home = ref<InvHome | null>(null);
const page = ref<InvCategoryPage | null>(null);
const failed = ref(false);
const ledger = ref<InvLedger | null>(null);
const ledgerOpen = ref<number | null>(null);
const openSample = ref<number | null>(null);
let timer: number | undefined;

const categoryId = computed(() => (route.params.id as string | undefined) ?? "");
const ui = computed(
  () => (categoryId.value ? page.value?.ui : home.value?.ui) ?? ({} as Record<string, string>),
);

async function load() {
  try {
    if (categoryId.value) page.value = await getInventoryCategory(categoryId.value);
    else {
      home.value = await getInventory();
      getInventoryLedger()
        .then((got) => (ledger.value = got))
        .catch(() => undefined); // the card is extra: without it the page is the same as before
    }
    failed.value = false;
  } catch {
    failed.value = true; // keep what is on the screen: the last numbers stay, with the time they were read
  }
}

function start() {
  window.clearInterval(timer);
  home.value = categoryId.value ? null : home.value;
  page.value = categoryId.value ? null : page.value;
  openSample.value = null;
  void load();
  timer = window.setInterval(load, REFRESH_MS);
}
onMounted(start);
watch(categoryId, start);
onBeforeUnmount(() => window.clearInterval(timer));

const idx = (n: number) => (n < 9 ? "0" : "") + (n + 1);
const dot = (kind: string, _collecting: boolean) => kind; // the status itself says 在跑; a daily re-read of a complete one stays 采完
const label = (s: { text: string }, _collecting: boolean) => s.text;
const where = (c: InvColumn) => (c.as_of ? ui.value.as_of?.replace("{t}", c.as_of) : "");

// ---- the table window (R11): read only, 50 to a page, paged by cursor ----------------------------------------------

const win = ref<{ column: InvColumn } | null>(null);
const sheet = ref<InvTable | null>(null);
const sheetBusy = ref(false);
const rawNames = ref(false);
const stack = ref<(string | null)[]>([null]); // the cursor that opens each page we have been on; the last one is the page shown
const full = ref<{ title: string; text: string } | null>(null);

async function showSheet(start: number) {
  if (!win.value || !page.value) return;
  sheetBusy.value = true;
  try {
    sheet.value = await getInventoryRows(
      page.value.id,
      win.value.column.id,
      stack.value[stack.value.length - 1],
      start,
    );
  } catch {
    sheet.value = null;
  } finally {
    sheetBusy.value = false;
  }
}
function openTable(column: InvColumn) {
  win.value = { column };
  sheet.value = null;
  stack.value = [null];
  void showSheet(0);
}
function closeTable() {
  win.value = null;
  sheet.value = null;
  full.value = null;
}
function nextPage() {
  if (!sheet.value?.cursor) return;
  stack.value.push(sheet.value.cursor);
  void showSheet(sheet.value.to);
}
function prevPage() {
  if (stack.value.length < 2 || !sheet.value) return;
  stack.value.pop();
  void showSheet(Math.max(0, sheet.value.from - 1 - 50));
}
async function openFull(rowVersion: string | null, key: string | null, title: string, shown: string) {
  if (!rowVersion || !key || !page.value || !win.value) return;
  full.value = { title, text: shown };
  try {
    full.value = {
      title,
      text: (await getInventoryValue(page.value.id, win.value.column.id, rowVersion, key)).text,
    };
  } catch {
    full.value = { title, text: UNREADABLE };
  }
}
const totalLine = computed(() => {
  const s = sheet.value;
  if (!s || !s.rows.length) return "";
  return (ui.value.table_total ?? "")
    .replace("{total}", s.total == null ? UNREADABLE : s.total.toLocaleString("en-US"))
    .replace("{from}", String(s.from))
    .replace("{to}", String(s.to));
});

const sample = (i: number) => (openSample.value = openSample.value === i ? null : i);
const sampleOf = (s: InvSample) => s;
</script>

<template>
  <div class="inv">
    <p v-if="failed && !home && !page" class="muted pad">{{ UNREADABLE }}，稍后刷新</p>

    <!-- overview -->
    <template v-if="!categoryId && home">
      <div class="bleed hero">
        <div class="inner">
          <div class="hero-grid">
            <div>
              <div class="eyebrow">{{ home.ui.eyebrow }}</div>
              <h1>{{ home.ui.headline }}</h1>
              <p class="lead">{{ home.intro }}</p>
              <p v-if="home.plain" class="plain">{{ home.plain }}</p>
            </div>
            <div class="total">
              <div class="cap">{{ home.ui.total_caption }}</div>
              <div>
                <span class="num big">{{ home.total }}</span
                ><span v-if="home.total !== home.ui.total_none" class="unit">{{ home.ui.total_unit }}</span>
              </div>
              <span class="live"
                ><i class="dot"></i>{{ home.ui.live_badge }} ·
                <template v-if="home.read_at">{{ home.ui.updated_at }} {{ home.read_at }}</template
                ><template v-else>{{ UNREADABLE }}</template></span
              >
            </div>
          </div>
          <div class="facts">
            <div v-for="f in home.facts" :key="f.label">
              <div class="k">{{ f.label }}</div>
              <div class="num v">{{ f.value }}</div>
            </div>
            <div>
              <div class="k">{{ home.ui.total_recon }}</div>
              <div class="num v">{{ home.reconciled_at ?? UNREADABLE }}</div>
            </div>
          </div>
        </div>
      </div>

      <section v-if="ledger?.ok && ledger.columns?.length" class="ledger-card" aria-label="采集资产总账">
        <div class="sec-h">
          <h2>采集资产总账</h2>
          <div class="hint">每天北京 06:30 自动生成 · 这一份生成于 {{ ledger.generated_at }} · 点一列看细项</div>
        </div>
        <div class="lc-grid">
          <button
            v-for="(c, i) in ledger.columns"
            :key="c.title"
            class="lc-col"
            :class="{ hot: c.red.length, open: ledgerOpen === i }"
            @click="ledgerOpen = ledgerOpen === i ? null : i"
          >
            <div class="lc-t">{{ c.title }}</div>
            <div class="lc-big"><span class="num">{{ c.big }}</span><span class="lc-u">{{ c.unit }}</span></div>
            <ul class="lc-lines">
              <li v-for="(l, j) in ledgerOpen === i ? c.lines : c.lines.slice(0, 2)" :key="j">{{ l }}</li>
              <li v-if="ledgerOpen !== i && c.lines.length > 2" class="more">另 {{ c.lines.length - 2 }} 行</li>
            </ul>
          </button>
        </div>
        <div v-if="ledger.red?.length" class="lc-red">
          <div class="lc-red-h"><i class="dot red"></i>红灯 {{ ledger.red.length }} 条</div>
          <ul>
            <li v-for="(r, i) in ledger.red" :key="i">{{ r }}</li>
          </ul>
        </div>
      </section>

      <div class="bleed ticker">
        <div class="inner">
          <div class="tag"><i class="dot amber"></i>{{ home.ui.ticker_tag }}</div>
          <ul>
            <li v-for="(t, i) in home.ticker" :key="i">
              <span>{{ t.arrived }}</span
              >{{ t.title }}
            </li>
            <li v-if="!home.ticker.length">{{ home.ui.empty }}</li>
          </ul>
        </div>
      </div>

      <section>
        <div class="sec-h">
          <h2>{{ home.ui.by_category }}</h2>
          <div class="hint">{{ home.ui.by_category_hint }}</div>
        </div>
        <div class="ledger">
          <button
            v-for="(c, i) in home.categories"
            :key="c.id"
            class="rowbtn"
            :class="{ off: c.status.kind === 'none' && !c.collecting }"
            @click="router.push(`/inventory/${c.id}`)"
          >
            <span class="idx">{{ idx(i) }}</span>
            <span
              ><div class="nm">{{ c.name }}</div>
              <div class="wt">{{ c.what }}</div></span
            >
            <span class="mid">
              <div class="bar"><i :style="{ width: c.share + '%' }"></i></div>
              <div class="st" :class="dot(c.status.kind, c.collecting)">
                <b></b>{{ label(c.status, c.collecting) }}　·　{{ c.span }}
                <template v-if="c.stuck">　·　{{ c.stuck }} 个栏目卡住</template>
                <template v-if="c.unqueued">　·　{{ c.unqueued }} 个栏目没排上</template>
              </div>
            </span>
            <span class="cnt"
              ><div class="num n" :style="c.count.length > 14 ? { fontSize: '16px', lineHeight: '1.6' } : undefined">{{ c.count }}</div>
              <div class="sub">{{ c.fresh }}</div></span
            >
            <span class="arrow" aria-hidden="true">→</span>
          </button>
        </div>
      </section>

      <section>
        <div class="sec-h">
          <h2>{{ home.provenance.title }}</h2>
          <div class="hint">{{ home.provenance.hint }}</div>
        </div>
        <div class="trail">
          <div v-for="p in home.provenance.items" :key="p.name">
            <div class="r">{{ p.mark }}</div>
            <h3>{{ p.name }}</h3>
            <p>{{ p.what }}</p>
          </div>
        </div>
      </section>
      <footer>{{ home.ui.footer }}</footer>
    </template>

    <!-- one category -->
    <template v-if="categoryId && page">
      <div class="bleed dhead">
        <div class="inner">
          <button class="back" @click="router.push('/inventory')">{{ page.ui.back }}</button>
          <h1>{{ page.name }}</h1>
          <p>{{ page.what }}</p>
          <div class="facts">
            <div>
              <div class="k">{{ page.ui.count }}</div>
              <div class="num v">{{ page.count }}</div>
            </div>
            <div>
              <div class="k">{{ page.ui.span }}</div>
              <div class="v small">{{ page.span }}</div>
            </div>
            <div>
              <div class="k">{{ page.ui.status }}</div>
              <div class="v small">{{ label(page.status, page.collecting) }}</div>
            </div>
            <div>
              <div class="k">{{ page.ui.source }}</div>
              <div class="v tiny">
                <template v-for="(s, i) in page.sources" :key="s.name"
                  ><a :href="s.url" target="_blank" rel="noopener noreferrer">{{ s.name }}</a
                  ><template v-if="i < page.sources.length - 1">；</template></template
                ><template v-if="!page.sources.length">{{ page.source }}</template>
              </div>
            </div>
          </div>
        </div>
      </div>

      <section>
        <div class="sec-h">
          <h2>{{ page.ui.columns_title }}</h2>
          <div v-if="page.reconciled_at" class="hint">
            {{ page.ui.reconciled_on }} {{ page.reconciled_at }}
          </div>
        </div>
        <div class="tbl cols">
          <div class="tr h">
            <div>{{ page.ui.col_name }}</div>
            <div class="right">{{ page.ui.count }}</div>
            <div>{{ page.ui.span }}</div>
            <div>{{ page.ui.col_fresh }}</div>
            <div>{{ page.ui.col_state }}</div>
          </div>
          <div v-for="c in page.columns" :key="c.id" class="tr">
            <div>
              <div class="t">
                {{ c.name }}
                <a v-if="c.url" class="site" :href="c.url" target="_blank" rel="noopener noreferrer">{{
                  page.ui.official_site
                }}</a>
                <button v-if="c.table" class="view" @click="openTable(c)">{{ page.ui.view_table }}</button>
              </div>
              <div v-if="c.note" class="s">{{ c.note }}</div>
              <div v-if="c.site_note" class="s">{{ c.site_note }}</div>
            </div>
            <div class="right">
              <div class="num cnum" :class="{ off: c.status.kind === 'none' || (c.collecting && !c.table) }">{{ c.count }}</div>
              <div v-if="where(c)" class="s">{{ where(c) }}</div>
            </div>
            <div>{{ c.span }}</div>
            <div>{{ c.fresh }}</div>
            <div class="stcell" :class="dot(c.status.kind, c.collecting)">
              <b></b>{{ label(c.status, c.collecting) }}
            </div>
          </div>
        </div>
      </section>

      <section>
        <div class="sec-h">
          <h2>{{ page.ui.fields_title }}</h2>
          <div v-if="page.fields.rows.length" class="hint">{{ page.ui.fields_hint }}</div>
        </div>
        <div v-if="page.fields.rows.length" class="tbl flds">
          <div class="tr h">
            <div>{{ page.ui.field_name }}</div>
            <div>{{ page.ui.field_use }}</div>
            <div>{{ page.ui.field_example }}</div>
            <div>{{ page.ui.field_where }}</div>
          </div>
          <div v-for="f in page.fields.rows" :key="f.name" class="tr">
            <div class="t">{{ f.name }}</div>
            <div>{{ f.use }}</div>
            <div>
              <span v-if="f.example" class="eg">{{ f.example }}</span>
            </div>
            <div class="where">{{ f.where }}</div>
          </div>
        </div>
        <div v-if="page.fields.note" class="note">{{ page.fields.note }}</div>
      </section>

      <section>
        <div class="sec-h">
          <h2>{{ page.ui.samples_title }}</h2>
          <div class="hint">{{ page.ui.samples_hint }}</div>
        </div>
        <div class="smp">
          <template v-for="(s, i) in page.samples" :key="i">
            <button @click="sample(i)">
              <span class="d">{{ s.arrived || "—" }}</span
              ><span class="ti">{{ s.title }}</span
              ><span class="c">{{ s.column }} · {{ s.date_label || page.ui.sample_official }} {{ s.dated }}</span>
            </button>
            <div v-if="openSample === i" class="smp-open">
              <div v-if="sampleOf(s).url">
                <span class="k">{{ page.ui.sample_url }}</span>
                <a :href="sampleOf(s).url!" target="_blank" rel="noopener noreferrer">{{ s.url }}</a>
                <span v-if="s.url_is_page" class="muted"> {{ page.ui.table_no_item_url }}</span>
              </div>
              <div v-if="s.arrived">
                <span class="k">{{ page.ui.table_arrived }}</span
                >{{ s.arrived }}
              </div>
              <div v-if="s.body">
                <span class="k">{{ page.ui.sample_body }}</span
                >{{ s.body }}
              </div>
              <div v-if="s.attachments.length">
                <span class="k">{{ page.ui.sample_attachments }}</span
                >{{ s.attachments.join("、") }}
              </div>
            </div>
          </template>
          <div v-if="!page.samples.length" class="empty">{{ page.no_samples }}</div>
        </div>
      </section>
      <footer>{{ page.ui.footer }}</footer>

      <!-- the table window: read only; the only controls are close, the toggle, previous and next -->
      <el-dialog
        :model-value="!!win"
        :title="win?.column.name"
        width="min(1200px, 96vw)"
        top="4vh"
        append-to-body
        class="inv-dialog sheet-dialog"
        @close="closeTable"
      >
        <div class="sheet-bar">
          <label class="raw"
            ><el-switch v-model="rawNames" size="small" /> {{ page.ui.table_raw_toggle }}</label
          >
          <span class="muted">{{ sheet?.note ?? page.ui.table_note }}</span>
        </div>
        <p v-if="sheet?.unreadable || (!sheet && !sheetBusy)" class="muted pad">{{ UNREADABLE }}</p>
        <div v-else-if="sheet" class="sheet-wrap" v-loading="sheetBusy">
          <table class="sheet">
            <thead>
              <tr>
                <th class="nn">{{ page.ui.table_n }}</th>
                <th v-if="sheet.dates !== false" class="dd">{{ page.ui.table_arrived }}</th>
                <th v-if="sheet.dates !== false" class="dd">
                  {{ sheet.date_label || page.ui.sample_official }}
                </th>
                <th v-for="h in sheet.headers" :key="h.name">
                  <el-tooltip :content="h.use" placement="top" :disabled="!h.use"
                    ><span class="hd">{{ h.name }}</span></el-tooltip
                  >
                  <div v-if="rawNames && h.raw" class="raw-key">{{ h.raw }}</div>
                </th>
                <th class="oo">{{ page.ui.table_original }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in sheet.rows" :key="r.n">
                <td class="nn">{{ r.n }}</td>
                <td v-if="sheet.dates !== false" class="dd">{{ r.arrived || "—" }}</td>
                <td v-if="sheet.dates !== false" class="dd">{{ r.dated }}</td>
                <td v-for="(c, i) in r.cells" :key="i">
                  <span
                    class="cell"
                    :class="{ clip: c.long }"
                    :title="c.long ? page.ui.table_open_full : ''"
                    @click="c.long && openFull(r.version, c.key, sheet.headers[i].name, c.text)"
                    >{{ c.text }}<template v-if="c.long">…</template></span
                  >
                </td>
                <td class="oo">
                  <a v-if="r.url" :href="r.url" target="_blank" rel="noopener noreferrer">{{
                    r.url_is_page ? page.ui.table_source_page : page.ui.table_original
                  }}</a>
                  <div v-if="r.url_is_page" class="muted">{{ page.ui.table_no_item_url }}</div>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-if="!sheet.rows.length" class="empty">{{ sheet.no_rows }}</div>
        </div>
        <div class="sheet-foot">
          <span>{{ totalLine }}</span>
          <span>
            <el-button size="small" :disabled="stack.length < 2 || sheetBusy" @click="prevPage">{{
              page.ui.table_prev
            }}</el-button>
            <el-button size="small" :disabled="!sheet?.has_more || sheetBusy" @click="nextPage">{{
              page.ui.table_next
            }}</el-button>
          </span>
        </div>
      </el-dialog>
      <el-dialog
        :model-value="!!full"
        :title="full?.title"
        width="min(720px, 94vw)"
        append-to-body
        @close="full = null"
      >
        <pre class="text">{{ full?.text }}</pre>
      </el-dialog>
    </template>
  </div>
</template>

<style scoped>
.ledger-card {
  margin-top: 28px;
}
.lc-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 1000px) {
  .lc-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 560px) {
  .lc-grid {
    grid-template-columns: 1fr;
  }
}
.lc-col {
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  align-items: stretch;
  text-align: left;
  font: inherit;
  color: var(--body);
  background: #fff;
  border: 1px solid var(--line);
  border-top: 3px solid var(--green);
  border-radius: 6px;
  padding: 12px 14px;
  cursor: pointer;
  min-width: 0;
}
.lc-col.hot {
  border-top-color: #b3261e;
}
.lc-col.open {
  grid-column: span 2;
}
@media (max-width: 560px) {
  .lc-col.open {
    grid-column: auto;
  }
}
.lc-t {
  font-size: 13px;
  color: var(--muted);
}
.lc-big .num {
  font-size: 26px;
  color: var(--ink);
}
.lc-u {
  font-size: 12px;
  color: var(--muted);
  margin-left: 4px;
}
.lc-lines {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
  font-size: 12.5px;
  line-height: 1.55;
}
.lc-lines li {
  margin: 3px 0;
  overflow-wrap: anywhere;
}
.lc-lines .more {
  color: var(--faint);
}
.lc-red {
  margin-top: 12px;
  border: 1px solid #efc7c3;
  background: #fdf3f2;
  border-radius: 6px;
  padding: 10px 14px;
  font-size: 13px;
}
.lc-red-h {
  font-weight: 600;
  color: #8c1d16;
}
.lc-red ul {
  margin: 6px 0 0;
  padding-left: 18px;
  columns: 2;
  column-gap: 28px;
}
@media (max-width: 760px) {
  .lc-red ul {
    columns: 1;
  }
}
.dot.red {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #b3261e;
  margin-right: 6px;
}
.inv {
  --deep: #0e342d;
  --deep2: #113e36;
  --green: #1b6958;
  --green-soft: #dfece6;
  --ink: #16302a;
  --body: #2c4640;
  --muted: #587068;
  --faint: #8a9c95;
  --paper: #fbfcfa;
  --line: #d6dfd9;
  --line2: #e6ece8;
  --amber: #b4701a;
  --amber-soft: #f6ead6;
  --serif: "Songti SC", "STSong", "SimSun", "Noto Serif SC", serif;
  color: var(--body);
  line-height: 1.65;
}
.pad {
  padding: 24px 0;
}
.bleed {
  width: 100vw;
  margin-left: calc(50% - 50vw);
}
.inner {
  max-width: 1152px;
  margin: 0 auto;
  padding: 0 24px;
}
.num {
  font-family: var(--serif);
  font-variant-numeric: tabular-nums;
  font-weight: 700;
}
/* first screen: pulled up to the header, full width */
.hero,
.dhead {
  background: var(--deep);
  color: #eaf3ef;
  margin-top: -24px;
}
.hero .inner {
  padding-top: 52px;
}
.dhead .inner {
  padding-top: 28px;
}
.eyebrow {
  font-size: 13px;
  letter-spacing: 0.32em;
  color: #9fc4b7;
}
.hero h1 {
  font-family: var(--serif);
  font-size: 44px;
  line-height: 1.2;
  margin: 14px 0;
  color: #fff;
  letter-spacing: 0.04em;
}
.lead {
  max-width: 640px;
  margin: 0;
  color: #c4dad2;
}
.plain {
  max-width: 640px;
  margin: 14px 0 0;
  font-size: 17px;
  font-weight: 600;
  color: #fff;
}
.hero-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: 48px;
  align-items: end;
}
.total {
  justify-self: end;
  text-align: right;
}
.cap {
  font-size: 14px;
  color: #9fc4b7;
  letter-spacing: 0.12em;
}
.big {
  font-size: 96px;
  line-height: 1;
  color: #fff;
}
.unit {
  font-family: var(--serif);
  font-size: 24px;
  color: #e9c98a;
  margin-left: 10px;
}
.live {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: #d7e7e0;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 999px;
  padding: 5px 14px 5px 12px;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #e9c98a;
  animation: pulse 2s infinite;
}
.dot.amber {
  background: var(--amber);
}
@keyframes pulse {
  70% {
    box-shadow: 0 0 0 9px rgba(233, 201, 138, 0);
  }
  0% {
    box-shadow: 0 0 0 0 rgba(233, 201, 138, 0.7);
  }
}
.facts {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin-top: 44px;
  border-top: 1px solid rgba(255, 255, 255, 0.16);
}
.facts > div {
  padding: 18px 0 22px 22px;
  border-right: 1px solid rgba(255, 255, 255, 0.12);
}
.facts > div:first-child {
  padding-left: 0;
}
.facts > div:last-child {
  border-right: 0;
}
.facts .k {
  font-size: 13px;
  color: #9fc4b7;
  letter-spacing: 0.08em;
}
.facts .v {
  font-size: 28px;
  color: #fff;
  line-height: 1.3;
}
.facts .v.small {
  font-family: inherit;
  font-weight: 400;
  font-size: 20px;
  line-height: 2;
}
.facts .v.tiny {
  font-family: inherit;
  font-weight: 400;
  font-size: 14px;
  padding-top: 8px;
}
.facts a {
  color: #bfe0d3;
}
.ticker {
  background: var(--paper);
  border-bottom: 1px solid var(--line);
}
.ticker .inner {
  display: flex;
  gap: 28px;
  align-items: center;
  padding-top: 14px;
  padding-bottom: 14px;
  overflow: hidden;
}
.ticker .tag {
  flex: none;
  font-size: 13px;
  color: var(--amber);
  letter-spacing: 0.14em;
  display: flex;
  align-items: center;
  gap: 8px;
}
.ticker ul {
  display: flex;
  gap: 36px;
  list-style: none;
  margin: 0;
  padding: 0;
  white-space: nowrap;
  min-width: 0;
  overflow: hidden;
}
.ticker li {
  font-size: 14px;
}
.ticker li span {
  color: var(--faint);
  margin-right: 10px;
}
section {
  padding: 44px 0 8px;
}
.sec-h {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 8px;
}
.sec-h h2 {
  font-family: var(--serif);
  font-size: 26px;
  color: var(--ink);
  margin: 0;
  letter-spacing: 0.06em;
}
.hint {
  font-size: 14px;
  color: var(--muted);
}
.ledger {
  border-top: 2px solid var(--ink);
}
.rowbtn {
  display: grid;
  grid-template-columns: 64px minmax(0, 1.5fr) minmax(0, 1fr) 240px 28px;
  gap: 24px;
  align-items: center;
  width: 100%;
  text-align: left;
  background: none;
  border: 0;
  border-bottom: 1px solid var(--line);
  padding: 22px 8px 22px 0;
  cursor: pointer;
}
.rowbtn:hover {
  background: #e9efe9;
}
.rowbtn .idx {
  font-family: var(--serif);
  font-size: 22px;
  color: var(--faint);
  padding-left: 8px;
}
.nm {
  font-family: var(--serif);
  font-size: 22px;
  color: var(--ink);
  font-weight: 700;
}
.wt {
  font-size: 14px;
  color: var(--muted);
  margin-top: 4px;
  max-width: 520px;
}
.bar {
  height: 6px;
  background: var(--line2);
  border-radius: 3px;
  overflow: hidden;
}
.bar i {
  display: block;
  height: 100%;
  background: var(--green);
}
.st {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  margin-top: 10px;
}
/* "正在采" shares the class of the pale badge on the dark first screen; on a ledger row it reads like the others */
.st.live {
  color: inherit;
  border: 0;
  border-radius: 0;
  padding: 0;
}
.st b,
.stcell b {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex: none;
  display: inline-block;
}
.ok b {
  background: var(--green);
}
.short b,
.paused b {
  border: 2px solid var(--amber);
}
.stuck b {
  background: #b3382c;
}
.stuck {
  color: #b3382c;
}
.unqueued b {
  border: 2px solid #b3382c;
}
.unqueued {
  color: #b3382c;
}
.none b,
.latest b {
  border: 2px solid #a9b7b1;
}
.live b {
  background: var(--amber);
  animation: pulse 2s infinite;
}
.none {
  color: var(--faint);
}
.stcell {
  display: flex;
  align-items: center;
  gap: 8px;
}
.cnt {
  text-align: right;
}
.cnt .n {
  font-size: 28px;
  color: var(--ink);
  line-height: 1.2;
}
.sub {
  font-size: 13px;
  color: var(--muted);
}
.rowbtn.off .nm,
.rowbtn.off .idx {
  color: #93a39d;
}
.rowbtn.off .cnt .n {
  font-family: inherit;
  font-weight: 400;
  font-size: 15px;
  color: var(--faint);
}
.arrow {
  color: var(--faint);
  font-size: 20px;
}
.trail {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  border-top: 2px solid var(--ink);
}
.trail > div {
  padding: 22px 28px 26px;
  border-right: 1px solid var(--line);
}
.trail > div:first-child {
  padding-left: 0;
}
.trail > div:last-child {
  border-right: 0;
}
.trail .r {
  font-family: var(--serif);
  color: var(--amber);
  letter-spacing: 0.2em;
}
.trail h3 {
  font-family: var(--serif);
  font-size: 20px;
  margin: 6px 0;
  color: var(--ink);
}
.trail p {
  margin: 0;
  font-size: 14px;
  color: var(--muted);
}
footer {
  padding: 36px 0 24px;
  color: var(--faint);
  font-size: 13px;
}
.back {
  background: none;
  border: 1px solid rgba(255, 255, 255, 0.25);
  color: #d7e7e0;
  border-radius: 999px;
  padding: 8px 18px;
  font-size: 14px;
  cursor: pointer;
}
.dhead h1 {
  font-family: var(--serif);
  font-size: 38px;
  color: #fff;
  margin: 20px 0 10px;
}
.dhead p {
  max-width: 720px;
  margin: 0;
  color: #c4dad2;
}
.tbl {
  border-top: 2px solid var(--ink);
  overflow-x: auto;
}
.tr {
  display: grid;
  gap: 20px;
  padding: 16px 0;
  border-bottom: 1px solid var(--line);
  align-items: start;
  min-width: 720px;
}
.tr.h {
  font-size: 13px;
  color: var(--muted);
  padding: 10px 0;
}
.cols .tr {
  grid-template-columns: minmax(0, 2.2fr) minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.1fr);
}
.flds .tr {
  grid-template-columns: minmax(0, 1fr) minmax(0, 2.3fr) minmax(0, 1.5fr) minmax(0, 1.1fr);
}
.t {
  font-family: var(--serif);
  font-weight: 700;
  color: var(--ink);
  font-size: 17px;
}
.s {
  font-size: 13px;
  color: var(--muted);
  font-weight: 400;
  font-family: inherit;
}
.right {
  text-align: right;
}
.cnum {
  font-size: 20px;
  color: var(--ink);
}
.cnum.off {
  font-family: inherit;
  font-weight: 400;
  font-size: 15px;
  color: var(--faint);
}
.site {
  font-family: inherit;
  font-weight: 400;
  font-size: 13px;
  margin-left: 8px;
  color: var(--green);
}
.view {
  margin-left: 8px;
  font-size: 13px;
  color: var(--green);
  background: var(--green-soft);
  border: 0;
  border-radius: 4px;
  padding: 2px 10px;
  cursor: pointer;
}
.eg {
  display: inline-block;
  background: var(--green-soft);
  color: #0f4a3d;
  border-radius: 4px;
  padding: 2px 9px;
  font-size: 14px;
  word-break: break-word;
}
.where {
  font-size: 13px;
  color: var(--muted);
}
.note {
  margin-top: 14px;
  padding: 14px 18px;
  background: var(--amber-soft);
  color: #6a430d;
  font-size: 14px;
  border-radius: 4px;
}
.smp {
  border-top: 2px solid var(--ink);
}
.smp button {
  display: grid;
  grid-template-columns: 110px minmax(0, 1fr) 200px;
  gap: 20px;
  width: 100%;
  text-align: left;
  background: none;
  border: 0;
  border-bottom: 1px solid var(--line);
  padding: 14px 0;
  cursor: pointer;
  align-items: baseline;
}
.smp button:hover {
  background: #e9efe9;
}
.d {
  color: var(--muted);
  font-size: 14px;
}
.ti {
  color: var(--ink);
}
.c {
  text-align: right;
  font-size: 13px;
  color: var(--muted);
}
.smp-open {
  padding: 12px 8px 16px 130px;
  font-size: 14px;
  border-bottom: 1px solid var(--line);
  background: var(--paper);
  word-break: break-word;
}
.smp-open .k {
  color: var(--muted);
  margin-right: 12px;
}
.empty {
  padding: 24px 0;
  color: var(--faint);
}
/* the table window */
.sheet-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  gap: 12px;
}
.raw {
  font-size: 14px;
  display: inline-flex;
  gap: 8px;
  align-items: center;
}
.sheet-wrap {
  max-height: 62vh;
  overflow: auto;
  border: 1px solid var(--line);
}
.sheet {
  border-collapse: collapse;
  font-size: 13px;
  width: max-content;
  min-width: 100%;
}
.sheet th,
.sheet td {
  border: 1px solid var(--line2);
  padding: 6px 10px;
  text-align: left;
  vertical-align: top;
  max-width: 280px;
}
.sheet th {
  position: sticky;
  top: 0;
  background: #eef3ef;
  z-index: 1;
  font-weight: 600;
}
.sheet .nn {
  position: sticky;
  left: 0;
  background: #f6f9f7;
  color: var(--muted);
  text-align: right;
}
.sheet th.nn {
  z-index: 2;
}
.hd {
  cursor: help;
  border-bottom: 1px dotted var(--faint);
}
.raw-key {
  font-weight: 400;
  font-size: 11px;
  color: var(--faint);
  word-break: break-all;
}
.cell {
  white-space: pre-wrap;
  word-break: break-word;
}
.cell.clip {
  cursor: zoom-in;
  color: var(--green);
  /* a long value shows its first two lines in the table; the full text opens on click */
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
}
.sheet-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 10px;
  font-size: 14px;
}
@media (max-width: 860px) {
  .hero-grid {
    grid-template-columns: 1fr;
  }
  .total {
    justify-self: start;
    text-align: left;
  }
  .big {
    font-size: 64px;
  }
  .facts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .facts > div {
    padding-left: 0;
    border-right: 0;
  }
  .rowbtn {
    grid-template-columns: 44px minmax(0, 1fr);
    row-gap: 10px;
  }
  .rowbtn .mid,
  .rowbtn .cnt {
    grid-column: 2;
    text-align: left;
  }
  .arrow {
    display: none;
  }
  .trail {
    grid-template-columns: 1fr;
  }
  .trail > div {
    border-right: 0;
    padding-left: 0;
    border-bottom: 1px solid var(--line);
  }
  .smp button {
    grid-template-columns: 1fr;
  }
  .c {
    text-align: left;
  }
  .smp-open {
    padding-left: 8px;
  }
}
</style>

<style>
/* the dialogs sit outside the page: the site-wide header rule must not turn their title bar into a second page header */
.inv-dialog .el-dialog__header {
  display: block;
  height: auto;
  padding: 16px 20px 8px;
  color: #243d37;
  background: transparent;
}
.inv-dialog .el-dialog__title {
  color: #243d37;
  font-weight: 600;
}
</style>
