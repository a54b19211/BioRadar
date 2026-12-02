<script setup lang="ts">
// 左边清单里的一张卡：哪一类、对象名、影响几个试验、为什么要你看。
defineProps<{
  kindLabel: string;
  name: string;
  other?: string | null;
  impact?: string;
  why?: string;
  selected?: boolean;
  done?: boolean;
  badge?: { text: string; tone: "wait" | "ok" | "bad" } | null;
  action?: string;
}>();
const emit = defineEmits<{ (e: "pick"): void }>();
</script>

<template>
  <div class="item" :class="{ sel: selected, done }">
    <div>
      <span class="kind">{{ kindLabel }}</span
      ><span class="name">{{ name }}<template v-if="other"> ／ {{ other }}</template></span>
      <span v-if="badge" class="state" :class="badge.tone">{{ badge.text }}</span>
    </div>
    <div class="imp">{{ impact }}</div>
    <div class="why">{{ why }}</div>
    <div class="act">
      <button v-if="action" type="button" class="btn" :class="{ pri: selected }" @click="emit('pick')">{{ action }}</button>
    </div>
  </div>
</template>

<style scoped>
.item {
  background: #fff;
  border: 1px solid var(--rv-line);
  border-radius: 12px;
  padding: 14px 18px;
  margin-bottom: 10px;
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 6px 18px;
  align-items: center;
}
.item.sel {
  border-color: var(--rv-brand2);
  box-shadow: 0 0 0 3px #1d6a5b1f;
}
.item.done {
  opacity: 0.7;
}
.kind {
  display: inline-block;
  font-size: 12px;
  color: var(--rv-brand2);
  background: var(--rv-tint);
  border-radius: 6px;
  padding: 1px 8px;
  margin-right: 8px;
  vertical-align: 2px;
}
.name {
  font-size: 16.5px;
  font-weight: 650;
  word-break: break-word;
}
.why {
  color: var(--rv-ink2);
  font-size: 13.5px;
}
.imp {
  font-size: 13px;
  color: var(--rv-mute);
  text-align: right;
  white-space: nowrap;
}
.act {
  text-align: right;
}
.btn {
  border-radius: 8px;
  padding: 6px 16px;
  font-size: 14px;
  border: 1px solid var(--rv-brand2);
  color: var(--rv-brand2);
  background: #fff;
  cursor: pointer;
}
.btn.pri {
  background: var(--rv-brand2);
  color: #fff;
}
.state {
  font-size: 12.5px;
  border-radius: 6px;
  padding: 1px 8px;
  margin-left: 8px;
}
.state.wait {
  background: var(--rv-amberbg);
  color: var(--rv-amber);
}
.state.ok {
  background: var(--rv-tint);
  color: var(--rv-brand2);
}
.state.bad {
  background: var(--rv-redbg);
  color: var(--rv-red);
}
</style>
