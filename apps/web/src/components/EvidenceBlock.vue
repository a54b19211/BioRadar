<script setup lang="ts">
// 判之前的依据：每个写法出现在哪些试验（总数，加前三个：登记号、申办方、治什么病、哪一期、登记里的原话）。
import type { EvidenceSide } from "../api";

defineProps<{ sides: EvidenceSide[] | null; loading?: boolean }>();

const PHASE: Record<string, string> = { EARLY_PHASE1: "早期一期", PHASE1: "一期", PHASE2: "二期", PHASE3: "三期", PHASE4: "四期", NA: "无分期" };
const phase = (p: string[]) => (p.length ? p.map((x) => PHASE[x] ?? x).join("／") : "—");
</script>

<template>
  <div v-loading="loading" class="ev">
    <div v-if="sides" class="sides">
      <div v-for="(s, i) in sides" :key="i" class="side">
        <div>
          <strong>{{ s.name }}</strong>　<span class="muted">共 {{ s.trials_n }} 个试验</span>
        </div>
        <div v-if="s.origin" class="origin">来历：{{ s.origin }}</div>
        <div v-if="!s.trials.length && !s.origin" class="muted">这一边什么出处都显示不出来</div>
        <div v-else-if="!s.trials.length" class="muted">试验登记里没有出现这个写法</div>
        <div v-for="t in s.trials" :key="t.nct" class="trial">
          <div>{{ t.nct }}　{{ t.sponsor ?? "—" }}　{{ phase(t.phase) }}</div>
          <div class="muted">治：{{ t.conditions.join("、") || "—" }}</div>
          <div class="quote">登记原话：{{ t.quote || "—" }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ev {
  min-height: 24px;
  margin: 8px 0;
}
.sides {
  display: flex;
  gap: 12px;
}
.side {
  flex: 1;
  min-width: 0;
  background: #f3f8f6;
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 13px;
}
.trial {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed #cfe0da;
  word-break: break-word;
}
.origin {
  margin-top: 4px;
  color: #113e36;
  word-break: break-word;
}
.quote {
  color: #113e36;
}
</style>
