<script setup lang="ts">
// 同药并排：两个药的名字类型、申办方、病、期、药类型、靶点、编号，左右对着看；两边都有资料却对不上的格子标出来，
// 至少一边没资料的写“这一项没有资料”。申办方一个都对不上时单独提醒（sponsor_warning 栏）。
import { computed } from "vue";
import type { CompareRow, DrugSection } from "../api";
import { typeZh } from "../drugWords";

const props = defineProps<{ compare: DrugSection; warning?: DrugSection; aName: string; bName: string }>();
const rows = computed<CompareRow[]>(() => props.compare.rows ?? []);
const text = (s: { values: string[]; empty?: boolean }, key?: string) =>
  s.empty || !s.values.length ? "" : (key === "drug_type" ? s.values.map(typeZh) : s.values).join("、");
</script>

<template>
  <section class="cmp">
    <h3>{{ compare.title ?? "两边并排" }}<span v-if="compare.strength" class="lv">{{ compare.strength }}</span></h3>
    <div v-if="warning?.warning && warning.text" class="warn">{{ warning.text }}</div>
    <div v-else-if="warning?.text" class="okline">{{ warning.text }}</div>
    <table>
      <thead>
        <tr>
          <th></th>
          <th>{{ aName }}</th>
          <th>{{ bName }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in rows" :key="r.key" :class="{ diff: r.state === 'differ' }">
          <th scope="row">
            {{ r.label }}<span v-if="r.state === 'differ'" class="mark">对不上</span>
          </th>
          <td :class="{ none: !text(r.a) }">{{ text(r.a, r.key) || "这一项没有资料" }}</td>
          <td :class="{ none: !text(r.b) }">{{ text(r.b, r.key) || "这一项没有资料" }}</td>
        </tr>
      </tbody>
    </table>
    <p v-if="compare.differ?.length" class="dl">对不上：{{ compare.differ.join("、") }}</p>
  </section>
</template>

<style scoped>
h3 {
  font-size: 13px;
  color: var(--rv-mute);
  font-weight: 600;
  margin: 0 0 8px;
  letter-spacing: 0.5px;
}
.lv {
  font-size: 11.5px;
  font-weight: 400;
  border-radius: 5px;
  padding: 0 6px;
  margin-left: 6px;
  background: var(--rv-tint);
  color: var(--rv-brand2);
}
.warn {
  border: 1px solid #efc9c3;
  border-left: 4px solid var(--rv-red);
  border-radius: 10px;
  background: var(--rv-redbg);
  color: var(--rv-red);
  font-size: 13.5px;
  padding: 8px 14px;
  margin-bottom: 8px;
}
.okline {
  font-size: 13px;
  color: var(--rv-ink2);
  margin-bottom: 8px;
}
table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  overflow: hidden;
  font-size: 13.5px;
  table-layout: fixed;
}
thead th {
  background: var(--rv-tint2);
  text-align: left;
  font-weight: 700;
  padding: 8px 12px;
  word-break: break-word;
}
tbody th {
  width: 84px;
  text-align: left;
  font-weight: 400;
  color: var(--rv-mute);
  padding: 7px 12px;
  background: var(--rv-tint2);
  vertical-align: top;
  border-top: 1px solid var(--rv-line);
}
td {
  padding: 7px 12px;
  border-top: 1px solid var(--rv-line);
  word-break: break-word;
  vertical-align: top;
}
td.none {
  color: var(--rv-mute);
}
tr.diff td {
  background: var(--rv-amberbg);
  color: var(--rv-amber);
}
.mark {
  display: block;
  font-size: 11.5px;
  color: var(--rv-amber);
  margin-top: 1px;
}
.dl {
  font-size: 13px;
  color: var(--rv-amber);
  margin: 6px 0 0;
}
</style>
