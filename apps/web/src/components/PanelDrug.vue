<script setup lang="ts">
// 同药、认药面板里除并排表以外的栏：origin（为什么在待核里）、trials（两边出现在哪些试验）、
// spelling（认药：这个写法在试验里怎么出现的）、candidates（认药：候选药卡，用 M69 的 CandidateCard，不改它）。
// 没资料的栏照实写“这一项没有资料”。老师屏传 pickedAnchor，标出学生选的那个候选。
import type { DrugSection } from "../api";
import CandidateCard from "./CandidateCard.vue";

defineProps<{ section: DrugSection; pickedAnchor?: string; pickedLabel?: string; selectable?: boolean }>();
const emit = defineEmits<{ (e: "choose", anchor: string): void }>();
type Tr = { nct: string; sponsor?: string; conditions?: string[]; phase?: string[]; quote?: string };
// 标题里写“前 5 个”的，按实际条数改（实际不足 5 个就写实际的数）
const titleOf = (s: DrugSection) => (s.title ?? "").replace(/前\s*\d+\s*个/, (m) => (Array.isArray(s.trials) ? `前 ${Math.min(s.trials.length, Number(m.replace(/\D/g, "")))} 个` : m));
const R7: Record<string, string> = { unsure: "拿不准", is_drug: "是药名", not_drug: "不是药名" };
const trialList = (s: DrugSection) => (Array.isArray(s.trials) ? (s.trials as Tr[]) : []);
</script>

<template>
  <section class="pd">
    <h3>{{ titleOf(section) }}<span v-if="section.strength" class="lv">{{ section.strength }}</span></h3>

    <template v-if="section.key === 'candidates'">
      <div v-if="section.empty || !section.candidates?.length" class="box none">{{ section.note ?? "没有找到候选。" }}</div>
      <div v-for="c in section.candidates ?? []" :key="c.anchor" class="cand" :class="{ picked: pickedAnchor === c.anchor }">
        <span v-if="pickedAnchor === c.anchor" class="pk">{{ pickedLabel ?? "学生选的" }}</span>
        <CandidateCard :cand="c" />
        <button v-if="selectable && pickedAnchor !== c.anchor" type="button" class="take" @click="emit('choose', c.anchor)">认成这个药</button>
      </div>
    </template>

    <template v-else-if="section.key === 'origin'">
      <div v-if="section.empty || (!section.origins?.length && !section.text)" class="box none">这一项没有资料。</div>
      <div v-else class="box">
        <p v-if="section.text" class="o">{{ section.text }}</p>
        <p v-for="o in section.origins ?? []" :key="o.ref" class="o">{{ o.text }}</p>
      </div>
    </template>

    <template v-else-if="section.key === 'program_note'">
      <div v-if="section.empty || !(section.text || section.reason || section.note)" class="box none">这一项没有资料。</div>
      <div v-else class="box">
        <p class="o">{{ section.text ?? section.reason ?? section.note }}</p>
        <p class="m">只给老师看，不给学生。</p>
      </div>
    </template>

    <template v-else-if="section.key === 'r7'">
      <div v-if="section.empty" class="box none">这一项没有资料。</div>
      <div v-else class="box r7">
        <p class="o">程序的结论：<b>{{ R7[section.verdict ?? ""] ?? section.verdict ?? "没有" }}</b></p>
        <p v-if="section.reason" class="o">原因：{{ section.reason }}</p>
        <p class="m">只给老师看，不给学生。</p>
      </div>
    </template>

    <template v-else-if="section.key === 'spelling'">
      <div v-if="section.empty" class="box none">这一项没有资料。</div>
      <div v-else class="box">
        <p v-if="section.origin" class="o">{{ section.origin }}</p>
        <p class="m">写法：{{ section.name }}　出现在 {{ section.trials_n ?? trialList(section).length }} 个试验里</p>
        <div v-for="t in trialList(section)" :key="t.nct" class="tr">
          <code>{{ t.nct }}</code><span v-if="t.phase?.length">　{{ t.phase.join("、") }}</span><span v-if="t.conditions?.length">　治 {{ t.conditions.join("、") }}</span>
          <q v-if="t.quote" class="quote">{{ t.quote }}</q>
        </div>
      </div>
    </template>

    <template v-else-if="section.key === 'trials' && Array.isArray(section.trials)">
      <div v-if="section.empty || !section.trials.length" class="box none">这一项没有资料。</div>
      <div v-else class="box">
        <p v-if="section.trials_n" class="m">共 {{ section.trials_n }} 个试验，下面是前 {{ section.trials.length }} 个</p>
        <div v-for="t in trialList(section).slice(0, 5)" :key="t.nct" class="tr">
          <code>{{ t.nct }}</code><span v-if="t.sponsor">　{{ t.sponsor }}</span>
          <q v-if="t.quote" class="quote">{{ t.quote }}</q>
        </div>
      </div>
    </template>

    <template v-else-if="section.key === 'trials'">
      <div v-if="section.empty || !section.sides?.length" class="box none">这一项没有资料。</div>
      <details v-for="sd in section.sides ?? []" :key="sd.ref" class="side">
        <summary>{{ sd.name ?? sd.ref }}（{{ sd.trials_n }} 个试验）</summary>
        <div v-if="!sd.trials.length" class="tr none">这一项没有资料。</div>
        <div v-for="t in sd.trials" :key="t.nct" class="tr">
          <code>{{ t.nct }}</code><span v-if="t.phase?.length">　{{ t.phase.join("、") }}</span><span v-if="t.sponsor">　{{ t.sponsor }}</span><span v-if="t.conditions?.length">　治 {{ t.conditions.join("、") }}</span>
        </div>
      </details>
    </template>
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
.box {
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  padding: 10px 14px;
  background: #fff;
  font-size: 14px;
}
.box.none,
.tr.none {
  color: var(--rv-mute);
  background: var(--rv-tint2);
  border-style: dashed;
}
.o {
  margin: 0 0 6px;
}
.m {
  margin: 0 0 6px;
  color: var(--rv-mute);
  font-size: 13px;
}
.tr {
  padding: 6px 0;
  border-top: 1px solid var(--rv-line);
  font-size: 13.5px;
}
.tr code {
  font: 12.5px Consolas, monospace;
  color: var(--rv-brand2);
}
.tr span {
  color: var(--rv-mute);
}
.quote {
  display: block;
  color: var(--rv-ink2);
  border-left: 3px solid var(--rv-line);
  padding-left: 8px;
  margin-top: 2px;
}
.side {
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  margin-bottom: 8px;
  overflow: hidden;
}
.side summary {
  padding: 8px 14px;
  cursor: pointer;
  background: var(--rv-tint2);
  font-size: 14px;
  color: var(--rv-ink2);
}
.side .tr {
  padding: 6px 14px;
}
.cand {
  margin-bottom: 8px;
  position: relative;
  border-left: 4px solid transparent;
  padding-left: 6px;
}
.cand.picked {
  border-left-color: var(--rv-brand2);
}
.take {
  margin: 0 0 6px 4px;
  border: 1px solid var(--rv-brand2);
  color: var(--rv-brand2);
  background: #fff;
  border-radius: 8px;
  padding: 3px 12px;
  font-size: 13px;
  cursor: pointer;
}
.pk {
  position: absolute;
  right: 10px;
  top: 8px;
  font-size: 12px;
  font-weight: 600;
  color: #fff;
  background: var(--rv-brand2);
  border-radius: 5px;
  padding: 0 7px;
  z-index: 1;
}
</style>
