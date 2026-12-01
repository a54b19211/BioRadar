<script setup lang="ts">
// 查对象 (M59): type a name or a number, get one row per candidate; an identical number goes straight to the page.
import { onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { searchObjects, type ObjSearch } from "../api";

const route = useRoute();
const router = useRouter();
const q = ref(typeof route.query.q === "string" ? route.query.q : "");
const result = ref<ObjSearch | null>(null);
const loading = ref(false);
const error = ref("");

const open = (target: string) => router.push(`/object/${encodeURIComponent(target)}`);

async function run() {
  const text = q.value.trim();
  error.value = "";
  result.value = null;
  if (text.length < 2) return;
  router.replace({ path: "/object", query: { q: text } });
  loading.value = true;
  try {
    const got = await searchObjects(text);
    if (got.exact) return open(got.exact.ref);
    result.value = got;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "暂时查不了";
  } finally {
    loading.value = false;
  }
}
onMounted(() => {
  if (q.value) run();
});
</script>

<template>
  <div>
    <h2>查对象</h2>
    <p class="muted">输入药名、研发代号、公司名、受理号、试验登记号、批准文号，打开这个对象的一页，看库里关于它记了什么、凭什么记。</p>
    <el-input v-model="q" size="large" clearable placeholder="例如：YL202、NCT05410145、CXSL2200455、江苏恒瑞医药股份有限公司" @keyup.enter="run">
      <template #append><el-button :loading="loading" @click="run">查</el-button></template>
    </el-input>
    <p class="muted">股票代码暂时没有登记，搜不到。</p>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <template v-if="result">
      <p v-if="!result.candidates.length" class="muted">没有找到“{{ result.query }}”。</p>
      <el-table v-else :data="result.candidates" class="clickable" @row-click="(row: { ref: string }) => open(row.ref)">
        <el-table-column label="类型" width="110">
          <template #default="{ row }"><el-tag effect="plain">{{ row.kind_label }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="name" label="主名" min-width="260" />
        <el-table-column prop="matched_by" label="因为什么被搜到" min-width="200" />
        <el-table-column label="说法" width="90" align="right">
          <template #default="{ row }">{{ row.claim_count }} 条</template>
        </el-table-column>
      </el-table>
    </template>
  </div>
</template>
