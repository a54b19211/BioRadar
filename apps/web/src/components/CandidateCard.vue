<script setup lang="ts">
// 认药的候选卡（M69）：正名、别名（对上的那个标亮）、药的类型、靶点、原研公司（有才画）、编号、为什么成了候选。
// 底图的“药—病”线不等于这个药治什么病，不画。学生判断和老师通过那一屏共用。
import { computed } from "vue";
import type { DrugCandidate } from "../api";
import { defText, idsZh, typeZh } from "../drugWords";

const props = defineProps<{ cand: DrugCandidate }>();
const ids = computed(() => idsZh(props.cand.card?.ids as Record<string, unknown> | undefined));
const def = computed(() => defText(props.cand.card?.definition));
</script>

<template>
  <div class="cand">
    <strong>{{ cand.name }}</strong>
    <el-tag v-if="cand.card?.type" size="small" type="info" style="margin-left: 8px">{{ typeZh(cand.card.type) }}</el-tag>
    <el-tag size="small" type="success" style="margin-left: 8px">{{ cand.source_text }}</el-tag>
    <div v-if="cand.why" class="why">为什么是候选：{{ cand.why }}</div>
    <div v-if="cand.card?.aliases?.length" class="muted">
      别名：<template v-for="(a, i) in cand.card.aliases" :key="a"><span v-if="i">、</span><mark v-if="a === cand.card.matched_alias">{{ a }}</mark><span v-else>{{ a }}</span></template>
    </div>
    <div class="muted">打什么靶点：{{ cand.card?.targets?.length ? cand.card.targets.join("、") : "底图没有" }}</div>
    <div v-if="cand.card?.originator" class="muted">原研公司：{{ cand.card.originator }}</div>
    <div v-if="ids" class="muted">编号：{{ ids }}</div>
    <div class="muted def" :class="{ none: !def }" :title="def || undefined">定义：{{ def || "这一项没有资料" }}</div>
  </div>
</template>

<style scoped>
.cand {
  line-height: 1.6;
  margin-bottom: 4px;
  border: 1px solid var(--rv-line, #e2e9e6);
  border-radius: 10px;
  padding: 10px 14px;
  background: #fff;
}
.why {
  color: #2f5d50;
  font-size: 13.5px;
}
.def {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
  text-overflow: ellipsis;
}
mark {
  background: #fff3b0;
  padding: 0 2px;
}
</style>
