<script setup lang="ts">
// 业务全景: five screens. All words come from ../content/overview.json (written by the product owner);
// every number is read now from the existing read-only interfaces. Nothing here is a fixed figure.
import { computed, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { getBrief, getInventory, getInventoryNumbers, type Brief, type InvHome, type InvNumbers } from "../api";
import { thisMonday } from "../weeks";
import content from "../content/overview.json";

const router = useRouter();
const c = content;
const PENDING = c.pending;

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
const sum = (o: Record<string, number> | undefined, keys: string[]): number | null =>
  o ? keys.reduce((a, k) => a + (o[k] ?? 0), 0) : null;

const kindKeys = computed(() => Object.keys(c.s3.steps[1].kinds ?? {}));
const objectsTotal = computed(() => sum(nums.value?.objects, kindKeys.value));
const trialOriginals = computed(() => nums.value?.originals_by_category?.trials ?? null);
const trialObjects = computed(() => (nums.value ? (nums.value.objects.trial ?? 0) : null));
const trialNote = computed(() =>
  c.s3.steps[1].trial_note?.replace("{trial_objects}", fmt(trialObjects.value)),
);
const cards = computed(() => (nums.value ? nums.value.cards_ready : null));

const kindList = computed(() =>
  kindKeys.value.map((k) => ({
    k,
    name: (c.s3.steps[1].kinds as Record<string, string>)[k],
    n: nums.value ? (nums.value.objects[k] ?? 0) : null,
  })),
);
const s4 = c.s4;
const s5 = c.s5;
const toInventory = () => router.push("/inventory");
</script>

<template>
  <div class="overview">
    <section class="screen" id="s1">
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

    <section class="screen clickable" id="s2" @click="toInventory">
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

    <section class="screen" id="s3">
      <h1>{{ c.s3.title }}</h1>
      <div class="steps">
        <div class="step">
          <h3>{{ c.s3.steps[0].name }}</h3>
          <p>{{ c.s3.steps[0].text }}</p>
          <div class="stat">
            <b>{{ fmt(nums?.originals) }}</b> {{ c.s3.steps[0].unit }}{{ c.s3.steps[0].stat }}
          </div>
        </div>
        <div class="step">
          <h3>{{ c.s3.steps[1].name }}</h3>
          <p>{{ c.s3.steps[1].text }}</p>
          <div class="stat">
            {{ c.s3.steps[1].objects_label }} <b>{{ fmt(objectsTotal) }}</b> {{ c.s3.steps[1].objects_unit }}　{{
              c.s3.steps[1].claims_label
            }}
            <b>{{ fmt(nums?.claims) }}</b> {{ c.s3.steps[1].claims_unit }}
          </div>
          <div class="sub">
            <span v-for="k in kindList" :key="k.k">{{ k.name }} {{ fmt(k.n) }}</span>
          </div>
          <div class="sub">
            <span>{{ c.s3.steps[1].trial_originals_label }} {{ fmt(trialOriginals) }}</span>
            <span>{{ c.s3.steps[1].trial_objects_label }} {{ fmt(trialObjects) }}</span>
          </div>
          <p class="note">{{ trialNote }}</p>
        </div>
        <div class="step">
          <h3>{{ c.s3.steps[2].name }}</h3>
          <p>{{ c.s3.steps[2].text }}</p>
          <p class="grey">{{ c.s3.steps[2].credit }}</p>
        </div>
        <div class="step">
          <h3>{{ c.s3.steps[3].name }}</h3>
          <p>{{ c.s3.steps[3].text }}</p>
          <div class="stat">
            {{ c.s3.steps[3].stat }} <b>{{ fmt(cards) }}</b> {{ c.s3.steps[3].unit }}
          </div>
          <div class="sub" v-if="brief">
            <span>{{ c.s3.steps[3].week_label }} {{ fmt(brief.counts.cards) }} {{ c.s3.steps[3].unit }}</span>
          </div>
          <p v-if="loaded && cards === 0" class="note">{{ c.s3.steps[3].no_cards }}</p>
        </div>
      </div>
    </section>

    <section class="screen" id="s4">
      <h1>{{ s4.title || PENDING }}</h1>
      <p v-if="s4.intro">{{ s4.intro }}</p>
      <p v-if="!s4.steps.length" class="pending">{{ PENDING }}</p>
      <ol v-else class="trail">
        <li v-for="(st, i) in s4.steps as { title: string; text: string; links?: { label: string; url: string }[] }[]" :key="i">
          <strong>{{ st.title }}</strong>
          <p>{{ st.text }}</p>
          <a v-for="l in st.links ?? []" :key="l.url" :href="l.url" target="_blank" rel="noopener noreferrer">{{ l.label }}</a>
        </li>
      </ol>
    </section>

    <section class="screen" id="s5">
      <h1>{{ s5.title }}</h1>
      <p class="grey">{{ s5.asof }}</p>
      <div class="cols">
        <div v-for="col in s5.columns" :key="col.name" class="col">
          <h3>{{ col.name }}</h3>
          <p v-if="!col.items.length" class="pending">{{ PENDING }}</p>
          <ul v-else>
            <li v-for="(it, i) in col.items as string[]" :key="i">{{ it }}</li>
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
}
.step {
  background: #fff;
  border: 1px solid #d6e2dd;
  border-top: 4px solid #1b6958;
  border-radius: 6px;
  padding: 16px;
}
.steps {
  counter-reset: step;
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
.stat b {
  font-size: 26px;
  color: #113e36;
}
.sub {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  font-size: 13px;
  color: #4d625b;
  margin-top: 6px;
}
.note {
  font-size: 14px;
  color: #7a4b00;
}
.cols {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}
.col {
  background: #fff;
  border: 1px solid #d6e2dd;
  border-radius: 6px;
  padding: 8px 16px 16px;
}
.trail li {
  margin-bottom: 14px;
}
@media (max-width: 900px) {
  .steps,
  .cols {
    grid-template-columns: 1fr;
  }
  .cat {
    grid-template-columns: 1fr;
  }
}
</style>
