<script setup lang="ts">
// 认药的候选卡（M69）：名字、怎么来的、别名、编号、打什么靶点、治什么病。学生判断和老师通过那一屏共用。
import { computed } from "vue";
import type { DrugCandidate } from "../api";

const props = defineProps<{ cand: DrugCandidate }>();
const ids = computed(() =>
  Object.entries(props.cand.card?.ids ?? {})
    .map(([k, v]) => `${k} ${Array.isArray(v) ? v.join("、") : v}`)
    .join("　"),
);
</script>

<template>
  <div class="cand">
    <strong>{{ cand.name }}</strong>
    <el-tag size="small" type="success" style="margin-left: 8px">{{ cand.source_text }}</el-tag>
    <div v-if="cand.card?.aliases?.length" class="muted">别名：{{ cand.card.aliases.join("、") }}</div>
    <div v-if="ids" class="muted">编号：{{ ids }}</div>
    <div class="muted">打什么靶点：{{ cand.card?.targets?.length ? cand.card.targets.join("、") : "底图没有" }}</div>
    <div class="muted">治什么病：{{ cand.card?.diseases?.length ? cand.card.diseases.join("、") : cand.card?.definition || "底图没有" }}</div>
  </div>
</template>

<style scoped>
.cand {
  line-height: 1.6;
  margin-bottom: 4px;
}
</style>
