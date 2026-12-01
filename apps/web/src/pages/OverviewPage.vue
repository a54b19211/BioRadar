<script setup lang="ts">
// 业务全景: five screens. All words come from ../content/overview.json (written by the product owner);
// every number is read now from the existing read-only interfaces. Nothing here is a fixed figure.
import { computed, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import {
  getBrief,
  getInventory,
  getInventoryNumbers,
  type Brief,
  type BriefDueRow,
  type InvHome,
  type InvNumbers,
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
const connect = step<Step & { credit: string; enabled: string; graph: { key: string; name: string }[] }>("connect");
const write = step<
  Step & { stat: string; unit: string; no_cards: string; overdue_label: string; overdue_unit: string; overdue_note: string }
>("write");

const home = ref<InvHome | null>(null);
const nums = ref<InvNumbers | null>(null);
const brief = ref<Brief | null>(null);
const failed = reactive({ home: false, nums: false, brief: false });
const loaded = ref(false);

onMounted(async () => {
  const [h, n, b] = await Promise.allSettled([getInventory(), getInventoryNumbers(), getBrief(thisMonday())]);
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
  recognise.kinds.map((k) => ({ key: k.key, name: k.name, n: nums.value ? (nums.value.objects[k.key] ?? 0) : null })),
);
const trialOriginals = computed(() => nums.value?.originals_by_category?.trials ?? null);
const trialObjects = computed(() => (nums.value ? (nums.value.objects.trial ?? 0) : null));
const trialNote = computed(() =>
  recognise.trial_note.replace("{trial_originals}", fmt(trialOriginals.value)).replace("{trial_objects}", fmt(trialObjects.value)),
);

// 连起来: only what the graph counts say; nothing from a rules file
const graphCounts = computed(() => {
  const g = nums.value?.graph;
  if (!g || typeof g !== "object") return null;
  const found = connect.graph
    .map((k) => ({ key: k.key, name: k.name, n: (g as Record<string, unknown>)[k.key] }))
    .filter((k): k is { key: string; name: string; n: number } => typeof k.n === "number");
  return found.length ? found : null;
});

const cards = computed(() => (nums.value ? nums.value.cards_ready : null));
const overdueCount = computed(() => (brief.value?.overdue_stock ? brief.value.overdue_stock.count : brief.value ? 0 : null));

// 4 part 2: the example named in the text file if the weekly brief has it, else the first one it has
const example = computed<BriefDueRow | null>(() => {
  const rows = brief.value?.overdue_new ?? [];
  const wanted = c.s4.part2.prefer;
  return rows.find((r) => r.nct === wanted) ?? rows[0] ?? null;
});
const ctgov = (nct: string) => `https://clinicaltrials.gov/study/${nct}`;

const toInventory = () => router.push("/inventory");
</script>

<template>
  <div class="overview">
    <section id="s1" class="screen">
      <h1>{{ c.s1.title }}</h1>
      <p class="headline">{{ c.s1.headline }}</p>
      <ul class="lines">
        <li v-for="l in c.s1.lines" :key="l.k">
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
      <p v-if="failed.home" class="grey">{{ c.s3.unreadable }}</p>
      <div v-else class="cats">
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
              {{ k.name }} <b>{{ fmt(k.n) }}</b>
            </li>
          </ul>
          <p class="note">{{ trialNote }}</p>
        </div>
        <div class="step">
          <h3>{{ connect.name }}</h3>
          <p>{{ connect.text }}</p>
          <ul v-if="graphCounts" class="kinds">
            <li v-for="g in graphCounts" :key="g.key">
              {{ g.name }} <b>{{ fmt(g.n) }}</b>
            </li>
          </ul>
          <p v-else-if="loaded" class="note">{{ connect.enabled }}</p>
          <p class="grey">{{ connect.credit }}</p>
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
        <div class="panel">
          <h3>{{ c.s4.part1.title }}</h3>
          <p>
            <strong>{{ c.s4.part1.name }}</strong
            >　{{ c.s4.part1.nct }}
          </p>
          <table class="fields">
            <tr v-for="f in c.s4.part1.fields" :key="f.label" :class="{ watch: f.watch }">
              <th>{{ f.label }}</th>
              <td>{{ f.value }}</td>
              <td class="grey">{{ f.watch ? c.s4.part1.watch_label : "" }}</td>
            </tr>
          </table>
          <p>
            <a :href="c.s4.part1.url" target="_blank" rel="noopener noreferrer">{{ c.s4.part1.link_label }}</a>
          </p>
          <p class="note">{{ c.s4.part1.note }}</p>
        </div>
        <div class="panel">
          <h3>{{ c.s4.part2.title }}</h3>
          <p>{{ c.s4.part2.text }}</p>
          <table v-if="example" class="fields">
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
              <td>{{ example.overdue_days }}</td>
            </tr>
            <tr>
              <th>{{ c.s4.part2.fields.updated }}</th>
              <td>{{ example.last_update_posted ?? c.s4.part2.never_updated }}</td>
            </tr>
          </table>
          <p v-else-if="loaded" class="pending">{{ c.s3.unreadable }}</p>
          <p v-if="example">
            <a :href="ctgov(example.nct)" target="_blank" rel="noopener noreferrer">{{ c.s4.part2.link_label }}</a>
          </p>
        </div>
      </div>
    </section>

    <section id="s5" class="screen">
      <h1>{{ c.s5.title }}</h1>
      <p v-for="line in c.s5.intro" :key="line" class="grey">{{ line }}</p>
      <div class="cols">
        <div v-for="col in c.s5.columns" :key="col.name" class="col">
          <h3>{{ col.name }}</h3>
          <p v-if="!col.items.length" class="pending">{{ PENDING }}</p>
          <ul v-else>
            <li v-for="it in col.items" :key="it">{{ it }}</li>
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
.screen {
  min-height: calc(100vh - 52px - 48px);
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
