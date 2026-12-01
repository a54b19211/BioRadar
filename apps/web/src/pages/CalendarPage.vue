<script setup lang="ts">
// 日历: the next four weeks' due dates, the same data as the last section of the weekly brief (GET /api/brief).
import { onMounted, ref } from "vue";
import { getBrief, type Brief } from "../api";
import { thisMonday } from "../weeks";

const brief = ref<Brief | null>(null);
const loading = ref(true);
const error = ref("");
const dueKind: Record<string, string> = { open_recruiting: "招募类状态", followup_overdue: "入组完成未结束" };
const ctgov = (nct: string) => `https://clinicaltrials.gov/study/${nct}`;

onMounted(async () => {
  try {
    brief.value = await getBrief(thisMonday());
  } catch (e) {
    error.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    loading.value = false;
  }
});
</script>

<template>
  <div v-loading="loading">
    <h2>未来四周到期的日历（{{ brief?.calendar?.length ?? 0 }}）</h2>
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <p v-else-if="!loading && !brief?.calendar?.length" class="muted">暂无</p>
    <el-table v-else-if="brief" :data="brief.calendar" size="small">
      <el-table-column label="登记号" width="130">
        <template #default="{ row }">
          <el-link :href="ctgov(row.nct)" target="_blank" type="primary">{{ row.nct }}</el-link>
        </template>
      </el-table-column>
      <el-table-column prop="title" label="标题" min-width="200" />
      <el-table-column prop="sponsor" label="申办方" min-width="120" />
      <el-table-column prop="phase" label="阶段" width="90" />
      <el-table-column prop="due_date" label="到期日" width="110" />
      <el-table-column label="状态" width="130">
        <template #default="{ row }">{{ dueKind[row.kind] ?? row.kind }}</template>
      </el-table-column>
    </el-table>
  </div>
</template>
