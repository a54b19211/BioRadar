<script setup lang="ts">
// 依据栏里的一节：标题、强弱标签、条目（原话 + 出处链接）。没有资料就照实写。
// 出处链接点击时发 open，由判断栏记下“点开过哪些出处”，随提交带上。
import type { PanelSection } from "../api";

defineProps<{ section: PanelSection }>();
const emit = defineEmits<{ (e: "open", url: string): void; (e: "goto", id: string): void }>();

const safe = (u?: string) => !!u && /^https?:\/\//i.test(u);
const LEVEL: Record<string, string> = { strong: "强", weak: "弱，仅供参考", warn: "提醒", info: "说明" };
</script>

<template>
  <section class="psec">
    <h3>
      {{ section.title }}
      <span v-if="section.level" class="lv" :class="section.level">{{ section.level_label ?? LEVEL[section.level] }}</span>
    </h3>
    <div v-if="section.empty || !section.items.length" class="box none" :class="{ warn: section.unavailable }">{{ section.empty_text ?? (section.unavailable ? "暂时取不到，稍后再看。" : "这一项没有资料。") }}</div>
    <div v-else class="box" :class="{ warn: section.level === 'warn' }">
      <div v-for="(it, i) in section.items" :key="i" class="it" :class="{ miss: it.missing }">
        <span v-if="it.text">{{ it.text }}</span>
        <q v-if="it.quote" class="quote">{{ it.quote }}</q>
        <a v-if="safe(it.url)" class="src-link" :href="it.url" target="_blank" rel="noopener noreferrer" @click="emit('open', it.url!)">{{ it.url_label ?? "打开出处" }} ↗</a>
        <a v-if="it.goto" href="#" class="src-link" @click.prevent="emit('goto', it.goto)">看它</a>
        <span v-if="it.origin" class="origin" :class="{ blk: it.goto }">{{ it.origin }}</span>
      </div>
      <p v-if="section.note" class="note">{{ section.note }}</p>
    </div>
  </section>
</template>

<style scoped>
.psec h3 {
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
  letter-spacing: 0;
}
.lv.strong,
.lv.info {
  background: var(--rv-tint);
  color: var(--rv-brand2);
}
.lv.weak,
.lv.warn {
  background: var(--rv-amberbg);
  color: var(--rv-amber);
}
.box {
  border: 1px solid var(--rv-line);
  border-radius: 10px;
  padding: 10px 14px;
  background: #fff;
  font-size: 14px;
}
.box.none {
  color: var(--rv-mute);
  background: var(--rv-tint2);
  border-style: dashed;
}
.box.warn {
  border-left: 4px solid #d9a441;
  background: #fffdf8;
}
.it + .it {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--rv-line);
}
.quote {
  display: block;
  margin: 4px 0;
  padding-left: 10px;
  border-left: 3px solid var(--rv-line);
  color: var(--rv-ink2);
  font-size: 13.5px;
  word-break: break-word;
}
.origin {
  margin-left: 8px;
  font-size: 12px;
  color: var(--rv-mute);
}
.origin.blk {
  display: block;
  margin-left: 0;
}
.it.miss {
  color: var(--rv-mute);
}
.src-link {
  margin-left: 6px;
  font-size: 13px;
  color: var(--rv-brand2);
  text-decoration: none;
}
.note {
  margin: 8px 0 0;
  font-size: 13px;
  color: var(--rv-ink2);
}
</style>
