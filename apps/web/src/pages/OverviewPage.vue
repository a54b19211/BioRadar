<script setup lang="ts">
// 业务全景: five screens. All words come from ../content/overview.json (written by the product owner);
// every number is read now from the existing read-only interfaces. Nothing here is a fixed figure.
import { computed, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import {
  getBrief,
  getInventory,
  getInventoryNumbers,
  getOverdue,
  getVocab,
  getTrial,
  getTrialCard,
  type Brief,
  type BriefDueRow,
  type InvHome,
  type InvNumbers,
  type OverdueStockRow,
  type TrialCard,
  type TrialView,
  type Vocab,
} from "../api";
import { thisMonday } from "../weeks";
import content from "../content/overview.json";

const router = useRouter();
const c = content;
const PENDING = c.pending;
interface Step {
  name: string;
  text: string;
}
const step = <T extends Step>(id: string) => c.s3.steps.find((x) => x.id === id) as unknown as T;
const collect = step<Step & { stat: string; unit: string }>("collect");
const recognise = step<Step & { kinds: { key: string; name: string }[]; trial_note: string }>("recognise");
const connect = step<Step & { caption: string; own: string; enabled: string; graph: { key: string; name: string }[] }>("connect");
const write = step<
  Step & { stat: string; unit: string; no_cards: string; overdue_label: string; overdue_unit: string; overdue_note: string }
>("write");

const home = ref<InvHome | null>(null);
const nums = ref<InvNumbers | null>(null);
const brief = ref<Brief | null>(null);
const stock = ref<OverdueStockRow[] | null>(null);
const vocab = ref<Vocab | null>(null);
const card = ref<TrialCard | null>(null);
const trial = ref<TrialView | null>(null);
const failed = reactive({ home: false, nums: false, brief: false });
const loaded = ref(false);

onMounted(async () => {
  const [h, n, b, s, t, v, k] = await Promise.allSettled([
    getInventory(),
    getInventoryNumbers(),
    getBrief(thisMonday()),
    getOverdue(),
    getTrial(c.s4.part1.nct),
    getVocab(),
    getTrialCard(c.s4.part1.nct),
  ]);
  if (t.status === "fulfilled") trial.value = t.value;
  if (s.status === "fulfilled") stock.value = s.value;
  if (v.status === "fulfilled") vocab.value = v.value;
  if (k.status === "fulfilled") card.value = k.value;
  if (h.status === "fulfilled") home.value = h.value;
  else failed.home = true;
  if (n.status === "fulfilled") nums.value = n.value;
  else failed.nums = true;
  if (b.status === "fulfilled") brief.value = b.value;
  else failed.brief = true;
  loaded.value = true;
});

const fmt = (v: number | null | undefined): string => {
  if (!loaded.value) return "…";
  return typeof v === "number" ? v.toLocaleString("zh-CN") : c.s3.unreadable;
};

// 认出来: one count per kind, as Atlas gives them (0 when it gives none)
const kindList = computed(() =>
  recognise.kinds.map((k) => ({
    key: k.key,
    name: k.name,
    // the drug line is Atlas's own phrase (linked drugs and how far they are checked), never the count of names
    n: k.key === "drug" ? null : nums.value ? (nums.value.objects[k.key] ?? 0) : null,
    text: k.key === "drug" ? (nums.value?.drug_text ?? null) : null,
  })),
);
// ClinicalTrials.gov alone (the "ct" column of the trials category), not the China registry that is still being read
const trialOriginals = computed(() => nums.value?.originals_by_column?.["trials/ct"] ?? null);
const trialObjects = computed(() => (nums.value ? (nums.value.objects.trial ?? 0) : null));
const trialNote = computed(() =>
  recognise.trial_note.replace("{trial_originals}", fmt(trialOriginals.value)).replace("{trial_objects}", fmt(trialObjects.value)),
);

// 第 5 节: the as-of time is the daily snapshot's own ("12-02 06:10" from the interface), the China registry's count
// is what the database holds now; neither is written by hand
const asOf = computed(() => {
  const m = /^(\d+)-(\d+) (.*)$/.exec(nums.value?.reconciled_at ?? "");
  if (!m) return c.s5.asof_unknown;
  const [, mo, d, hm] = m;
  return `${Number(mo)} 月 ${Number(d)} 日 ${hm}`;
});
const chictrCount = computed(() => fmt(nums.value?.originals_by_column?.["trials/chictr"]));
// the entry's state in the same words as the data-holdings page (never written by hand here)
const chictrState = computed(() => nums.value?.status_by_column?.["trials/chictr"] ?? c.s3.unreadable);
const s5Fill = (t: string) => t.replace("{asof}", asOf.value).replace("{chictr}", chictrCount.value).replace("{chictr_state}", chictrState.value);

// 连起来: only what the graph counts say; nothing from a rules file
// Atlas gives graph = { name, version, activated_at, nodes: { drug, gene, disease, pathway } }.
const graphCounts = computed(() => {
  const g = nums.value?.graph;
  if (!g || typeof g !== "object") return null;
  const nodes = (g as { nodes?: Record<string, unknown> }).nodes;
  if (!nodes || typeof nodes !== "object") return null;
  const found = connect.graph
    .map((k) => ({ key: k.key, name: k.name, n: nodes[k.key] }))
    .filter((k): k is { key: string; name: string; n: number } => typeof k.n === "number");
  return found.length ? found : null;
});
// "底图 OptimusKG 3.2，12 月 1 日启用": from what Atlas says; a part it does not say is left out of the line.
const graphBase = computed(() => {
  const g = nums.value?.graph as { name?: unknown; version?: unknown; activated_at?: unknown } | null | undefined;
  if (!g || typeof g !== "object" || typeof g.name !== "string" || !g.name) return null;
  const at = typeof g.activated_at === "string" ? new Date(g.activated_at) : null;
  const ymd = at && !isNaN(at.getTime()) ? new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(at).split("-") : null;
  const named = `底图 ${g.name}${typeof g.version === "string" && g.version ? ` ${g.version}` : ""}`;
  return ymd ? `${named}，${Number(ymd[1])} 月 ${Number(ymd[ymd.length - 1])} 日启用` : named;
});

const cards = computed(() => (nums.value ? nums.value.cards_ready : null));
// the standing list of silent trials as of today (GET /api/overdue, the same list the weekly brief counts)
const overdueCount = computed(() => (stock.value ? stock.value.length : null));

// 4 part 2: the example comes from the standing list of silent trials (the brief gives only its counts): a trial
// of a company (not a university or hospital) whose primary completion date is nearest today. Nothing in the
// list: the whole part is left out.
const example = computed<BriefDueRow | null>(() => {
  const rows = (stock.value ?? []).filter((r) => r.lead_class === "INDUSTRY");
  rows.sort((x, y) => (x.due_date < y.due_date ? 1 : x.due_date > y.due_date ? -1 : x.nct < y.nct ? -1 : 1));
  const r = rows[0];
  return r
    ? {
        nct: r.nct,
        title: r.title ?? "",
        sponsor: r.lead_sponsor,
        phase: phaseText((r.phases ?? []).join("/")),
        due_date: r.due_date,
        overdue_days: r.overdue_days,
        kind: r.kind,
        update_kind: r.update_kind,
        last_update_posted: r.last_update_posted,
        sponsor_country: r.sponsor_country,
        jiangsu_site: !!r.jiangsu_site,
      }
    : null;
});

// 4 part 1: the trial as the registry has it now, and against its earlier version when there is one
const p1 = c.s4.part1;
// words from the site's table (GET /api/vocab); a code it does not have is shown as it is
const word = (kind: keyof Vocab, code: string): string => vocab.value?.[kind]?.[code] ?? code;
const phaseText = (v: string) => (vocab.value?.phase?.[v] ? word("phase", v) : v.split("/").map((x) => word("phase", x)).join("/"));
// 预计/实际 after a value: from the registry's own type of that value. The type fields that exist today are the
// two of the current version; a type the interface does not give is simply not shown.
const TYPE_FIELD: Record<string, string> = { primary_completion_date: "primary_completion_type", enrollment: "enrollment_type" };
const typeText = (t: unknown): string => (typeof t === "string" && vocab.value?.value_type?.[t] ? word("value_type", t) : "");
const shown = (key: string, v: string | null | undefined, unit?: string, type?: unknown): string => {
  if (!v) return p1.empty_value;
  if (key === "phase") return phaseText(v);
  if (key === "status") return word("status", v);
  const t = typeText(type);
  const text = unit ? `${v} ${unit}` : v;
  return t ? `${text}（${t}）` : text;
};
const trialRows = computed(() =>
  trial.value
    ? p1.fields.map((f) => ({
        ...f,
        value:
          f.key === "title"
            ? trial.value!.title || p1.empty_value
            : shown(f.key, trial.value!.fields[f.key], f.unit, trial.value!.fields[TYPE_FIELD[f.key] ?? ""]),
      }))
    : [],
);
type Change = { field: string; old: string | null; new: string | null; old_type?: unknown; new_type?: unknown };
const trialChanges = computed(() => {
  const order = p1.compare_order as string[];
  const rank = (k: string) => (order.indexOf(k) < 0 ? order.length : order.indexOf(k));
  return ((trial.value?.compare?.changes ?? []) as Change[])
    .map((ch) => {
      const f = p1.fields.find((x) => x.key === ch.field);
      return {
        field: ch.field,
        label: f?.label ?? ch.field,
        old: shown(ch.field, ch.old, f?.unit, ch.old_type),
        new: shown(ch.field, ch.new, f?.unit, ch.new_type),
      };
    })
    .sort((a, b) => rank(a.field) - rank(b.field));
});
const previousLine = computed(() => {
  const v = (trial.value?.compare as { previous_first_seen_at?: string | null } | null | undefined)?.previous_first_seen_at;
  const at = v ? new Date(v) : null;
  if (!at || isNaN(at.getTime())) return "";
  return p1.previous_seen.replace("{date}", new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(at));
});
const seenLine = computed(() => {
  const at = trial.value?.first_seen_at ? new Date(trial.value.first_seen_at) : null;
  if (!at || isNaN(at.getTime())) return "";
  return p1.seen.replace("{date}", new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(at));
});
const cd = p1.card;
const cardFacts = computed(() => (card.value?.body.happened ?? []).filter((l) => l.kind === "fact"));
const cardTitle = computed(() => (card.value ? cd.title : p1.title));
const ctgov = (nct: string) => `https://clinicaltrials.gov/study/${nct}`;

// 第 1 节"看什么" follows the snapshot: the categories that hold something in the first half, those that do not in
// the second; the second half is left out when there is none. Until the page can read them the line is not shown.
const lines = computed(() =>
  c.s1.lines
    .map((l) => {
      const w = l as { k: string; v: string; have?: string; not?: string };
      if (!w.have) return w;
      const cats = (home.value?.categories ?? []).filter((x) => x.id !== "made");
      if (!cats.length) return null;
      const names = (on: boolean) => cats.filter((x) => !!x.has_data === on).map((x) => x.name).join("、");
      const parts = [
        names(true) ? w.have.replace("{names}", names(true)) : "",
        names(false) ? (w.not ?? "").replace("{names}", names(false)) : "",
      ].filter(Boolean);
      return { k: w.k, v: parts.join("；") + "。" };
    })
    .filter((x): x is { k: string; v: string } => !!x),
);
const toInventory = () => router.push("/inventory");
</script>

<template>
  <div class="overview">
    <div class="bleed hero">
      <div class="inner">
        <h1>{{ c.s1.title }}</h1>
        <p class="headline">{{ c.s1.headline }}</p>
      </div>
    </div>
    <section id="s1" class="screen first">
      <ul class="lines">
        <li v-for="l in lines" :key="l.k">
          <strong>{{ l.k }}</strong
          >{{ l.v }}
        </li>
      </ul>
      <h3>{{ c.s1.products_title }}</h3>
      <ul class="products">
        <li v-for="p in c.s1.products" :key="p.name" :class="{ todo: !p.done }">
          <strong>{{ p.name }}</strong
          >　{{ p.text }}<span v-if="!p.done" class="grey">　{{ c.s1.not_yet }}</span>
        </li>
      </ul>
    </section>

    <section id="s2" class="screen clickable" @click="toInventory">
      <h1>{{ c.s2.title }}</h1>
      <p class="lead">{{ c.s2.lead }}</p>
      <div v-if="home" class="cats">
        <RouterLink v-for="cat in home?.categories ?? []" :key="cat.id" :to="`/inventory/${cat.id}`" class="cat" @click.stop>
          <strong class="name">{{ cat.name }}</strong>
          <span class="what">{{ cat.what }}</span>
          <span class="meta">{{ c.s2.count }} {{ cat.count }}</span>
          <span class="meta">{{ c.s2.span }} {{ cat.span }}</span>
        </RouterLink>
      </div>
      <p><el-button type="primary" @click.stop="toInventory">{{ c.s2.enter }}</el-button></p>
    </section>

    <section id="s3" class="screen">
      <h1>{{ c.s3.title }}</h1>
      <div class="steps">
        <div class="step">
          <h3>{{ collect.name }}</h3>
          <p>{{ collect.text }}</p>
          <div class="stat">
            <b>{{ fmt(nums?.originals) }}</b> {{ collect.unit }}{{ collect.stat }}
          </div>
        </div>
        <div class="step">
          <h3>{{ recognise.name }}</h3>
          <p>{{ recognise.text }}</p>
          <ul class="kinds">
            <li v-for="k in kindList" :key="k.key">
              <template v-if="k.key === 'drug'">{{ k.text ?? k.name + " " + c.s3.unreadable }}</template>
              <template v-else>{{ k.name }} <b>{{ fmt(k.n) }}</b></template>
            </li>
          </ul>
          <p class="note">{{ trialNote }}</p>
        </div>
        <div class="step">
          <h3>{{ connect.name }}</h3>
          <p>{{ connect.text }}</p>
          <p v-if="graphCounts" class="grey cap">{{ connect.caption }}</p>
          <ul v-if="graphCounts" class="kinds">
            <li v-for="g in graphCounts" :key="g.key">
              {{ g.name }} <b>{{ fmt(g.n) }}</b>
            </li>
          </ul>
          <p v-if="graphCounts && graphBase" class="note">{{ graphBase }}</p>
          <p v-else-if="loaded && !graphCounts" class="note">{{ connect.enabled }}</p>
          <p class="note own">{{ connect.own }}</p>
        </div>
        <div class="step">
          <h3>{{ write.name }}</h3>
          <p>{{ write.text }}</p>
          <div class="stat">
            {{ write.stat }} <b>{{ fmt(cards) }}</b> {{ write.unit }}
          </div>
          <p v-if="loaded && cards === 0" class="note">{{ write.no_cards }}</p>
          <div class="stat">
            {{ write.overdue_label }} <b>{{ fmt(overdueCount) }}</b> {{ write.overdue_unit }}
          </div>
          <p class="grey">{{ write.overdue_note }}</p>
        </div>
      </div>
    </section>

    <section id="s4" class="screen">
      <h1>{{ c.s4.title }}</h1>
      <div class="two">
        <div v-if="trial" class="panel">
          <h3>{{ cardTitle }}</h3>
          <p>
            <strong>{{ trial.nct }}</strong>
          </p>
          <table class="fields">
            <tr v-for="f in trialRows" :key="f.key" :class="{ watch: f.watch }">
              <th>{{ f.label }}</th>
              <td>
                {{ f.value }}<span v-if="f.watch" class="tag">{{ c.s4.part1.watch_label }}</span>
              </td>
            </tr>
          </table>
          <p v-if="seenLine" class="grey">{{ seenLine }}</p>
          <template v-if="trial.compare">
            <h4>{{ c.s4.part1.compare_title }}</h4>
            <table v-if="trialChanges.length" class="fields">
              <tr v-for="ch in trialChanges" :key="ch.label">
                <th>{{ ch.label }}</th>
                <td>{{ ch.old }} → {{ ch.new }}</td>
              </tr>
            </table>
            <p v-else class="note">{{ c.s4.part1.no_change }}</p>
            <p v-if="previousLine" class="grey">{{ previousLine }}</p>
          </template>
          <p v-else class="note">{{ c.s4.part1.note }}</p>
          <p>
            <a :href="trial.url" target="_blank" rel="noopener noreferrer">{{ c.s4.part1.link_label }}</a>
          </p>
          <div v-if="card" class="card">
            <h4>{{ cd.sub }}</h4>
            <p class="grey">{{ cd.head }}</p>
            <p>
              <strong>{{ card.nct }}</strong
              ><span v-if="card.event_date" class="grey">　{{ cd.event_date }} {{ card.event_date }}</span>
              <span v-for="e in card.events" :key="e" class="tag">{{ e }}</span>
              <span v-for="t in card.tags" :key="t" class="tag">{{ (cd.tags as Record<string, string>)[t] ?? t }}</span>
            </p>
            <h5>{{ cd.why }}</h5>
            <ul>
              <li v-for="w in card.body.why ?? []" :key="w">{{ w }}</li>
            </ul>
            <h5>{{ cd.happened }}</h5>
            <p v-for="l in cardFacts" :key="l.id" class="line">
              {{ l.text }}<span v-for="x in l.cites" :key="x" class="grey"> [{{ x }}]</span>
            </p>
            <template v-if="card.body.counter?.length">
              <h5>{{ cd.counter }}</h5>
              <ul>
                <li v-for="w in card.body.counter" :key="w">{{ w }}</li>
              </ul>
            </template>
            <template v-if="card.body.gaps?.length">
              <h5>{{ cd.gaps }}</h5>
              <ul>
                <li v-for="w in card.body.gaps" :key="w">{{ w }}</li>
              </ul>
            </template>
            <h5 v-if="card.body.direction">{{ cd.direction }}</h5>
            <p v-if="card.body.direction">{{ card.body.direction }}</p>
            <h5>{{ cd.materials }}</h5>
            <ul>
              <li v-for="m in card.materials" :key="m.id">
                [{{ m.id }}]
                <a :href="m.url || ctgov(card.nct)" target="_blank" rel="noopener noreferrer">{{ cd.source_link }}</a>
              </li>
            </ul>
          </div>
        </div>
        <div v-if="example" class="panel">
          <h3>{{ c.s4.part2.title }}</h3>
          <p>{{ c.s4.part2.text }}</p>
          <table class="fields">
            <tr>
              <th>{{ c.s4.part2.fields.nct }}</th>
              <td>{{ example.nct }}</td>
            </tr>
            <tr>
              <th>{{ c.s4.part2.fields.title }}</th>
              <td>{{ example.title }}</td>
            </tr>
            <tr>
              <th>{{ c.s4.part2.fields.sponsor }}</th>
              <td>{{ example.sponsor }}</td>
            </tr>
            <tr>
              <th>{{ c.s4.part2.fields.phase }}</th>
              <td>{{ example.phase }}</td>
            </tr>
            <tr>
              <th>{{ c.s4.part2.fields.due }}</th>
              <td>{{ example.due_date }}</td>
            </tr>
            <tr v-if="example.overdue_days !== null">
              <th>{{ c.s4.part2.fields.days }}</th>
              <td>{{ c.s4.part2.days_text.replace("{n}", String(example.overdue_days)) }}</td>
            </tr>
            <tr>
              <th>{{ c.s4.part2.fields.updated }}</th>
              <td>{{ example.last_update_posted ?? c.s4.part2.never_updated }}</td>
            </tr>
          </table>
          <p>
            <a :href="ctgov(example.nct)" target="_blank" rel="noopener noreferrer">{{ c.s4.part2.link_label }}</a>
          </p>
        </div>
      </div>
    </section>

    <section id="s5" class="screen">
      <h1>{{ c.s5.title }}</h1>
      <p v-for="line in c.s5.intro" :key="line" class="grey">{{ s5Fill(line) }}</p>
      <div class="cols">
        <div v-for="col in c.s5.columns" :key="col.name" class="col">
          <h3>{{ col.name }}</h3>
          <p v-if="!col.items.length" class="pending">{{ PENDING }}</p>
          <ul v-else>
            <li v-for="it in col.items" :key="it">{{ s5Fill(it) }}</li>
          </ul>
        </div>
      </div>
      <p>
        <RouterLink to="/brief">{{ c.route.brief }}</RouterLink>
        　<RouterLink to="/inventory">{{ c.route.inventory }}</RouterLink>
      </p>
    </section>
  </div>
</template>

<style scoped>
.overview {
  --el-color-primary: #1b6958;
  --el-color-primary-light-3: #5a9a8b;
  --el-color-primary-light-5: #8db4aa;
  --el-color-primary-light-7: #bfd7d1;
  --el-color-primary-light-8: #d2e3de;
  --el-color-primary-light-9: #e8f1ee;
  --el-color-primary-dark-2: #14554a;
}
.overview a {
  color: #1b6958;
}
.overview a:hover {
  color: #113e36;
}
.bleed {
  width: 100vw;
  margin-left: calc(50% - 50vw);
}
.hero {
  background: #0e342d;
  color: #eaf3ef;
  margin-top: -24px;
}
.hero .inner {
  max-width: 1152px;
  margin: 0 auto;
  padding: 44px 24px 40px;
  box-sizing: border-box;
}
.hero h1 {
  color: #fff;
  font-size: 44px;
  line-height: 1.2;
  letter-spacing: 0.04em;
  margin: 0 0 14px;
}
.hero .headline {
  color: #c4dad2;
  margin: 0;
}
.screen {
  padding: 32px 8px;
  box-sizing: border-box;
  border-bottom: 1px solid #d6e2dd;
}
h1 {
  color: #113e36;
  margin: 0 0 16px;
}
.headline {
  font-size: 22px;
  line-height: 1.6;
  max-width: 900px;
}
.lines,
.products {
  font-size: 17px;
  line-height: 1.9;
  padding-left: 20px;
}
.lines strong {
  display: inline-block;
  min-width: 4em;
  color: #1b6958;
}
.todo {
  color: #8a9a95;
}
.grey {
  color: #8a9a95;
  font-size: 14px;
}
.pending {
  color: #8a9a95;
  font-style: italic;
}
.clickable {
  cursor: pointer;
}
.cats {
  display: grid;
  gap: 10px;
}
.cat {
  display: grid;
  grid-template-columns: 180px 1fr 190px 220px;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 6px;
  background: #fff;
  border: 1px solid #d6e2dd;
  color: inherit;
  text-decoration: none;
  align-items: center;
}
.cat:hover {
  border-color: #1b6958;
}
.cat .name {
  color: #113e36;
}
.cat .what,
.cat .meta {
  font-size: 14px;
}
.steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px;
  counter-reset: step;
}
.step {
  background: #fff;
  border: 1px solid #d6e2dd;
  border-top: 4px solid #1b6958;
  border-radius: 6px;
  padding: 16px;
}
.step::before {
  counter-increment: step;
  content: counter(step);
  color: #1b6958;
  font-weight: 700;
}
.step h3 {
  margin: 4px 0 8px;
}
.stat {
  font-size: 15px;
  margin-top: 10px;
}
.stat b,
.kinds b {
  font-size: 22px;
  color: #113e36;
}
.kinds {
  list-style: none;
  padding: 0;
  margin: 8px 0;
  display: grid;
  gap: 2px;
  font-size: 14px;
}
.note {
  font-size: 14px;
  color: #7a4b00;
}
.cap {
  margin: 10px 0 0;
}
.own {
  margin-top: 10px;
}
.card {
  margin-top: 16px;
  padding-top: 4px;
  border-top: 1px solid #d6e2dd;
  font-size: 14px;
  line-height: 1.7;
}
.card h4 {
  margin: 12px 0 4px;
}
.card h5 {
  margin: 12px 0 2px;
  color: #113e36;
}
.card ul {
  margin: 0;
  padding-left: 20px;
}
.tag {
  display: inline-block;
  margin-left: 8px;
  padding: 0 8px;
  font-size: 12px;
  line-height: 20px;
  white-space: nowrap;
  color: #1b6958;
  background: #dfece6;
  border-radius: 10px;
}
.two {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.panel,
.col {
  background: #fff;
  border: 1px solid #d6e2dd;
  border-radius: 6px;
  padding: 8px 16px 16px;
}
.fields {
  border-collapse: collapse;
  width: 100%;
  font-size: 14px;
}
.fields th {
  text-align: left;
  color: #4d625b;
  padding: 4px 8px 4px 0;
  white-space: nowrap;
  vertical-align: top;
}
.fields td {
  padding: 4px 8px 4px 0;
}
.fields tr.watch td:first-of-type {
  font-weight: 700;
  color: #113e36;
}
.cols {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}
@media (max-width: 900px) {
  .steps,
  .cols,
  .two {
    grid-template-columns: 1fr;
  }
  .cat {
    grid-template-columns: 1fr;
  }
}
</style>
